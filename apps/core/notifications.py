"""In-app notifications (OPTIMIZATION_PLAN T40).

``notify()`` is the single write path — async AI tasks call it on
completion/failure. Best-effort by design: a notification write must never
fail a task whose real work already succeeded, so every error is swallowed
with a warning log and ``False`` returned.
"""

import logging

logger = logging.getLogger(__name__)


def notify(user, message: str, ntype: str = 'generation', link: str = ''):
    """Create a notification for ``user``. Returns the object, or None when
    the write failed (never raises)."""
    try:
        from apps.accounts.models import Notification

        return Notification.objects.create(
            user=user, ntype=ntype, message=message[:300], link=link or '')
    except Exception as e:  # pragma: no cover — DB transient failure
        logger.warning('notification write failed for user=%s: %s',
                       getattr(user, 'id', None), e)
        return None


def notify_task(user, message: str, link: str = ''):
    """Async-task convenience wrapper: no-op on a None recipient (a task
    must never fail because its notification could not be written)."""
    if user is None:
        return None
    return notify(user, message, ntype='generation', link=link)
