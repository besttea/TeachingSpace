"""Role-aware AI credentials (user request 2026-12-02, round 3): the
platform uses SEVERAL models — chat/default, planner, worker, grader,
image, video — and their tokens differ. Every teacher configures their
OWN credentials PER ROLE.

Layers (highest wins) for a text role R:
    1. user's R-specific key     (User.preferences['ai_credentials'])
    2. user's default/chat key
    3. provider environment key  (.env)
    4. admin's R-specific key    (PlatformSetting `ai_credentials`)
    5. admin's default key

Image/video tokens resolve: user role token → user legacy doubao token →
env `doubao_pic` → admin role token.

The current user travels through requests (AICredentialMiddleware) and
Celery tasks (set_ai_user at task start) via a contextvar.

Security: values are NEVER rendered back (status badges only; empty =
keep, explicit clear checkboxes wipe); the harness client cache is keyed
by (model, base_url, api_key) so one user's key can never leak into
another user's call.
"""

import contextvars
import logging

logger = logging.getLogger(__name__)

#: PlatformSetting key (admin global fallback layer).
KEY = 'ai_credentials'

#: User.preferences key holding the per-teacher credential dict.
USER_KEY = 'ai_credentials'

#: Text roles (each may carry its own api_key/base_url).
TEXT_ROLES = ('default', 'planner', 'worker', 'grader')

#: Per-user credential fields.
USER_FIELDS = (
    'api_key', 'base_url',             # 默认/聊天
    'doubao_token',                    # legacy generic doubao fallback
    'image_token', 'video_token',
) + tuple(
    f'{role}_{field}'
    for role in TEXT_ROLES for field in ('api_key', 'base_url')
)

_current_user = contextvars.ContextVar('ai_current_user', default=None)


def set_ai_user(user):
    """Bind the current user for per-user credential resolution. Returns
    the context token (pass to ContextVar.reset to unbind)."""
    return _current_user.set(user)


def current_ai_user():
    return _current_user.get()


def _first(*values) -> str:
    for value in values:
        if value:
            return str(value).strip()
    return ''


# ---------------------------------------------------------------------------
# Admin (platform) layer — role-keyed
# ---------------------------------------------------------------------------


def get_ai_credentials() -> dict:
    """All stored platform credentials (defensive: never raises)."""
    try:
        from apps.core.settings_db import get_platform_setting
        value = get_platform_setting(KEY, {}) or {}
        return value if isinstance(value, dict) else {}
    except Exception as e:  # pragma: no cover — DB mid-migrate
        logger.warning('ai_credentials read failed: %s', e)
        return {}


def set_ai_credentials(updates: dict) -> None:
    """Merge role sections into the platform credentials (empty = keep)."""
    try:
        from apps.core.settings_db import set_platform_setting

        creds = get_ai_credentials()
        for section_name, fields in updates.items():
            if not isinstance(fields, dict):
                continue
            section = creds.get(section_name)
            if not isinstance(section, dict):
                section = {}
            for field, value in fields.items():
                value = str(value or '').strip()
                if value:
                    section[field] = value
            creds[section_name] = section
        set_platform_setting(KEY, creds, category='ai',
                             description='平台全局 AI 密钥（按角色，管理员；个人密钥优先）')
    except Exception as e:  # pragma: no cover — DB transient
        logger.warning('ai_credentials write failed: %s', e)


def role_credential(role: str, field: str) -> str:
    """One field of one role's PLATFORM credentials ('' = not set)."""
    section = get_ai_credentials().get(role)
    if isinstance(section, dict):
        return str(section.get(field, '') or '').strip()
    return ''


# ---------------------------------------------------------------------------
# Per-user layer — role-keyed
# ---------------------------------------------------------------------------


def get_user_credentials(user) -> dict:
    """The user's own credential dict (never raises, never logs values)."""
    try:
        prefs = getattr(user, 'preferences', None) or {}
        value = prefs.get(USER_KEY, {}) or {}
        return value if isinstance(value, dict) else {}
    except Exception as e:  # pragma: no cover — defensive
        logger.warning('user credentials read failed: %s', e)
        return {}


def user_credential(user, field: str) -> str:
    """One field of the user's own credentials ('' = not configured)."""
    if user is None:
        return ''
    return str(get_user_credentials(user).get(field, '') or '').strip()


def set_user_credentials(user, updates: dict, clears=None) -> None:
    """Merge user fields; ``clears`` (iterable of field names) wipes them.
    Empty string in ``updates`` = keep existing (page never echoes)."""
    try:
        prefs = dict(getattr(user, 'preferences', None) or {})
        creds = get_user_credentials(user)
        for field in USER_FIELDS:
            if field in (clears or ()):
                creds.pop(field, None)
            elif field in updates:
                value = str(updates.get(field) or '').strip()
                if value:
                    creds[field] = value
        prefs[USER_KEY] = creds
        user.preferences = prefs
        user.save(update_fields=['preferences'])
    except Exception as e:  # pragma: no cover — DB transient
        logger.warning('user credentials write failed: %s', e)


# ---------------------------------------------------------------------------
# Effective resolution (used by ai_config / backends)
# ---------------------------------------------------------------------------


def resolve_role_key(role: str, env_key: str = '', env_url: str = '') -> tuple:
    """Effective (api_key, base_url) for a text role.

    user role → user default → env → admin role → admin default."""
    user = current_ai_user()
    user_role_key = user_credential(user, f'{role}_api_key')
    user_default_key = user_credential(user, 'api_key')
    user_role_url = user_credential(user, f'{role}_base_url')
    user_default_url = user_credential(user, 'base_url')

    return (
        _first(user_role_key, user_default_key, env_key,
               role_credential(role, 'api_key'),
               role_credential('default', 'api_key')),
        _first(user_role_url, user_default_url, env_url,
               role_credential(role, 'base_url'),
               role_credential('default', 'base_url')),
    )


def resolve_image_token(env_token: str = '') -> str:
    """Effective image token: user image → user doubao(legacy) → env →
    admin image."""
    user = current_ai_user()
    return _first(
        user_credential(user, 'image_token'),
        user_credential(user, 'doubao_token'),
        env_token,
        role_credential('image', 'token'),
    )


def resolve_video_token(env_token: str = '') -> str:
    """Effective video token: user video → user doubao(legacy) → env →
    admin video."""
    user = current_ai_user()
    return _first(
        user_credential(user, 'video_token'),
        user_credential(user, 'doubao_token'),
        env_token,
        role_credential('video', 'token'),
    )
