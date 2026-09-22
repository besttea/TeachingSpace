"""Image-generation backends — direct API calls, no model routing.

``generate_seedream_image`` talks to the Volcengine Ark image API
(Doubao Seedream, OpenAI-compatible):

    POST {base_url}/images/generations
    Authorization: Bearer <token>
    {"model": ..., "prompt": ..., "size": ..., "response_format": "url",
     "watermark": false}

Response ``{"data": [{"url": ... | "b64_json": ...}]}``. The returned
``url`` is only valid ~24 hours, so the image is downloaded and saved into
``media/images/ai/`` immediately.

Pure stdlib (urllib) — no new dependencies. The function NEVER raises:
every failure returns ``{'success': False, 'error': ...}`` so callers can
wire their fallback (e.g. the Manim still-frame path in ImageSkill).
"""

import base64
import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

#: Default Ark endpoint (overridable via DOUBAO_IMAGE_BASE_URL).
_DEFAULT_BASE_URL = 'https://ark.cn-beijing.volces.com/api/v3'

#: Preset used when neither the skill knob nor the caller passes one.
_DEFAULT_SIZE = '1024x1024'

#: Media subdirectory for AI-generated images (MEDIA_ROOT-relative).
_OUTPUT_DIR = Path('images') / 'ai'


def _save_image_bytes(data: bytes) -> Path:
    """Write raw image bytes under MEDIA_ROOT/images/ai/, return the path."""
    dest_dir = Path(settings.MEDIA_ROOT) / _OUTPUT_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:16]
    dest = dest_dir / f'{int(time.time())}_{digest}.png'
    dest.write_bytes(data)
    return dest


def _media_paths(dest: Path) -> dict:
    """MEDIA-relative posix path + MEDIA_URL-prefixed URL for a saved file."""
    try:
        rel = dest.relative_to(Path(settings.MEDIA_ROOT))
    except ValueError:
        rel = dest.name  # MEDIA_ROOT mismatch — fall back to the basename
    path = rel.as_posix()
    return {'path': path, 'url': f'{settings.MEDIA_URL}{path}'}


def generate_seedream_image(prompt, model='', size='', token='',
                            base_url='', watermark=False) -> dict:
    """Text-to-image via Doubao Seedream (Volcengine Ark). Never raises.

    Returns ``{'success': True, 'path', 'url', 'duration_ms'}`` on success
    or ``{'success': False, 'error', 'duration_ms'}`` on failure (logged).
    """
    start = time.monotonic()

    def elapsed() -> int:
        return int((time.monotonic() - start) * 1000)

    def fail(message):
        return {'success': False, 'error': message, 'duration_ms': elapsed()}

    token = (token or '').strip()
    if not token:
        logger.warning('seedream skipped: no doubao_pic token')
        return fail('缺少豆包生图密钥（doubao_pic）')

    endpoint = (base_url or _DEFAULT_BASE_URL).rstrip('/') + '/images/generations'
    body = {
        'model': model or getattr(settings, 'DOUBAO_IMAGE_MODEL', '')
                 or 'doubao-seedream-5-0-pro-260628',
        'prompt': prompt,
        'size': size or _DEFAULT_SIZE,
        'response_format': 'url',
        'watermark': bool(watermark),
    }
    request = urllib.request.Request(
        endpoint, data=json.dumps(body).encode('utf-8'),
        headers={'Authorization': f'Bearer {token}',
                 'Content-Type': 'application/json'},
        method='POST')
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        detail = ''
        try:
            detail = e.read()[:300].decode('utf-8', errors='replace')
        except Exception:
            pass
        logger.warning('seedream HTTP %s: %s', e.code, detail)
        return fail(f'豆包生图请求失败（HTTP {e.code}）')
    except urllib.error.URLError as e:
        logger.warning('seedream network error: %s', e.reason)
        return fail('豆包生图请求失败（网络/超时）')
    except Exception as e:
        logger.exception('seedream request failed')
        return fail(f'豆包生图请求失败（{e}）')

    try:
        payload = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as e:
        logger.warning('seedream response is not JSON: %s', e)
        return fail('豆包生图响应格式异常')
    items = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        logger.warning('seedream response has no image data: %s', raw[:300])
        return fail('豆包生图响应无图片数据')
    item = items[0]

    try:
        if item.get('url'):
            download = urllib.request.Request(
                item['url'], headers={'User-Agent': 'TeachingSpace/1.0'})
            with urllib.request.urlopen(download, timeout=120) as response:
                data = response.read()
        elif item.get('b64_json'):
            data = base64.b64decode(item['b64_json'])
        else:
            logger.warning('seedream item has neither url nor b64_json')
            return fail('豆包生图响应无图片数据')
    except urllib.error.URLError as e:
        logger.warning('seedream image download failed: %s', e.reason)
        return fail('豆包生图下载失败')
    except Exception as e:
        logger.warning('seedream image decode/download failed: %s', e)
        return fail('豆包生图数据解析失败')

    if not data:
        return fail('豆包生图响应无图片数据')
    try:
        dest = _save_image_bytes(data)
    except Exception as e:
        logger.exception('seedream save failed')
        return fail(f'豆包生图保存失败（{e}）')
    result = _media_paths(dest)
    result.update({'success': True, 'duration_ms': elapsed()})
    logger.info('seedream image saved: %s', result['path'])
    return result
