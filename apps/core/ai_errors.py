"""Unified AI-unconfigured error responses (评审 P2-11).

Every endpoint that gates on an AI key answers with the same message — one
that tells the user WHERE to fill their key and makes the policy explicit
(用你自己的 token，平台不代付) — plus an ``action`` field so frontends can
render a jump button to 参数设置 → 我的 API 密钥.
"""

from django.http import JsonResponse

AI_UNCONFIGURED_MESSAGE = (
    'AI 服务未配置（缺少 API 密钥）——请到「参数设置 → 我的 API 密钥」'
    '填写你自己的 token（平台不代付）')

AI_SETTINGS_ACTION = {
    'label': '去填写我的密钥',
    'url': '/accounts/settings/',
}


def ai_unconfigured_error(status: int = 400) -> JsonResponse:
    """Standard JSON error body for missing AI credentials."""
    return JsonResponse(
        {'error': AI_UNCONFIGURED_MESSAGE, 'action': AI_SETTINGS_ACTION},
        status=status)
