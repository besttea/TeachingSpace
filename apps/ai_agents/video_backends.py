"""Video-generation backends — direct API calls, no model routing.

``generate_seedance_video`` talks to the Volcengine Ark video API
(Doubao Seedance). Unlike the image API, video generation is
**task-based** — the work is submitted, then polled until it finishes:

    POST {base_url}/contents/generations/tasks
    Authorization: Bearer <token>
    {"model": ..., "content": [{"type": "text", "text": ...}],
     "resolution": "720p", "ratio": "16:9", "duration": 5,
     "watermark": false}
    -> {"id": "cgt-..."}

    GET {base_url}/contents/generations/tasks/{id}
    -> {"status": "queued" | "running" | "succeeded" | "failed", ...}
       succeeded carries ``content.video_url``

That ``url`` is only valid ~24 hours (and Seedance 2.5 caps downloads at
100), so the video is downloaded and saved into ``media/videos/ai/`` as
soon as the task succeeds.

Pure stdlib (urllib) — no new dependencies. The function NEVER raises:
every failure returns ``{'success': False, 'error': ...}`` so callers can
wire their fallback (e.g. the Manim animation path in VideoSkill).
"""

import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

#: Default Ark endpoint (overridable via DOUBAO_VIDEO_BASE_URL).
_DEFAULT_BASE_URL = 'https://ark.cn-beijing.volces.com/api/v3'

#: Preset used when neither the skill knob nor the caller passes one.
_DEFAULT_RESOLUTION = '720p'
_DEFAULT_RATIO = '16:9'
_DEFAULT_DURATION = 5

#: Poll cadence + create/download timeouts (seconds).
_POLL_INTERVAL = 5
_HTTP_TIMEOUT = 120

#: Media subdirectory for AI-generated videos (MEDIA_ROOT-relative).
_OUTPUT_DIR = Path('videos') / 'ai'

_TERMINAL_FAILURES = ('failed', 'cancelled')


def _save_video_bytes(data: bytes, suffix: str = '.mp4') -> Path:
    """Write raw video bytes under MEDIA_ROOT/videos/ai/, return the path."""
    dest_dir = Path(settings.MEDIA_ROOT) / _OUTPUT_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:16]
    dest = dest_dir / f'{int(time.time())}_{digest}{suffix}'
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


def generate_seedance_video(prompt, model='', token='', base_url='',
                            resolution='', ratio='', duration=0,
                            watermark=False, timeout=300) -> dict:
    """Text-to-video via Doubao Seedance (Volcengine Ark). Never raises.

    Submits the task, polls until it reaches a terminal status, downloads
    the result and saves it under ``media/videos/ai/``.

    Returns ``{'success': True, 'path', 'url', 'duration_ms', 'task_id'}``
    on success or ``{'success': False, 'error', 'duration_ms'}`` on failure
    (every failure is logged with its cause).
    """
    start = time.monotonic()

    def elapsed() -> int:
        return int((time.monotonic() - start) * 1000)

    def fail(message):
        return {'success': False, 'error': message, 'duration_ms': elapsed()}

    token = (token or '').strip()
    if not token:
        logger.warning('seedance skipped: no doubao_pic token')
        return fail('缺少豆包视频密钥（doubao_pic）')

    base = (base_url or _DEFAULT_BASE_URL).rstrip('/')
    tasks_endpoint = f'{base}/contents/generations/tasks'
    body = {
        'model': model or getattr(settings, 'DOUBAO_VIDEO_MODEL', '')
                 or 'doubao-seedance-2-5-260628',
        'content': [{'type': 'text', 'text': prompt}],
        'resolution': resolution or _DEFAULT_RESOLUTION,
        'ratio': ratio or _DEFAULT_RATIO,
        'duration': int(duration or _DEFAULT_DURATION),
        'watermark': bool(watermark),
    }
    headers = {'Authorization': f'Bearer {token}',
               'Content-Type': 'application/json'}
    request = urllib.request.Request(
        tasks_endpoint, data=json.dumps(body).encode('utf-8'),
        headers=headers, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        detail = ''
        try:
            detail = e.read()[:300].decode('utf-8', errors='replace')
        except Exception:
            pass
        logger.warning('seedance HTTP %s: %s', e.code, detail)
        return fail(f'豆包视频请求失败（HTTP {e.code}）')
    except urllib.error.URLError as e:
        logger.warning('seedance network error: %s', e.reason)
        return fail('豆包视频请求失败（网络/超时）')
    except Exception as e:
        logger.exception('seedance task submission failed')
        return fail(f'豆包视频请求失败（{e}）')

    try:
        payload = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as e:
        logger.warning('seedance response is not JSON: %s', e)
        return fail('豆包视频响应格式异常')
    task_id = payload.get('id') if isinstance(payload, dict) else None
    if not task_id:
        logger.warning('seedance response has no task id: %s', raw[:300])
        return fail('豆包视频响应缺少任务 ID')

    # Poll the task until it leaves the queue/running state. ``timeout``
    # bounds the whole wait — enforced on the clock AND on a poll count, so
    # the loop can never spin forever (a patched/frozen clock, or a task
    # stuck in "running" whose responses arrive instantly, still stop).
    timeout = max(int(timeout), _POLL_INTERVAL)
    deadline = start + timeout
    max_polls = max(1, timeout // _POLL_INTERVAL)
    status = ''
    video_url = ''
    for _ in range(max_polls):
        try:
            poll = urllib.request.Request(
                f'{tasks_endpoint}/{task_id}',
                headers={'Authorization': f'Bearer {token}'})
            with urllib.request.urlopen(poll, timeout=_HTTP_TIMEOUT) as response:
                raw = response.read()
        except urllib.error.HTTPError as e:
            detail = ''
            try:
                detail = e.read()[:300].decode('utf-8', errors='replace')
            except Exception:
                pass
            logger.warning('seedance poll HTTP %s: %s', e.code, detail)
            return fail(f'豆包视频查询失败（HTTP {e.code}）')
        except urllib.error.URLError as e:
            logger.warning('seedance poll network error: %s', e.reason)
            return fail('豆包视频查询失败（网络/超时）')
        except Exception as e:
            logger.exception('seedance poll failed')
            return fail(f'豆包视频查询失败（{e}）')

        try:
            payload = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError) as e:
            logger.warning('seedance poll response is not JSON: %s', e)
            return fail('豆包视频响应格式异常')
        if not isinstance(payload, dict):
            logger.warning('seedance poll response is not an object: %s', raw[:300])
            return fail('豆包视频响应格式异常')
        status = str(payload.get('status') or '')
        if status == 'succeeded':
            content = payload.get('content')
            video_url = (content or {}).get('video_url') if isinstance(content, dict) else ''
            if not video_url:
                logger.warning('seedance succeeded without video_url: %s', raw[:300])
                return fail('豆包视频响应无视频数据')
            break
        if status in _TERMINAL_FAILURES:
            error = payload.get('error')
            message = error.get('message') if isinstance(error, dict) else ''
            logger.warning('seedance task %s: %s', status, message or raw[:300])
            return fail(f'豆包视频生成失败（{message or status}）')
        if time.monotonic() >= deadline:
            break
        time.sleep(_POLL_INTERVAL)
    else:
        status = status or 'unknown'
    if not video_url:
        logger.warning('seedance task %s timed out after %ss (status=%s)',
                       task_id, timeout, status or 'unknown')
        return fail(f'豆包视频生成超时（{timeout} 秒，状态 {status or "unknown"}）')

    try:
        download = urllib.request.Request(
            video_url, headers={'User-Agent': 'TeachingSpace/1.0'})
        with urllib.request.urlopen(download, timeout=_HTTP_TIMEOUT) as response:
            data = response.read()
    except urllib.error.URLError as e:
        logger.warning('seedance video download failed: %s', e.reason)
        return fail('豆包视频下载失败')
    except Exception as e:
        logger.warning('seedance video download failed: %s', e)
        return fail('豆包视频数据解析失败')

    if not data:
        return fail('豆包视频响应无视频数据')
    suffix = '.mov' if video_url.split('?')[0].lower().endswith('.mov') else '.mp4'
    try:
        dest = _save_video_bytes(data, suffix=suffix)
    except Exception as e:
        logger.exception('seedance save failed')
        return fail(f'豆包视频保存失败（{e}）')
    result = _media_paths(dest)
    result.update({'success': True, 'duration_ms': elapsed(), 'task_id': task_id})
    logger.info('seedance video saved: %s', result['path'])
    return result
