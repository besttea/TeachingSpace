"""AI model/provider selection — multi-provider support.

Providers are declared in ``settings.AI_PROVIDERS``; the active one is
chosen via ``settings.AI_PROVIDER`` (env: ``AI_PROVIDER``). Every provider
is Anthropic-API-compatible (DeepSeek exposes an Anthropic-compatible
endpoint at https://api.deepseek.com/anthropic), so one SDK client serves
all of them — only key/base_url/model change.

Model routing is layered (highest wins): the web settings page
(PlatformSetting ``ai_models``, see :func:`ai_models_override`) → env
(``AI_ACTIVE_MODEL`` / ``AI_MODEL`` / ``AI_*_MODEL``) → provider default.
API keys and base URLs stay env-only, never DB.

Examples (.env):
    AI_PROVIDER=anthropic                  # default; uses ANTHROPIC_API_KEY
    AI_PROVIDER=deepseek                   # uses the deepseek_Api env var
    AI_MODEL=deepseek-reasoner             # optional model override
    doubao_pic=sk-...                      # Doubao Seedream image API token
"""

import logging

from django.conf import settings

logger = logging.getLogger(__name__)

#: Model suggestions for the settings-page model card (free text + datalist).
KNOWN_MODELS = [
    'claude-sonnet-4-5-20250929',
    'claude-haiku-4-5-20251001',
    'deepseek-reasoner',
    'deepseek-chat',
    'deepseek-flash',
]

#: Image-generation backends selectable on the settings page.
IMAGE_BACKENDS = [
    ('doubao_seedream', '豆包 Seedream（直接文生图）'),
    ('manim', 'Manim 静帧（AI 脚本 + 本地渲染）'),
]

#: Video-generation backends selectable on the settings page: Doubao
#: produces the video directly; Manim is the two-stage route (the text
#: model writes a Manim script, then it is rendered locally).
VIDEO_BACKENDS = [
    ('doubao_seedance', '豆包 Seedance（直接文生视频）'),
    ('manim', 'Manim 动画（大模型生成脚本 + 本地渲染）'),
]


def providers() -> dict:
    return getattr(settings, 'AI_PROVIDERS', {}) or {}


def active_provider() -> dict:
    """The currently selected provider dict (falls back to anthropic)."""
    name = provider_name()
    return providers().get(name) or providers().get('anthropic') or {}


def provider_name() -> str:
    return getattr(settings, 'AI_PROVIDER', 'anthropic')


def _role_resolution(role: str) -> tuple:
    """(api_key, base_url) for a text role via apps.core.credentials_db:
    user role → user default → env → admin role → admin default."""
    from apps.core.credentials_db import resolve_role_key
    return resolve_role_key(
        role,
        env_key=active_provider().get('api_key', '') or '',
        env_url=active_provider().get('base_url', '') or '')


def role_api_key(role: str) -> str:
    return _role_resolution(role)[0]


def role_base_url(role: str) -> str:
    return _role_resolution(role)[1]


def api_key() -> str:
    """API key of the active provider (default/chat role resolution)."""
    return role_api_key('default')


def base_url() -> str:
    """Base URL of the active provider ('' = official endpoint)."""
    return role_base_url('default')


def image_token() -> str:
    """Effective image-generation token (user image → env → admin image)."""
    from apps.core.credentials_db import resolve_image_token
    from django.conf import settings
    return resolve_image_token(
        env_token=getattr(settings, 'DOUBAO_IMAGE_API_KEY', ''))


def video_token() -> str:
    """Effective video-generation token (user video → env → admin video)."""
    from apps.core.credentials_db import resolve_video_token
    from django.conf import settings
    return resolve_video_token(
        env_token=getattr(settings, 'DOUBAO_VIDEO_API_KEY', ''))


def ai_models_override() -> dict:
    """Web-tunable model routing overrides (PlatformSetting ``ai_models``).

    Keys: default/planner/worker/grader/image/image_backend and
    video/video_backend — plain strings. Empty/missing keys fall through to
    env/settings defaults. Defensive: any DB failure returns {} so routing
    never 500s on a settings read.
    """
    try:
        from apps.core.settings_db import get_platform_setting
        value = get_platform_setting('ai_models', {}) or {}
        if not isinstance(value, dict):
            return {}
        return {str(k): str(v).strip()
                for k, v in value.items() if str(v).strip()}
    except Exception as e:  # pragma: no cover — DB may be mid-migrate
        logger.warning('ai_models DB layer unavailable: %s', e)
        return {}


def model_name() -> str:
    """Model to use.

    Precedence: the settings page's ``ai_models['default']`` override →
    settings.AI_ACTIVE_MODEL (app-specific, immune to host harness env
    vars) → settings.AI_MODEL → the active provider's default.
    """
    db_model = ai_models_override().get('default', '')
    if db_model:
        return db_model
    active = getattr(settings, 'AI_ACTIVE_MODEL', '')
    if active:
        return active
    return getattr(settings, 'AI_MODEL', '') or active_provider().get('default_model', '')


def is_configured() -> bool:
    """Whether the active provider has an API key."""
    return bool(api_key())
