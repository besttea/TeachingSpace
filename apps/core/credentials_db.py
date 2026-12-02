"""DB-backed AI credentials — TWO layers (user request 2026-12-02,
corrected): **every teacher configures their OWN token**, the platform
global key is only the fallback.

Layers (highest wins):
    1. the current user's own credentials (User.preferences['ai_credentials'])
    2. environment variables (.env — operator lock)
    3. the admin-configured platform credentials (PlatformSetting)

The "current user" travels through requests (AICredentialMiddleware) and
Celery tasks (set_ai_user at task start) via a contextvar, so the no-arg
``ai_config.api_key()`` stays signature-compatible while being per-user.

Security:
- values are NEVER rendered back (settings page shows configured-status
  only; empty input = keep, explicit clear checkboxes wipe a value);
- the AI audit log records prompts/models, never credentials;
- a user's key only affects AI calls triggered BY that user (own
  generations, own chat); other users keep their own or the fallbacks.
"""

import contextvars
import logging

logger = logging.getLogger(__name__)

#: PlatformSetting key (admin global fallback layer).
KEY = 'ai_credentials'

#: User.preferences key holding the per-teacher credential dict.
USER_KEY = 'ai_credentials'

#: Per-user credential fields.
USER_FIELDS = ('api_key', 'base_url', 'doubao_token')

_current_user = contextvars.ContextVar('ai_current_user', default=None)


def set_ai_user(user):
    """Bind the current user for per-user credential resolution (call at
    request start and at AI task start; the task user is its owner).
    Returns the context token (pass to ContextVar.reset to unbind)."""
    return _current_user.set(user)


def current_ai_user():
    return _current_user.get()


# ---------------------------------------------------------------------------
# Platform (admin) layer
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
    """Merge ``updates`` into the platform credentials (empty = keep)."""
    try:
        from apps.core.settings_db import set_platform_setting

        creds = get_ai_credentials()
        for provider, fields in updates.items():
            if not isinstance(fields, dict):
                continue
            section = creds.get(provider)
            if not isinstance(section, dict):
                section = {}
            for field, value in fields.items():
                value = str(value or '').strip()
                if value:
                    section[field] = value
            creds[provider] = section
        set_platform_setting(KEY, creds, category='ai',
                             description='平台全局 AI 密钥（管理员，用户个人密钥优先）')
    except Exception as e:  # pragma: no cover — DB transient
        logger.warning('ai_credentials write failed: %s', e)


def credential(provider: str, field: str, env_value: str = '') -> str:
    """Platform-layer value: env first, admin DB fallback."""
    if env_value:
        return env_value
    section = get_ai_credentials().get(provider)
    if isinstance(section, dict):
        return str(section.get(field, '') or '').strip()
    return ''


def doubao_token() -> str:
    """Effective Doubao token: user → env → admin DB."""
    from django.conf import settings

    user = current_ai_user()
    if user is not None:
        own = user_credential(user, 'doubao_token')
        if own:
            return own
    return credential('doubao', 'token',
                      getattr(settings, 'DOUBAO_IMAGE_API_KEY', ''))


# ---------------------------------------------------------------------------
# Per-user layer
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
