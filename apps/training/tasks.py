"""Celery tasks for the training app — grading outside the web request.

Without a Redis broker (CELERY_TASK_ALWAYS_EAGER=True, the dev default)
tasks run inline; with a broker, grading is queued and the submission
shows status 'running' until the worker processes it. If Celery itself is
not installed, grading degrades to a plain inline call.
"""

try:
    from celery import current_app, shared_task
    CELERY_AVAILABLE = True
except ImportError:
    current_app = None
    CELERY_AVAILABLE = False


def _grade(submission_id: int):
    import time

    from .models import Submission

    # SQLite 只有一个写者：两个学生同时交卷/判分时，另一个任务可能撞上
    # "database is locked"（grade() 会把它吞成 status='error'）。
    # 锁是暂时的，退避重试即可（2026-12-17 实测并发两次交卷中招一次）。
    submission = None
    for attempt in range(3):
        submission = Submission.objects.filter(pk=submission_id).first()
        if submission is None:
            return None
        result = submission.grade()
        if not (submission.status == 'error'
                and 'locked' in (submission.error_message or '').lower()):
            break
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
            Submission.objects.filter(pk=submission_id).update(
                status='pending', error_message='')

    # 知识点训练统计（用户需求：训练次数/训练成果落库）——判分完成后
    # 累计一次训练，通过时训练成果 +1。统计失败不该把判分结果顶掉。
    try:
        from .kp_stats import record_practice
        kp_ids = list(submission.exercise.knowledge_points
                      .values_list('id', flat=True))
        if kp_ids:
            record_practice(submission.student, kp_ids,
                            passed=submission.status == 'passed')
    except Exception as exc:  # pragma: no cover — 统计是附加项
        import logging
        logging.getLogger(__name__).warning(
            'record_practice failed for submission %s: %s', submission_id, exc)
    return result


if CELERY_AVAILABLE:

    @shared_task
    def grade_submission_task(submission_id: int):
        """Execute and grade a submission (sandboxed, may take seconds)."""
        return _grade(submission_id)

else:

    def grade_submission_task(submission_id: int):  # pragma: no cover
        return _grade(submission_id)


def grade_submission_async(submission_id: int) -> bool:
    """Queue grading; returns True when it ran inline (eager/no-Celery)."""
    if not CELERY_AVAILABLE:
        _grade(submission_id)
        return True
    grade_submission_task.delay(submission_id)
    return bool(current_app.conf.task_always_eager)
