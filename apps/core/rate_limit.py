"""Per-user rate limiting decorator for expensive/abusive endpoints.

Cache-backed sliding window (per authenticated user). Applied to AI
generation endpoints, code submission and kernel execution — the platform's
expensive resources (see OPTIMIZATION_PLAN T5).

Defaults live in :data:`ENDPOINT_DEFAULTS` — the single source of truth
shared by the decorators and the web settings page (参数设置 → 全局参数 →
请求限流). AI-generation endpoints are deliberately generous (200/hour):
instructors pay with their own API tokens, and :ref:`AI_COST_LIMIT_DAILY`
is the real cost guard. Pure-resource endpoints (code submission, kernel
execution) keep tight defaults because they consume platform compute.
"""

import functools

from django.core.cache import cache
from django.http import JsonResponse

#: Canonical per-endpoint defaults: key → (limit, window_seconds).
#: The web settings page (accounts.settings_view) renders exactly these rows;
#: clearing a DB override falls back to these values.
ENDPOINT_DEFAULTS: dict[str, tuple[int, int]] = {
    # ---- platform resources (protection first) ----
    'exercise_submit': (10, 60),
    'kernel_execute': (60, 300),
    # ---- login brute-force protection (per username+IP; consumed by
    # accounts._login_limited — 评审 P0-1 接入设置页可调) ----
    'login_attempt': (5, 900),
    # ---- AI generation (own-token usage; cost bounded by the daily limit) ----
    'exercise_ai_draft': (200, 3600),
    'exercise_ai_modify': (200, 3600),
    'question_ai_modify': (200, 3600),
    'question_ai_grade': (200, 3600),
    'exam_ai_grade_all': (200, 3600),
    'exam_questions_bulk_ai_modify': (200, 3600),
    'exam_describe': (200, 3600),
    'course_ai_description': (200, 3600),
    'course_ai_cover': (200, 3600),
    'cell_ai_manim': (200, 3600),
    # local Manim render is platform compute (like kernel execution)
    'cell_manim_render': (20, 3600),
    'lesson_ai_generate': (200, 3600),
    'chapter_ai_plan': (200, 3600),
    'exam_ai_generate': (200, 3600),
    'kp_extract': (200, 3600),
    'cell_ai_text': (200, 3600),
    'cell_ai_code': (200, 3600),
    'cell_ai_image': (200, 3600),
    'cell_ai_video': (200, 3600),
}

_FALLBACK = (20, 3600)


def rate_limit(key_prefix, limit=None, window_seconds=None):
    """Allow at most ``limit`` requests per user per ``window_seconds``.

    Explicit arguments win over :data:`ENDPOINT_DEFAULTS` (used by tests and
    one-off endpoints); an unknown ``key_prefix`` falls back to 20/hour.

    Both numbers are also overridable per endpoint from the web settings page
    (PlatformSetting key ``rate:<key_prefix>``, value
    ``{"limit": n, "window_seconds": n}`` — admin-editable, highest priority).
    """
    default_limit, default_window = ENDPOINT_DEFAULTS.get(
        key_prefix, _FALLBACK)

    def decorator(view_func):
        @functools.wraps(view_func)
        def wrapper(request, *args, **kwargs):
            # DB override (cached whole-table read — cheap)
            try:
                from apps.core.settings_db import get_platform_setting
                override = get_platform_setting(f'rate:{key_prefix}', {}) or {}
                effective_limit = int(override.get('limit', limit or default_limit))
                effective_window = int(
                    override.get('window_seconds', window_seconds or default_window))
            except (TypeError, ValueError):
                effective_limit = limit or default_limit
                effective_window = window_seconds or default_window

            user_id = request.user.id if request.user.is_authenticated else 'anon'
            key = f'rate:{key_prefix}:{user_id}'
            count = cache.get(key, 0)
            if count >= effective_limit:
                return JsonResponse({
                    'error': f'操作过于频繁，请稍后再试'
                             f'（每 {max(1, effective_window // 60)} 分钟最多 {effective_limit} 次）'
                }, status=429)
            cache.add(key, 0, effective_window)  # establish the TTL window
            cache.incr(key)
            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator
