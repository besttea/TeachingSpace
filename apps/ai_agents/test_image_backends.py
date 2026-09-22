"""Doubao Seedream backend tests: Ark API request shape, url/b64_json
handling, media save, and the never-raise error taxonomy."""

import base64
import json
import tempfile
import urllib.error
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from .image_backends import generate_seedream_image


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


class SeedreamBackendTests(SimpleTestCase):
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
        return generate_seedream_image('螺旋', token='sk-test', **kwargs)

    def _request(self, urlopen_mock, index=0):
        return urlopen_mock.call_args_list[index][0][0]

    @mock.patch('urllib.request.urlopen')
    def test_url_response_saves_image_and_shapes_request(self, urlopen):
        png = b'\x89PNG fake bytes'
        urlopen.side_effect = [
            _json_response({'data': [{'url': 'http://img/x.png'}]}),
            _FakeResponse(png),
        ]
        result = self._call()
        self.assertTrue(result['success'], result.get('error'))
        saved = self.root / result['path']
        self.assertTrue(saved.exists())
        self.assertEqual(saved.read_bytes(), png)
        self.assertEqual(result['url'], '/media/' + result['path'])
        # first call: the generations endpoint with a Bearer token
        request = self._request(urlopen, 0)
        self.assertEqual(request.full_url,
                         'https://ark.cn-beijing.volces.com/api/v3/images/generations')
        self.assertEqual(request.headers['Authorization'], 'Bearer sk-test')
        body = json.loads(request.data.decode('utf-8'))
        self.assertEqual(body['model'], 'doubao-seedream-5-0-pro-260628')
        self.assertEqual(body['prompt'], '螺旋')
        self.assertEqual(body['size'], '1024x1024')
        self.assertEqual(body['response_format'], 'url')
        self.assertFalse(body['watermark'])
        # second call: the image download itself
        self.assertEqual(self._request(urlopen, 1).full_url, 'http://img/x.png')

    @mock.patch('urllib.request.urlopen')
    def test_model_size_watermark_kwargs_pass_through(self, urlopen):
        urlopen.side_effect = [
            _json_response({'data': [{'url': 'http://img/x.png'}]}),
            _FakeResponse(b'x'),
        ]
        result = generate_seedream_image('p', model='custom-img', size='2K',
                                         token='sk-test', base_url='http://ark/',
                                         watermark=True)
        self.assertTrue(result['success'])
        body = json.loads(self._request(urlopen).data.decode('utf-8'))
        self.assertEqual(body['model'], 'custom-img')
        self.assertEqual(body['size'], '2K')
        self.assertTrue(body['watermark'])
        self.assertEqual(self._request(urlopen).full_url,
                         'http://ark/images/generations')

    @mock.patch('urllib.request.urlopen')
    def test_b64_json_response_is_decoded(self, urlopen):
        png = b'\x89PNG b64 bytes'
        urlopen.side_effect = [_json_response(
            {'data': [{'b64_json': base64.b64encode(png).decode()}]})]
        result = self._call()
        self.assertTrue(result['success'], result.get('error'))
        self.assertEqual((self.root / result['path']).read_bytes(), png)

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
        result = generate_seedream_image('x', token='')
        self.assertFalse(result['success'])
        self.assertIn('doubao_pic', result['error'])
        urlopen.assert_not_called()

    @mock.patch('urllib.request.urlopen')
    def test_empty_data_list_fails(self, urlopen):
        urlopen.side_effect = [_json_response({'data': []})]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('无图片数据', result['error'])

    @mock.patch('urllib.request.urlopen')
    def test_non_json_response_fails(self, urlopen):
        urlopen.side_effect = [_FakeResponse(b'<html>oops</html>')]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('响应格式异常', result['error'])

    @mock.patch('urllib.request.urlopen')
    def test_download_failure_fails(self, urlopen):
        urlopen.side_effect = [
            _json_response({'data': [{'url': 'http://img/x.png'}]}),
            urllib.error.URLError('refused'),
        ]
        result = self._call()
        self.assertFalse(result['success'])
        self.assertIn('下载失败', result['error'])
