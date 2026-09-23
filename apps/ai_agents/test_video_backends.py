"""Doubao Seedance backend tests: task submission shape, polling
(succeeded / failed / timeout), the download + media save, and the
never-raise error taxonomy."""

import json
import tempfile
import urllib.error
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from .video_backends import generate_seedance_video


class _FakeResponse:
    def __init__(self, data: bytes):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._data


def _json_response(payload) -> _FakeResponse:
    return _FakeResponse(json.dumps(payload).encode('utf-8'))


class SeedanceBackendTests(SimpleTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        # Django 4.1+: self.settings() only applies as a context manager —
        # enable it manually for the whole test, disable in cleanup.
        self._settings = self.settings(MEDIA_ROOT=str(self.root),
                                       MEDIA_URL='/media/')
        self._settings.enable()
        self.addCleanup(self._settings.disable)

    def _call(self, **kwargs):
        return generate_seedance_video('梯度下降', token='sk-test', **kwargs)

    def _request(self, urlopen_mock, index=0):
        return urlopen_mock.call_args_list[index][0][0]

    @mock.patch('apps.ai_agents.video_backends.time.sleep')
    @mock.patch('urllib.request.urlopen')
    def test_success_saves_video_and_shapes_requests(self, urlopen, _sleep):
        mp4 = b'\x00\x00\x00 ftypmp42 fake video'
        urlopen.side_effect = [
            _json_response({'id': 'cgt-123'}),           # create task
            _json_response({'status': 'running'}),       # first poll
            _json_response({'status': 'succeeded',       # second poll
                            'content': {'video_url': 'http://v/x.mp4'}}),
            _FakeResponse(mp4),                          # download
        ]
        result = self._call()
        self.assertTrue(result['success'], result.get('error'))
        self.assertEqual(result['task_id'], 'cgt-123')
        saved = self.root / result['path']
        self.assertTrue(saved.exists())
        self.assertEqual(saved.suffix, '.mp4')
        self.assertEqual(saved.read_bytes(), mp4)
        self.assertEqual(result['url'], '/media/' + result['path'])
        # create: POST to the tasks endpoint with a Bearer token + body
        create = self._request(urlopen, 0)
        self.assertEqual(create.full_url,
                         'https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks')
        self.assertEqual(create.headers['Authorization'], 'Bearer sk-test')
        body = json.loads(create.data.decode('utf-8'))
        self.assertEqual(body['model'], 'doubao-seedance-2-5-260628')
        self.assertEqual(body['content'], [{'type': 'text', 'text': '梯度下降'}])
        self.assertEqual(body['resolution'], '720p')
        self.assertEqual(body['ratio'], '16:9')
        self.assertEqual(body['duration'], 5)
        self.assertFalse(body['watermark'])
        # polls: GET the task by id, same auth
        poll = self._request(urlopen, 1)
        self.assertEqual(poll.full_url,
                         'https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks/cgt-123')
        self.assertEqual(poll.headers['Authorization'], 'Bearer sk-test')
        # final call: the video download itself
        self.assertEqual(self._request(urlopen, 3).full_url, 'http://v/x.mp4')
        _sleep.assert_called_once()  # waited between the two polls

    @mock.patch('apps.ai_agents.video_backends.time.sleep')
    @mock.patch('urllib.request.urlopen')
    def test_model_and_generation_kwargs_pass_through(self, urlopen, _sleep):
        urlopen.side_effect = [
            _json_response({'id': 'cgt-9'}),
            _json_response({'status': 'succeeded',
                            'content': {'video_url': 'http://v/y.mp4'}}),
            _FakeResponse(b'video'),
        ]
        result = generate_seedance_video(
            'p', model='custom-vid', token='sk-test', base_url='http://ark/',
            resolution='1080p', ratio='9:16', duration=10, watermark=True)
        self.assertTrue(result['success'], result.get('error'))
        create = self._request(urlopen)
        self.assertEqual(create.full_url,
                         'http://ark/contents/generations/tasks')
        body = json.loads(create.data.decode('utf-8'))
        self.assertEqual(body['model'], 'custom-vid')
        self.assertEqual(body['resolution'], '1080p')
        self.assertEqual(body['ratio'], '9:16')
        self.assertEqual(body['duration'], 10)
        self.assertTrue(body['watermark'])
        _sleep.assert_not_called()  # succeeded on the first poll

    @mock.patch('apps.ai_agents.video_backends.time.sleep')
    @mock.patch('urllib.request.urlopen')
    def test_mov_url_keeps_its_extension(self, urlopen, _sleep):
        urlopen.side_effect = [
            _json_response({'id': 'cgt-1'}),
            _json_response({'status': 'succeeded',
                            'content': {'video_url': 'http://v/z.mov?sig=1'}}),
            _FakeResponse(b'video'),
        ]
        result = self._call()
        self.assertTrue(result['success'], result.get('error'))
        self.assertEqual((self.root / result['path']).suffix, '.mov')

    @mock.patch('urllib.request.urlopen')
    def test_http_401_fails_with_code(self, urlopen):
        urlopen.side_effect = urllib.error.HTTPError(
            'http://ark/', 401, 'Unauthorized', {}, None)
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('HTTP 401', result['error'])

    @mock.patch('urllib.request.urlopen')
    def test_network_error_fails(self, urlopen):
        urlopen.side_effect = urllib.error.URLError('timeout')
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('网络', result['error'])

    @mock.patch('urllib.request.urlopen')
    def test_missing_token_fails_without_request(self, urlopen):
        result = generate_seedance_video('x', token='')
        self.assertFalse(result['success'])
        self.assertIn('doubao_pic', result['error'])
        urlopen.assert_not_called()

    @mock.patch('urllib.request.urlopen')
    def test_non_json_response_fails(self, urlopen):
        urlopen.side_effect = [_FakeResponse(b'<html>oops</html>')]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('响应格式异常', result['error'])

    @mock.patch('urllib.request.urlopen')
    def test_missing_task_id_fails(self, urlopen):
        urlopen.side_effect = [_json_response({'status': 'queued'})]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('任务 ID', result['error'])

    @mock.patch('urllib.request.urlopen')
    def test_failed_task_reports_api_message(self, urlopen):
        urlopen.side_effect = [
            _json_response({'id': 'cgt-2'}),
            _json_response({'status': 'failed',
                            'error': {'code': 'X', 'message': '内容审核未通过'}}),
        ]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('内容审核未通过', result['error'])

    @mock.patch('apps.ai_agents.video_backends.time.sleep')
    @mock.patch('urllib.request.urlopen')
    def test_poll_timeout_fails(self, urlopen, _sleep):
        # timeout=1 clamps to one poll interval: the first poll already
        # exceeds the deadline and every answer stays "running".
        urlopen.side_effect = lambda *a, **k: _json_response(
            {'id': 'cgt-3', 'status': 'running'})
        result = self._call(timeout=1)
        self.assertFalse(result['success'])
        self.assertIn('超时', result['error'])

    @mock.patch('apps.ai_agents.video_backends.time.sleep')
    @mock.patch('urllib.request.urlopen')
    def test_succeeded_without_video_url_fails(self, urlopen, _sleep):
        urlopen.side_effect = [
            _json_response({'id': 'cgt-4'}),
            _json_response({'status': 'succeeded', 'content': {}}),
        ]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('无视频数据', result['error'])

    @mock.patch('apps.ai_agents.video_backends.time.sleep')
    @mock.patch('urllib.request.urlopen')
    def test_download_failure_fails(self, urlopen, _sleep):
        urlopen.side_effect = [
            _json_response({'id': 'cgt-5'}),
            _json_response({'status': 'succeeded',
                            'content': {'video_url': 'http://v/x.mp4'}}),
            urllib.error.URLError('refused'),
        ]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('下载失败', result['error'])

    @mock.patch('apps.ai_agents.video_backends.time.sleep')
    @mock.patch('urllib.request.urlopen')
    def test_poll_network_error_fails(self, urlopen, _sleep):
        urlopen.side_effect = [
            _json_response({'id': 'cgt-6'}),
            urllib.error.URLError('refused'),
        ]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('查询失败', result['error'])
