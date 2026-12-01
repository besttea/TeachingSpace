"""Question-bank extraction API (plan v4 Phase 1) — the single entry point
for AI agents, management commands and future UI to pull questions by QKV
conditions instead of scanning exams ad hoc.

Pure query layer over ``QuestionIndex`` — no writes, no new models. All
filtering uses real columns / M2M joins (never SQLite JSON lookups — the
``kp_ids`` snapshot is for display and prompt injection only).
"""

from django.db.models import F

from .models import Question, QuestionIndex


def query_questions(*, course=None, kp_ids=None, difficulty=None,
                    min_quality=None, max_pass_rate=None, min_pass_rate=None,
                    exclude_question_ids=None, bank_only=False, limit=50) -> list:
    """Pull questions by QKV conditions (most selective first).

    - course: course id (denormalized on the index row)
    - kp_ids: list of knowledge-point ids (ANY match; M2M join)
    - difficulty: 'easy' | 'medium' | 'hard'
    - min_quality: only questions graded ≥ this score (0-100)
    - max_pass_rate / min_pass_rate: answer-statistics band in percent
      (questions with NO graded answers are excluded when a band is set)
    - exclude_question_ids: exclude list (e.g. already used in this exam)
    - bank_only: restrict to the reusable bank (exam IS NULL, v4 Phase 2)
    """
    qs = QuestionIndex.objects.select_related('question', 'question__exam')
    if bank_only:
        qs = qs.filter(question__exam__isnull=True)
    if course:
        qs = qs.filter(course_id=course)
    if kp_ids:
        qs = qs.filter(question__knowledge_points__id__in=kp_ids).distinct()
    if difficulty:
        qs = qs.filter(difficulty=difficulty)
    if min_quality is not None:
        qs = qs.filter(quality_score__gte=min_quality)
    if max_pass_rate is not None or min_pass_rate is not None:
        qs = qs.filter(answer_total__gt=0)
        if max_pass_rate is not None:
            qs = qs.filter(answer_correct__lte=F('answer_total')
                           * max_pass_rate / 100)
        if min_pass_rate is not None:
            qs = qs.filter(answer_correct__gte=F('answer_total')
                           * min_pass_rate / 100)
    if exclude_question_ids:
        qs = qs.exclude(question_id__in=exclude_question_ids)
    return [row.question for row in qs.order_by('question_id')[:limit]]


def find_duplicates(question) -> list:
    """Questions sharing the same canonical fingerprint (O(1) dedup entry).

    Returns the other rows (same text identity, possibly different exams).
    """
    fingerprint = getattr(question, 'index_row', None)
    fingerprint = getattr(fingerprint, 'fingerprint', None)
    if not fingerprint:
        from .signals import question_fingerprint
        fingerprint = question_fingerprint(question)
    return list(Question.objects.filter(
        index_row__fingerprint=fingerprint).exclude(pk=question.pk))


def near_duplicates(text: str, threshold: float = 0.85, limit: int = 10) -> list:
    """Near-duplicate search over the whole bank via text similarity.

    SequenceMatcher over every question is O(N) — acceptable for on-demand
    dedup checks (generation-time); use find_duplicates for hot paths.
    """
    from apps.ai_agents.skills.text_similarity import similarity_ratio

    matches = []
    for question in Question.objects.only('id', 'question_text').iterator():
        score = similarity_ratio(text, question.question_text)
        if score >= threshold:
            matches.append((score, question))
    matches.sort(key=lambda item: item[0], reverse=True)
    return [question for _score, question in matches[:limit]]


def stats_for(question_id: int) -> dict:
    """The indexed QKV snapshot for one question (or empty dict)."""
    row = QuestionIndex.objects.filter(question_id=question_id).first()
    if row is None:
        return {}
    return {
        'course_id': row.course_id,
        'kp_ids': row.kp_ids,
        'difficulty': row.difficulty,
        'quality_score': row.quality_score,
        'quality_verdict': row.quality_verdict,
        'fingerprint': row.fingerprint,
        'answer_total': row.answer_total,
        'answer_correct': row.answer_correct,
        'pass_rate': row.pass_rate,
    }


def index_digest(question: Question) -> dict:
    """AI-facing payload for one question: Q (canonical body) + K + V.

    Used to inject candidate bank questions into generation prompts
    (Phase 3) and for digest display.
    """
    from .question_ai import question_to_dict

    return {
        'question_id': question.id,
        'exam_id': question.exam_id,
        'q': question_to_dict(question),
        'k': stats_for(question.id),
    }


# ---------------------------------------------------------------------------
# Bank lifecycle (v4 Phase 2): promote → clone → use in exam.
# ---------------------------------------------------------------------------


def _clone_question(question: Question, exam, *, order=None,
                    source: Question | None = None) -> Question:
    """Deep-copy one question (typed detail row + knowledge points) into
    ``exam``. Never shares typed rows with the source — each exam owns its
    copy; provenance links back via ``source_question``."""
    from .models import (CodeQuestion, EssayQuestion, MultipleChoiceQuestion,
                         TrueFalseQuestion)

    clone = Question.objects.create(
        exam=exam,
        question_type=question.question_type,
        question_text=question.question_text,
        points=question.points,
        difficulty=question.difficulty,
        order=order if order is not None else question.order,
        source_question=source if source is not None else question,
    )
    clone.knowledge_points.set(question.knowledge_points.all())

    specific = question.get_specific_question()
    if isinstance(specific, MultipleChoiceQuestion):
        MultipleChoiceQuestion.objects.create(
            question=clone, options=specific.options,
            correct_answer=specific.correct_answer,
            explanation=specific.explanation)
    elif isinstance(specific, TrueFalseQuestion):
        TrueFalseQuestion.objects.create(
            question=clone, correct_answer=specific.correct_answer,
            explanation=specific.explanation)
    elif isinstance(specific, CodeQuestion):
        CodeQuestion.objects.create(
            question=clone, starter_code=specific.starter_code,
            solution_code=specific.solution_code,
            test_cases=specific.test_cases,
            explanation=specific.explanation)
    elif isinstance(specific, EssayQuestion):
        EssayQuestion.objects.create(
            question=clone, word_limit=specific.word_limit,
            rubric=specific.rubric, sample_answer=specific.sample_answer)
    return clone


def promote_to_bank(question: Question) -> Question:
    """Put a question into the reusable bank (exam=None clone).

    Idempotent by fingerprint: when an identical bank question already
    exists, it is returned instead of creating another copy. Quality and
    answer statistics stay on each copy — the bank row accumulates usage
    through its clones' provenance.
    """
    from .signals import question_fingerprint

    if question.exam_id is None:
        return question
    existing = (QuestionIndex.objects
                .filter(fingerprint=question_fingerprint(question),
                        question__exam__isnull=True)
                .order_by('question_id').first())
    if existing is not None:
        return existing.question
    return _clone_question(question, exam=None, order=0, source=question)


def use_in_exam(bank_question: Question, exam, *, order=None) -> Question:
    """Clone a bank question into an exam (v4 Phase 2 '卷内引用快照')."""
    if bank_question.exam_id is not None:
        raise ValueError(
            f'question #{bank_question.id} 不在题库中（属于考试）——'
            f'跨考试复用请先 promote_to_bank')
    return _clone_question(bank_question, exam, order=order,
                           source=bank_question)


def bank_questions(**filters) -> list:
    """Convenience: query only the reusable bank."""
    filters['bank_only'] = True
    return query_questions(**filters)


def bank_candidate_text(*, kp_ids=None, course=None, difficulty=None,
                        min_quality=60, limit=3) -> str:
    """Grounding material for question generation (v4 Phase 3): candidate
    bank questions serialized as plain text for prompt injection.

    The skill layer stays DB-free — callers (tasks/views) fetch this text
    and pass it in as ``bank_material``."""
    import json

    candidates = query_questions(
        kp_ids=kp_ids, course=course, difficulty=difficulty,
        min_quality=min_quality, bank_only=True, limit=limit)
    if not candidates:
        return ''
    parts = []
    for question in candidates:
        parts.append(json.dumps(
            index_digest(question)['q'], ensure_ascii=False))
    return '\n---\n'.join(parts)


def fingerprint_exists_in_course(q_dict: dict, course_id) -> bool:
    """Whether a question with the same fingerprint already exists in the
    course (bank or any exam) — the mechanical post-generation dedup
    backstop (v4 Phase 3), scoped per course so the same idea in different
    courses is never treated as a duplicate."""
    from .signals import fingerprint_of_dict

    if not course_id:
        return False
    return QuestionIndex.objects.filter(
        fingerprint=fingerprint_of_dict(q_dict),
        course_id=course_id).exists()
