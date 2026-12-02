"""DB-backed AI credentials (settings page, admin only) — the web-editable
credential layer (user request 2026-12-02: the settings page had model
selection but no API token input, blocking real deployments).

Priority: **env > DB** — an operator-set environment variable locks the
credential and the web layer cannot override it; when env is empty the DB
value takes effect, so a non-technical admin can configure providers
without touching ``.env`` or restarting the service.

Security:
- values are NEVER rendered back to the browser (the settings page shows
  configured-status only; empty input = keep existing value);
- the AI audit log records prompts/models, never credentials;
- only staff can write (the settings view gates the section).
"""

import logging

logger = logging.getLogger(__name__)

#: PlatformSetting key holding {'anthropic': {'api_key','base_url'},
#:                              'deepseek':   {'api_key','base_url'},
#:                              'doubao':     {'token'}}
KEY = 'ai_credentials'


def get_ai_credentials() -> dict:
    """All stored credentials (defensive: never raises on DB trouble)."""
    try:
        from apps.core.settings_db import get_platform_setting
        value = get_platform_setting(KEY, {}) or {}
        return value if isinstance(value, dict) else {}
    except Exception as e:  # pragma: no cover — DB mid-migrate
        logger.warning('ai_credentials read failed: %s', e)
        return {}


def set_ai_credentials(updates: dict) -> None:
    """Merge ``updates`` into the stored credentials. Non-dict sections or
    empty string values are skipped (empty = keep existing)."""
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
                             description='AI 服务密钥（仅管理员可改，env 优先，页面永不明文回显）')
    except Exception as e:  # pragma: no cover — DB transient
        logger.warning('ai_credentials write failed: %s', e)


def credential(provider: str, field: str, env_value: str = '') -> str:
    """The effective credential value: env first, DB fallback."""
    if env_value:
        return env_value
    section = get_ai_credentials().get(provider)
    if isinstance(section, dict):
        return str(section.get(field, '') or '').strip()
    return ''


def doubao_token() -> str:
    """The effective Doubao (image+video) token: env first, DB fallback."""
    from django.conf import settings
    return credential('doubao', 'token',
                      getattr(settings, 'DOUBAO_IMAGE_API_KEY', ''))
