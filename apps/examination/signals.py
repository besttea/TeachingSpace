"""QKV index synchronization (plan v4 Phase 1).

The QuestionIndex row mirrors every question; these signals keep it fresh
without touching any existing save path:

- Question.post_save → (re)sync the row (fingerprint/course/difficulty/quality)
- Question.knowledge_points m2m_changed → refresh the kp_ids snapshot
- ExamAnswer.post_save → refresh the question's answer statistics

Every sync is defensive (never raises): the index is a query accelerator,
not the source of truth — ``rebuild_question_index`` can always restore it.
"""

import hashlib
import logging
import re

from django.db.models import Count, Q
from django.db.models.signals import m2m_changed, post_save
from django.dispatch import receiver

from .models import Question

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r'\s+')


def question_fingerprint(question) -> str:
    """Canonical fingerprint: sha1 of normalized text + question type.

    Whitespace/case normalization makes near-identical pasted stems collide
    on the same fingerprint — the O(1) entry point for cross-exam dedup.
    """
    return fingerprint_of_dict(
        {'type': question.question_type,
         'text': question.question_text or ''})


def fingerprint_of_dict(q_dict: dict) -> str:
    """Fingerprint for a generation dict (v4 Phase 3 dedup backstop)."""
    q_type = str(q_dict.get('type', ''))
    text = _WHITESPACE_RE.sub('', str(q_dict.get('text', '')).lower())
    payload = f'{q_type}|{text}'.encode('utf-8')
    return hashlib.sha1(payload).hexdigest()[:32]


def sync_question_index_row(question) -> bool:
    """Create/update the index row for one question. Returns success."""
    try:
        from .models import QuestionIndex

        course = question.exam.course if question.exam_id else None
        if course is None and not question.exam_id:
            # bank questions (exam=None): course falls back to the first
            # knowledge point's course
            first_kp = (question.knowledge_points
                        .select_related('course').first())
            course = first_kp.course if first_kp else None
        kp_ids = sorted(question.knowledge_points.values_list('id', flat=True))
        QuestionIndex.objects.update_or_create(
            question=question,
            defaults={
                'course': course,
                'kp_ids': kp_ids,
                'difficulty': question.difficulty,
                'quality_score': question.quality_score,
                'quality_verdict': question.quality_verdict,
                'fingerprint': question_fingerprint(question),
            })
        return True
    except Exception as e:  # pragma: no cover — DB transient
        logger.warning('question index sync failed for %s: %s',
                       getattr(question, 'id', None), e)
        return False


def refresh_answer_stats(question_id) -> bool:
    """Refresh answer_total/answer_correct for one question. Returns success."""
    try:
        from .models import ExamAnswer, QuestionIndex

        stats = (ExamAnswer.objects
                 .filter(question_id=question_id, is_correct__isnull=False)
                 .aggregate(total=Count('id'),
                            correct=Count('id', filter=Q(is_correct=True))))
        QuestionIndex.objects.filter(question_id=question_id).update(
            answer_total=stats['total'] or 0,
            answer_correct=stats['correct'] or 0)
        return True
    except Exception as e:  # pragma: no cover — DB transient
        logger.warning('question stats sync failed for %s: %s', question_id, e)
        return False


@receiver(post_save, sender='examination.Question')
def on_question_save(sender, instance, **kwargs):
    sync_question_index_row(instance)


@receiver(m2m_changed, sender=Question.knowledge_points.through)
def on_question_kp_change(sender, instance, action, **kwargs):
    if action in ('post_add', 'post_remove', 'post_clear'):
        sync_question_index_row(instance)


@receiver(post_save, sender='examination.ExamAnswer')
def on_answer_save(sender, instance, **kwargs):
    # only graded answers move the statistics (pending essays stay neutral)
    if instance.is_correct is not None and instance.question_id:
        refresh_answer_stats(instance.question_id)
