"""Request latency logging middleware (6.4 observability).

Logs slow requests (>= threshold) at WARNING; sampled INFO for others in
production. Excludes static/media asset paths.
"""

import logging
import time

from django.conf import settings

logger = logging.getLogger('request.latency')

SLOW_MS = int(getattr(settings, 'SLOW_REQUEST_THRESHOLD_MS', 1000))
SKIP_PREFIXES = ('/static/', '/media/')


class RequestLatencyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith(SKIP_PREFIXES):
            return self.get_response(request)

        start = time.time()
        response = self.get_response(request)
        duration_ms = int((time.time() - start) * 1000)

        if duration_ms >= SLOW_MS:
            logger.warning(
                'slow request: %s %s %dms',
                request.method, request.path, duration_ms)
        elif not getattr(settings, 'DEBUG', False) and duration_ms >= 500:
            logger.info(
                'request: %s %s %dms',
                request.method, request.path, duration_ms)
        return response


class AICredentialMiddleware:
    """Bind the request user into the per-user AI credential context
    (2026-12-02: every teacher uses their OWN token). Celery tasks call
    ``set_ai_user(owner)`` at task start — requests need this middleware
    so view-time AI calls (chat, essay grading, cell AI) resolve the
    requester's credentials."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from apps.core.credentials_db import set_ai_user

        token = set_ai_user(getattr(request, 'user', None))
        try:
            return self.get_response(request)
        finally:
            _reset_ai_user(token)


def _reset_ai_user(token) -> None:
    """Restore the previous context binding (token from ContextVar.set)."""
    from apps.core.credentials_db import _current_user
    _current_user.reset(token)
