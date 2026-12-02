"""Celery tasks for the examination app — AI exam-question generation off
the request thread (web flow; eager inline in dev, like learning tasks).

OPTIMIZATION_PLAN 2.3: retried with exponential backoff on transient
failures; the final failure is published to the cache for the polling UI.
"""

import logging

from celery import shared_task
from django.core.cache import cache
from django.urls import reverse

from apps.core.notifications import notify_task

logger = logging.getLogger(__name__)

_STATUS_TTL = 3600
_MAX_RETRIES = 2


def _status_key(exam_id):
    return f'exam_gen_status:{exam_id}'


def exam_gen_status(exam_id) -> dict:
    return cache.get(_status_key(exam_id)) or {'status': 'none'}


def _retry_countdown(retries: int) -> int:
    """Exponential backoff: 5s, 10s (capped at 120s)."""
    return min(120, 5 * 2 ** retries)


def _grade_status_key(exam_id):
    return f'exam_grade_status:{exam_id}'


def exam_grade_status(exam_id) -> dict:
    return cache.get(_grade_status_key(exam_id)) or {'status': 'none'}


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def grade_exam_questions_task(self, exam_id: int):
    """Whole-exam AI quality assessment (plan v3 1.4): grade every
    question with the grader role. Per-question failures are SKIPPED and
    counted — a broken question never aborts the batch."""
    from .models import Exam

    exam = Exam.objects.filter(pk=exam_id).first()
    if exam is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(exam.created_by)

    cache.set(_grade_status_key(exam_id), {'status': 'running'}, _STATUS_TTL)
    graded = 0
    failed = 0
    try:
        from apps.ai_agents.skills import QuestionGradeSkill
        from .question_ai import question_to_dict

        skill = QuestionGradeSkill()
        for question in exam.questions.all():
            try:
                result = skill.run(question_to_dict(question))
                if result.get('score') is None and not result.get('verdict'):
                    raise ValueError('grader returned nothing usable')
                question.quality_score = result.get('score')
                question.quality_verdict = result.get('verdict', '')
                question.quality_feedback = {
                    'issues': result.get('issues', []),
                    'suggestions': result.get('suggestions', []),
                }
                question.save(update_fields=[
                    'quality_score', 'quality_verdict', 'quality_feedback'])
                graded += 1
            except Exception as e:
                logger.warning('exam %s question %s grading failed: %s',
                               exam_id, question.id, e)
                failed += 1

        cache.set(_grade_status_key(exam_id), {
            'status': 'done',
            'graded': graded,
            'failed': failed,
        }, _STATUS_TTL)
        notify_task(exam.created_by,
                    f'考试「{exam.title}」整卷质量评估完成'
                    f'（{graded} 题已评估，{failed} 题失败）',
                    link=reverse('examination:exam-review', args=[exam.id]))
    except Exception as e:
        logger.warning('exam quality assessment attempt %s failed: %s',
                       self.request.retries + 1, e)
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_grade_status_key(exam_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('exam quality assessment failed for exam %s', exam_id)
        cache.set(_grade_status_key(exam_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(exam.created_by,
                    f'考试「{exam.title}」整卷质量评估失败：{str(e)[:120]}',
                    link=reverse('examination:exam-review', args=[exam.id]))


def _bulk_modify_status_key(exam_id):
    return f'exam_bulk_modify_status:{exam_id}'


def bulk_modify_status(exam_id) -> dict:
    return cache.get(_bulk_modify_status_key(exam_id)) or {'status': 'none'}


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def bulk_modify_questions_task(self, exam_id: int, question_ids, instruction: str):
    """Batch AI modification of selected questions (plan v3 3.5): one
    instruction applied per question; per-question failures are SKIPPED;
    code questions stay sandbox-validated; scores recomputed once at the
    end when any points changed."""
    from .models import Exam

    exam = Exam.objects.filter(pk=exam_id).first()
    if exam is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(exam.created_by)
    question_ids = [int(i) for i in (question_ids or [])][:200]

    cache.set(_bulk_modify_status_key(exam_id), {'status': 'running'}, _STATUS_TTL)
    modified = 0
    failed = 0
    skipped = 0
    points_changed = False
    try:
        from apps.ai_agents.examination_agent import ExaminationAgent
        from .question_ai import (
            apply_question, question_to_dict, recompute_exam_scores,
            validate_code_question)

        agent = ExaminationAgent()
        for qid in question_ids:
            question = exam.questions.filter(pk=qid).first()
            if question is None:
                skipped += 1
                continue
            try:
                updated = agent.modify_question(
                    question_to_dict(question), instruction)
                if not isinstance(updated, dict) or not updated.get('text'):
                    raise ValueError('AI 返回的修改结果无效')
                if question.question_type == 'code':
                    ok, message = validate_code_question(updated)
                    if not ok:
                        raise ValueError(message)
                if updated.get('points') is not None and \
                        int(updated.get('points')) != question.points:
                    points_changed = True
                apply_question(question, updated)
                modified += 1
            except Exception as e:
                logger.warning('bulk modify: exam %s question %s failed: %s',
                               exam_id, qid, e)
                failed += 1

        if points_changed:
            recompute_exam_scores(exam)
        cache.set(_bulk_modify_status_key(exam_id), {
            'status': 'done',
            'modified': modified,
            'failed': failed,
            'skipped': skipped,
        }, _STATUS_TTL)
        notify_task(exam.created_by,
                    f'考试「{exam.title}」批量 AI 修改完成'
                    f'（{modified} 成功，{failed} 失败，{skipped} 跳过）',
                    link=reverse('examination:exam-review', args=[exam.id]))
    except Exception as e:
        logger.warning('bulk modify attempt %s failed: %s',
                       self.request.retries + 1, e)
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_bulk_modify_status_key(exam_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('bulk modify failed for exam %s', exam_id)
        cache.set(_bulk_modify_status_key(exam_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(exam.created_by,
                    f'考试「{exam.title}」批量 AI 修改失败：{str(e)[:120]}',
                    link=reverse('examination:exam-review', args=[exam.id]))


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def generate_exam_questions_task(self, exam_id: int, count: int = 10,
                                 difficulty: str = 'intermediate',
                                 topic: str = '',
                                 knowledge_points=None,
                                 question_specs=None):
    """Two-phase AI generation of a full exam (ExamSkill) saved as questions.

    The exam row must already exist (created by the form or the manage
    page); this task fills it. When the exam is linked to a course with
    knowledge points, generation is knowledge-point-driven (one question
    per KP, distinct-first — no duplicates by construction); otherwise it
    falls back to autonomous topic generation. Progress is published to
    the cache under exam_gen_status:<id> for frontend polling.

    ``question_specs`` (user request 2026-12-02): explicit type/points plan
    — when provided, it is persisted on the exam and passed to the skill
    (planner skipped, points server-forced). None → use the exam's stored
    specs; empty → auto distribution."""
    from .models import Exam

    exam = Exam.objects.filter(pk=exam_id).first()
    if exam is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(exam.created_by)

    if question_specs is not None:
        exam.question_specs = question_specs
        exam.save(update_fields=['question_specs', 'updated_at'])
    else:
        question_specs = exam.question_specs or []

    if knowledge_points is None and exam.course_id:
        knowledge_points = [
            {'id': kp.id, 'title': kp.title, 'description': kp.description}
            for kp in exam.course.knowledge_points.all()
        ]

    # Chapter scope (user request 2026-12-02): when the exam declares
    # covered chapters, generation only draws knowledge points from those
    # chapters — applied to both the course-wide resolution above and an
    # explicit KP selection from the dialog (intersection).
    if exam.course_id and exam.chapters.exists():
        scoped_ids = set(exam.course.knowledge_points.filter(
            chapter__in=exam.chapters.all()).values_list('id', flat=True))
        if knowledge_points is None:
            knowledge_points = [
                {'id': kp.id, 'title': kp.title, 'description': kp.description}
                for kp in exam.course.knowledge_points.filter(
                    id__in=scoped_ids)]
        else:
            knowledge_points = [kp for kp in knowledge_points
                                if kp['id'] in scoped_ids]

    cache.set(_status_key(exam_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from apps.ai_agents.skills import ExamSkill
        from .exam_assembly import save_generated_questions

        # v4 Phase 3 (bank-first): ground each knowledge point in candidate
        # bank questions — the skill stays DB-free, we fetch the material.
        bank_material = {}
        if exam.course_id:
            from apps.examination.question_bank import bank_candidate_text
            for kp in knowledge_points or []:
                text = bank_candidate_text(
                    kp_ids=[kp['id']], course=exam.course_id, limit=3)
                if text:
                    bank_material[kp['id']] = text

        result = ExamSkill().run(
            topic or exam.title, difficulty, count,
            knowledge_points=knowledge_points,
            bank_material=bank_material,
            question_specs=question_specs)
        questions = result.get('questions', [])

        # v4 Phase 3 dedup backstop: drop questions whose fingerprint
        # already exists in THIS course (bank or any exam) — the mechanical
        # counterpart of the prompt-level negative examples.
        bank_skipped = 0
        if exam.course_id and questions:
            from apps.examination.question_bank import fingerprint_exists_in_course
            kept = []
            for question in questions:
                if fingerprint_exists_in_course(question, exam.course_id):
                    logger.warning('exam %s: question dropped — fingerprint '
                                   'already exists in course %s: %s',
                                   exam_id, exam.course_id,
                                   question.get('text', '')[:60])
                    bank_skipped += 1
                else:
                    kept.append(question)
            questions = kept

        summary = save_generated_questions(exam, questions)
        summary['code_validated'] = result.get('code_validated', '0/0')
        summary['duplicates_skipped'] = (result.get('duplicates_skipped', 0)
                                         + bank_skipped)

        cache.set(_status_key(exam_id), {
            'status': 'done',
            **summary,
        }, _STATUS_TTL)
        notify_task(exam.created_by,
                    f'考试「{exam.title}」AI 题目生成完成'
                    f'（新增 {summary.get("saved", 0)} 题）',
                    link=reverse('examination:exam-review', args=[exam.id]))
    except Exception as e:
        logger.warning('exam generation attempt %s failed: %s',
                       self.request.retries + 1, e)
        # Eager mode has no broker: a retry would just propagate the Retry
        # exception into the calling view. Retries only exist with a broker.
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_status_key(exam_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('exam generation failed for exam %s after retries', exam_id)
        cache.set(_status_key(exam_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(exam.created_by,
                    f'考试「{exam.title}」AI 题目生成失败：{str(e)[:120]}',
                    link=reverse('examination:exam-review', args=[exam.id]))
