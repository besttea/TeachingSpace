"""Cell-level AI generation tests: the four skills (text/code/image/video),
their endpoints and the async video task (lesson editor AI toolbar)."""

import json
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from .models import Cell, Chapter, Course, Lesson


def _make_user(username, user_type='instructor'):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com',
        password='StrongPass123!', user_type=user_type)


class CellAISetup(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = _make_user('teacher')
        self.student = _make_user('student', 'student')
        self.course = Course.objects.create(
            title='AI 单元格课程', slug='ai-cell-course',
            instructor=self.instructor, difficulty_level='beginner')
        chapter = Chapter.objects.create(course=self.course, title='第1章',
                                         order=1)
        self.lesson = Lesson.objects.create(chapter=chapter, title='单元1',
                                            order=1, status='published')
        self.text_cell = Cell.objects.create(
            lesson=self.lesson, cell_type='text', order=0, data={'markdown': ''})
        self.code_cell = Cell.objects.create(
            lesson=self.lesson, cell_type='code', order=1,
            data={'source': '', 'output': '', 'execution_count': 0})
        self.image_cell = Cell.objects.create(
            lesson=self.lesson, cell_type='image', order=2,
            data={'url': '', 'caption': '', 'alt_text': ''})
        self.video_cell = Cell.objects.create(
            lesson=self.lesson, cell_type='video', order=3,
            data={'url': '', 'source_type': 'youtube', 'caption': ''})
        self.client.force_login(self.instructor)

    def _post(self, url_name, cell, payload):
        return self.client.post(reverse(url_name, args=[cell.id]),
                                data=json.dumps(payload),
                                content_type='application/json')


class CellSkillTests(TestCase):
    """The four cell skills against a mocked harness."""

    def setUp(self):
        from django.core.cache import cache
        from apps.core.settings_db import set_platform_setting
        cache.clear()
        # Explicit Manim backends: the image/video skills now default to the
        # Doubao APIs, and the manim-path tests below must stay explicit.
        set_platform_setting('ai_models', {'image_backend': 'manim',
                                           'video_backend': 'manim'},
                             category='ai')

    def _patch(self, return_value):
        patcher = mock.patch(
            'apps.ai_agents.skills.cell_skills.HarnessCore.call',
            return_value=return_value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _patch_validator(self, problems=None):
        patcher = mock.patch(
            'apps.video_generator.script_validator.validate_script',
            return_value=problems or [])
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_text_skill(self):
        call_mock = self._patch('## 标题\n\n正文内容')
        from apps.ai_agents.skills import TextSkill
        result = TextSkill().run('列表', context='素材')
        self.assertIn('正文内容', result['content'])
        prompt = call_mock.call_args[0][0]
        self.assertIn('Ground the content in this material', prompt)

    def test_code_skill_strips_nothing_extra(self):
        self._patch('```python\nprint(1)\n```')
        from apps.ai_agents.skills import CodeSkill
        result = CodeSkill().run('打印')
        self.assertEqual(result['content'], '```python\nprint(1)\n```')

    def test_image_skill_strips_fences(self):
        self._patch_validator()
        self._patch('```python\nfrom manim import *\n```')
        from apps.ai_agents.skills import ImageSkill
        result = ImageSkill().run('螺旋')
        self.assertEqual(result['script'], 'from manim import *')
        self.assertTrue(result['validated'])

    def test_video_skill_strips_fences(self):
        self._patch_validator()
        self._patch('```python\nfrom manim import *\nclass S(Scene):\n    pass\n```')
        from apps.ai_agents.skills import VideoSkill
        result = VideoSkill().run('梯度下降')
        self.assertIn('class S(Scene)', result['script'])
        self.assertTrue(result['validated'])

    def test_manim_repair_loop_fixes_broken_script(self):
        """First script is invalid → validator feedback goes back to the
        model → the repaired script is accepted (user-reported failure
        mode: unterminated string literal)."""
        calls = []

        def fake_call(prompt, **kwargs):
            calls.append(prompt)
            if 'REJECTED' in prompt:
                return 'class S(Scene):\n    def construct(self):\n        pass'
            return 'class S(Scene):\n    def construct(self):\n        self.add("unterminated'

        validator = mock.patch(
            'apps.video_generator.script_validator.validate_script')
        mock_validator = validator.start()
        self.addCleanup(validator.stop)
        mock_validator.side_effect = lambda script: (
            [] if script.strip().endswith('pass') else
            ['语法错误: unterminated string literal (detected at line 5)'])

        harness = mock.patch(
            'apps.ai_agents.skills.cell_skills.HarnessCore.call',
            side_effect=fake_call)
        harness.start()
        self.addCleanup(harness.stop)

        from apps.ai_agents.skills import ImageSkill
        result = ImageSkill().run('螺旋')
        self.assertTrue(result['validated'], result.get('error'))
        self.assertEqual(len(calls), 2)
        self.assertIn('REJECTED', calls[1])
        self.assertIn('unterminated', calls[1])

    def test_manim_repair_exhausted_returns_error(self):
        self._patch('class S(Scene):\n    def construct(self):\n        pass')
        validator = mock.patch(
            'apps.video_generator.script_validator.validate_script',
            return_value=['语法错误: x'])
        validator.start()
        self.addCleanup(validator.stop)

        from apps.ai_agents.skills import ImageSkill
        result = ImageSkill().run('螺旋')
        self.assertFalse(result['validated'])
        self.assertIn('脚本校验失败', result['error'])

    def test_harness_failure_returns_error(self):
        self._patch(None)
        mock.patch(
            'apps.ai_agents.skills.cell_skills.HarnessCore.call',
            side_effect=RuntimeError('boom')).start()
        from apps.ai_agents.skills import TextSkill
        result = TextSkill().run('x')
        self.assertEqual(result['content'], '')
        self.assertIn('boom', result['error'])
        mock.patch.stopall()

    # -- Doubao Seedream backend (the new image default) --------------------

    def _store_models(self, value):
        from apps.core.settings_db import set_platform_setting
        set_platform_setting('ai_models', value, category='ai')

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedream_image')
    def test_seedream_success_skips_the_harness(self, generator):
        generator.return_value = {'success': True, 'path': 'images/ai/x.png',
                                  'url': '/media/images/ai/x.png',
                                  'duration_ms': 300}
        # the harness must not be touched at all on the Seedream path
        mock.patch(
            'apps.ai_agents.skills.cell_skills.HarnessCore.call',
            side_effect=AssertionError('harness called on seedream path')).start()
        self._store_models({'image_backend': 'doubao_seedream'})
        from apps.ai_agents.skills import ImageSkill
        result = ImageSkill().run('螺旋')
        self.assertEqual(result['backend'], 'doubao_seedream')
        self.assertEqual(result['url'], '/media/images/ai/x.png')
        self.assertEqual(result['description'], '螺旋')
        mock.patch.stopall()

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedream_image')
    def test_seedream_is_the_default_backend(self, generator):
        """Pins the requirement: 默认生图模型采用豆包 Seedream."""
        generator.return_value = {'success': True, 'path': 'images/ai/x.png',
                                  'url': '/media/images/ai/x.png',
                                  'duration_ms': 300}
        self._patch(None)
        from django.core.cache import cache
        from apps.accounts.models import PlatformSetting
        PlatformSetting.objects.all().delete()  # drop the setUp manim row
        cache.clear()  # ...and the settings cache that still holds it
        from apps.ai_agents.skills import ImageSkill
        result = ImageSkill().run('螺旋')
        self.assertEqual(result['backend'], 'doubao_seedream')
        generator.assert_called_once()

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedream_image')
    def test_seedream_failure_falls_back_to_manim(self, generator):
        generator.return_value = {'success': False, 'error': '网络失败'}
        self._patch_validator()
        self._patch('class S(Scene):\n    def construct(self):\n        pass')
        self._store_models({'image_backend': 'doubao_seedream'})
        from apps.ai_agents.skills import ImageSkill
        result = ImageSkill().run('螺旋')
        self.assertEqual(result['backend'], 'manim')
        self.assertTrue(result['validated'], result.get('error'))

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedream_image')
    def test_db_image_model_passed_through(self, generator):
        generator.return_value = {'success': True, 'path': 'images/ai/x.png',
                                  'url': '/media/images/ai/x.png',
                                  'duration_ms': 300}
        self._store_models({'image_backend': 'doubao_seedream',
                            'image': 'custom-img'})
        from apps.ai_agents.skills import ImageSkill
        ImageSkill().run('螺旋')
        self.assertEqual(generator.call_args.kwargs['model'], 'custom-img')

    # -- Doubao Seedance backend (the new video default) --------------------

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedance_video')
    def test_seedance_success_skips_the_harness(self, generator):
        generator.return_value = {'success': True, 'path': 'videos/ai/x.mp4',
                                  'url': '/media/videos/ai/x.mp4',
                                  'duration_ms': 42000, 'task_id': 'cgt-1'}
        # the harness must not be touched at all on the Seedance path
        mock.patch(
            'apps.ai_agents.skills.cell_skills.HarnessCore.call',
            side_effect=AssertionError('harness called on seedance path')).start()
        self._store_models({'video_backend': 'doubao_seedance'})
        from apps.ai_agents.skills import VideoSkill
        result = VideoSkill().run('梯度下降')
        self.assertEqual(result['backend'], 'doubao_seedance')
        self.assertEqual(result['url'], '/media/videos/ai/x.mp4')
        self.assertEqual(result['topic'], '梯度下降')
        mock.patch.stopall()

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedance_video')
    def test_seedance_is_the_default_backend(self, generator):
        """Pins the requirement: 视频的 AI 采用豆包 doubao-seedance-2-5-260628."""
        generator.return_value = {'success': True, 'path': 'videos/ai/x.mp4',
                                  'url': '/media/videos/ai/x.mp4',
                                  'duration_ms': 42000, 'task_id': 'cgt-1'}
        self._patch(None)
        from django.core.cache import cache
        from apps.accounts.models import PlatformSetting
        PlatformSetting.objects.all().delete()  # drop the setUp manim row
        cache.clear()  # ...and the settings cache that still holds it
        from apps.ai_agents.skills import VideoSkill
        result = VideoSkill().run('梯度下降')
        self.assertEqual(result['backend'], 'doubao_seedance')
        generator.assert_called_once()
        self.assertEqual(generator.call_args.kwargs['model'],
                         'doubao-seedance-2-5-260628')

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedance_video')
    def test_seedance_failure_falls_back_to_manim(self, generator):
        generator.return_value = {'success': False, 'error': '网络失败'}
        self._patch_validator()
        self._patch('class S(Scene):\n    def construct(self):\n        pass')
        self._store_models({'video_backend': 'doubao_seedance'})
        from apps.ai_agents.skills import VideoSkill
        result = VideoSkill().run('梯度下降')
        self.assertEqual(result['backend'], 'manim')
        self.assertTrue(result['validated'], result.get('error'))

    @mock.patch('apps.ai_agents.skills.cell_skills.generate_seedance_video')
    def test_db_video_model_passed_through(self, generator):
        generator.return_value = {'success': True, 'path': 'videos/ai/x.mp4',
                                  'url': '/media/videos/ai/x.mp4',
                                  'duration_ms': 42000, 'task_id': 'cgt-1'}
        self._store_models({'video_backend': 'doubao_seedance',
                            'video': 'custom-vid'})
        from apps.ai_agents.skills import VideoSkill
        VideoSkill().run('梯度下降')
        self.assertEqual(generator.call_args.kwargs['model'], 'custom-vid')
        self.assertEqual(generator.call_args.kwargs['resolution'], '720p')
        self.assertEqual(generator.call_args.kwargs['duration'], 5)


class CellAIEndpointTests(CellAISetup):
    def test_student_forbidden_on_all(self):
        self.client.force_login(self.student)
        for name, cell, payload in (
                ('learning:cell-ai-text', self.text_cell, {'topic': 'x'}),
                ('learning:cell-ai-code', self.code_cell, {'topic': 'x'}),
                ('learning:cell-ai-image', self.image_cell, {'description': 'x'}),
                ('learning:cell-ai-video', self.video_cell, {'topic': 'x'})):
            response = self._post(name, cell, payload)
            self.assertEqual(response.status_code, 403, name)
        response = self.client.get(reverse(
            'learning:cell-video-status', args=[self.video_cell.id]))
        self.assertEqual(response.status_code, 403)

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=False)
    def test_unconfigured_ai_rejected(self, _cfg):
        response = self._post('learning:cell-ai-text', self.text_cell,
                              {'topic': 'x'})
        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertIn('AI 服务未配置', body['error'])
        # 评审 P2-11：统一提示告诉用户去哪填 + action 供前端跳转
        self.assertIn('参数设置', body['error'])
        self.assertIn('平台不代付', body['error'])
        self.assertEqual(body['action']['url'], '/accounts/settings/')

    def test_empty_topic_rejected(self):
        response = self._post('learning:cell-ai-text', self.text_cell,
                              {'topic': '  '})
        self.assertEqual(response.status_code, 400)

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    @mock.patch('apps.ai_agents.skills.TextSkill')
    def test_text_endpoint_returns_content(self, skill_cls, _cfg):
        skill_cls.return_value.run.return_value = {'content': '# 内容'}
        response = self._post('learning:cell-ai-text', self.text_cell,
                              {'topic': '列表'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['content'], '# 内容')

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    @mock.patch('apps.ai_agents.skills.CodeSkill')
    def test_code_endpoint_returns_content(self, skill_cls, _cfg):
        skill_cls.return_value.run.return_value = {'content': 'print(1)'}
        response = self._post('learning:cell-ai-code', self.code_cell,
                              {'topic': '打印'})
        self.assertEqual(response.json()['content'], 'print(1)')

    # -- 指令式处理（2026-12-03）：结合小节上下文与当前内容执行指令 --------

    @staticmethod
    def _silence_grounding():
        return mock.patch('apps.chat.notebook_tools.find_related_sections',
                          return_value='')

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    @mock.patch('apps.ai_agents.skills.TextSkill')
    def test_text_revise_passes_instruction_existing_and_context(
            self, skill_cls, _cfg):
        """有内容 + 指令 → revise：指令/当前内容/小节上下文全部传给模型。"""
        skill_cls.return_value.revise.return_value = {'content': '新内容'}
        self.text_cell.data = {'markdown': '原内容', 'rendered_html': ''}
        self.text_cell.save()
        # a previous cell with content (order below the target cell)
        Cell.objects.create(
            lesson=self.lesson, cell_type='text', order=4,
            data={'markdown': '前面单元格的讲解', 'rendered_html': ''})
        self.text_cell.order = 5
        self.text_cell.save()
        with self._silence_grounding():
            response = self._post('learning:cell-ai-text', self.text_cell,
                                  {'instruction': '补充示例'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['content'], '新内容')
        revise_mock = skill_cls.return_value.revise
        revise_mock.assert_called_once()
        self.assertEqual(revise_mock.call_args.args[0], '补充示例')
        kwargs = revise_mock.call_args.kwargs
        self.assertEqual(kwargs['existing'], '原内容')
        context = kwargs['context']
        self.assertIn('小节「单元1」', context)
        self.assertIn('前面单元格的讲解', context)
        skill_cls.return_value.run.assert_not_called()

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    @mock.patch('apps.ai_agents.skills.TextSkill')
    def test_text_empty_cell_generates_with_section_context(
            self, skill_cls, _cfg):
        """空单元格 + 指令 → run：指令作为主题，上下文含小节标题。"""
        skill_cls.return_value.run.return_value = {'content': '# 新'}
        with self._silence_grounding():
            response = self._post('learning:cell-ai-text', self.text_cell,
                                  {'instruction': '讲解列表'})
        self.assertEqual(response.status_code, 200)
        run_mock = skill_cls.return_value.run
        run_mock.assert_called_once()
        self.assertEqual(run_mock.call_args.args[0], '讲解列表')
        self.assertIn('小节「单元1」', run_mock.call_args.kwargs['context'])
        skill_cls.return_value.revise.assert_not_called()

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    @mock.patch('apps.ai_agents.skills.CodeSkill')
    def test_code_revise_prefers_unsaved_current(self, skill_cls, _cfg):
        """编辑器里未保存的修改优先于数据库内容。"""
        skill_cls.return_value.revise.return_value = {'content': 'def f(): pass'}
        self.code_cell.data = {'source': '旧代码', 'output': '',
                               'execution_count': 0}
        self.code_cell.save()
        with self._silence_grounding():
            response = self._post('learning:cell-ai-code', self.code_cell,
                                  {'instruction': '改成函数形式',
                                   'current': '新编辑的代码'})
        self.assertEqual(response.status_code, 200)
        kwargs = skill_cls.return_value.revise.call_args.kwargs
        self.assertEqual(kwargs['existing'], '新编辑的代码')
        self.assertEqual(skill_cls.return_value.revise.call_args.args[0],
                         '改成函数形式')
        self.assertIn('小节「单元1」', kwargs['context'])

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    def test_empty_instruction_with_existing_content_rejected(self, _cfg):
        self.text_cell.data = {'markdown': '已有内容', 'rendered_html': ''}
        self.text_cell.save()
        response = self._post('learning:cell-ai-text', self.text_cell,
                              {'instruction': '  '})
        self.assertEqual(response.status_code, 400)
        self.assertIn('请输入处理指令', response.json()['error'])

    def test_text_skill_revise_prompt_contains_all_parts(self):
        from apps.ai_agents.skills import TextSkill
        harness_mock = mock.patch(
            'apps.ai_agents.skills.cell_skills.HarnessCore.call',
            return_value='## 更新后的内容').start()
        self.addCleanup(mock.patch.stopall)
        result = TextSkill().revise(
            '补充示例', existing='原内容',
            context='[课程/章节/小节] 课程《X》 / 章节「Y」 / 小节「Z」')
        self.assertIn('更新后的内容', result['content'])
        prompt = harness_mock.call_args[0][0]
        self.assertIn('教师指令:\n补充示例', prompt)
        self.assertIn('原内容', prompt)
        self.assertIn('小节「Z」', prompt)
        self.assertIn('COMPLETE updated cell content', prompt)

    def test_code_skill_revise_prompt_contains_all_parts(self):
        from apps.ai_agents.skills import CodeSkill
        harness_mock = mock.patch(
            'apps.ai_agents.skills.cell_skills.HarnessCore.call',
            return_value='print(2)').start()
        self.addCleanup(mock.patch.stopall)
        result = CodeSkill().revise('加打印', existing='print(1)',
                                    context='[课程/章节/小节] 小节「Z」')
        self.assertEqual(result['content'], 'print(2)')
        prompt = harness_mock.call_args[0][0]
        self.assertIn('教师指令:\n加打印', prompt)
        self.assertIn('print(1)', prompt)
        self.assertIn('COMPLETE updated code', prompt)

    @mock.patch('apps.ai_agents.skills.ImageSkill')
    @mock.patch('apps.video_generator.manim_engine.render_script')
    def test_image_endpoint_returns_url(self, render_mock, skill_cls):
        skill_cls.return_value.run.return_value = {'script': 'from manim import *'}
        render_mock.return_value = {
            'success': True,
            'image_path': 'media/images/ai/diagram_1.png',
            'duration_ms': 1000}
        with self.settings(MEDIA_ROOT='media', MEDIA_URL='/media/'):
            response = self._post('learning:cell-ai-image', self.image_cell,
                                  {'description': '螺旋'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['url'], '/media/images/ai/diagram_1.png')
        self.assertEqual(body['caption'], '螺旋')
        self.assertTrue(render_mock.call_args.kwargs['still'])

    @mock.patch('apps.ai_agents.skills.ImageSkill')
    @mock.patch('apps.video_generator.manim_engine.render_script')
    def test_image_render_failure_500(self, render_mock, skill_cls):
        skill_cls.return_value.run.return_value = {'script': 'x'}
        render_mock.return_value = {'success': False, 'error': '渲染失败'}
        response = self._post('learning:cell-ai-image', self.image_cell,
                              {'description': '螺旋'})
        self.assertEqual(response.status_code, 500)

    @mock.patch('apps.ai_agents.skills.ImageSkill')
    @mock.patch('apps.video_generator.manim_engine.render_script')
    def test_image_endpoint_seedream_branch_skips_render(self, render_mock,
                                                         skill_cls):
        skill_cls.return_value.run.return_value = {
            'backend': 'doubao_seedream', 'success': True,
            'url': '/media/images/ai/seedream.png', 'duration_ms': 300}
        response = self._post('learning:cell-ai-image', self.image_cell,
                              {'description': '螺旋'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['url'], '/media/images/ai/seedream.png')
        self.assertEqual(body['caption'], '螺旋')
        self.assertEqual(body['backend'], 'doubao_seedream')
        render_mock.assert_not_called()

    @mock.patch('apps.ai_agents.skills.ImageSkill')
    def test_image_endpoint_seedream_failure_500(self, skill_cls):
        skill_cls.return_value.run.return_value = {
            'backend': 'doubao_seedream', 'success': False,
            'error': '豆包生图请求失败（HTTP 500）'}
        response = self._post('learning:cell-ai-image', self.image_cell,
                              {'description': '螺旋'})
        self.assertEqual(response.status_code, 500)

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=False)
    @mock.patch('apps.ai_agents.skills.ImageSkill')
    def test_image_endpoint_allows_doubao_only_deployment(self, skill_cls,
                                                          _cfg):
        skill_cls.return_value.run.return_value = {
            'backend': 'doubao_seedream', 'success': True,
            'url': '/media/images/ai/seedream.png', 'duration_ms': 300}
        with self.settings(DOUBAO_IMAGE_API_KEY='sk-x'):
            response = self._post('learning:cell-ai-image', self.image_cell,
                                  {'description': '螺旋'})
        self.assertEqual(response.status_code, 200)

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=False)
    def test_image_endpoint_rejected_without_any_key(self, _cfg):
        with self.settings(DOUBAO_IMAGE_API_KEY=''):
            response = self._post('learning:cell-ai-image', self.image_cell,
                                  {'description': '螺旋'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('AI 服务未配置', response.json()['error'])

    @mock.patch('apps.learning.tasks.generate_cell_video_task')
    def test_video_endpoint_queues_task(self, task_mock):
        response = self._post('learning:cell-ai-video', self.video_cell,
                              {'topic': '梯度下降'})
        self.assertEqual(response.status_code, 200)
        task_mock.delay.assert_called_once()

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=False)
    @mock.patch('apps.learning.tasks.generate_cell_video_task')
    def test_video_endpoint_allows_doubao_only_deployment(self, task_mock,
                                                          _cfg):
        with self.settings(DOUBAO_VIDEO_API_KEY='sk-x'):
            response = self._post('learning:cell-ai-video', self.video_cell,
                                  {'topic': '梯度下降'})
        self.assertEqual(response.status_code, 200)
        task_mock.delay.assert_called_once()

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=False)
    def test_video_endpoint_rejected_without_any_key(self, _cfg):
        with self.settings(DOUBAO_VIDEO_API_KEY=''):
            response = self._post('learning:cell-ai-video', self.video_cell,
                                  {'topic': '梯度下降'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('AI 服务未配置', response.json()['error'])


class CellVideoTaskTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = _make_user('teacher')
        self.course = Course.objects.create(
            title='任务课程', slug='task-video', instructor=self.instructor,
            difficulty_level='beginner')
        chapter = Chapter.objects.create(course=self.course, title='第1章',
                                         order=1)
        self.lesson = Lesson.objects.create(chapter=chapter, title='单元1',
                                            order=1, status='published')
        self.cell = Cell.objects.create(
            lesson=self.lesson, cell_type='video', order=0,
            data={'url': '', 'source_type': 'youtube', 'caption': ''})

    @mock.patch('apps.video_generator.manim_engine.render_script')
    @mock.patch('apps.ai_agents.skills.VideoSkill')
    def test_success_fills_cell_and_creates_video_record(self, skill_cls,
                                                         render_mock):
        skill_cls.return_value.run.return_value = {'script': 'class S(Scene): pass'}
        render_mock.return_value = {
            'success': True,
            'video_path': 'media/videos/scene_1.mp4',
            'duration_ms': 5000}
        with self.settings(MEDIA_ROOT='media', MEDIA_URL='/media/'):
            from .tasks import cell_video_status, generate_cell_video_task
            generate_cell_video_task.delay(self.cell.id, '梯度下降')
            status = cell_video_status(self.cell.id)
        self.assertEqual(status['status'], 'done')
        self.cell.refresh_from_db()
        self.assertEqual(self.cell.data['url'], '/media/videos/scene_1.mp4')
        self.assertEqual(self.cell.data['source_type'], 'manim_generated')
        from .models import Video
        video = Video.objects.get(cell=self.cell)
        self.assertEqual(video.title, '梯度下降')
        self.assertEqual(video.generation_status, 'completed')

    @mock.patch('apps.ai_agents.skills.VideoSkill')
    def test_empty_script_publishes_error(self, skill_cls):
        skill_cls.return_value.run.return_value = {'script': ''}
        from .tasks import cell_video_status, generate_cell_video_task
        generate_cell_video_task.delay(self.cell.id, 'x')
        status = cell_video_status(self.cell.id)
        self.assertEqual(status['status'], 'error')
        self.cell.refresh_from_db()
        self.assertEqual(self.cell.data['url'], '')

    @mock.patch('apps.video_generator.manim_engine.render_script')
    @mock.patch('apps.ai_agents.skills.VideoSkill')
    def test_seedance_result_skips_the_render(self, skill_cls, render_mock):
        """A successful Seedance result is already a saved file — the task
        must not touch Manim at all."""
        skill_cls.return_value.run.return_value = {
            'backend': 'doubao_seedance', 'success': True,
            'path': 'videos/ai/x.mp4', 'url': '/media/videos/ai/x.mp4',
            'duration_ms': 42000, 'task_id': 'cgt-1', 'topic': '梯度下降'}
        from .tasks import cell_video_status, generate_cell_video_task
        generate_cell_video_task.delay(self.cell.id, '梯度下降')
        status = cell_video_status(self.cell.id)
        render_mock.assert_not_called()
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['source_type'], 'doubao_seedance')
        self.cell.refresh_from_db()
        self.assertEqual(self.cell.data['url'], '/media/videos/ai/x.mp4')
        self.assertEqual(self.cell.data['source_type'], 'doubao_seedance')
        from .models import Video
        video = Video.objects.get(cell=self.cell)
        self.assertEqual(video.source_type, 'doubao_seedance')
        self.assertEqual(video.video_file.name, 'videos/ai/x.mp4')

    @mock.patch('apps.ai_agents.skills.VideoSkill')
    def test_seedance_failure_marker_publishes_error(self, skill_cls):
        """Defensive: VideoSkill falls back internally, so an unsuccessful
        seedance marker means a broken contract — fail loudly."""
        skill_cls.return_value.run.return_value = {
            'backend': 'doubao_seedance', 'success': False, 'error': '网络失败'}
        from .tasks import cell_video_status, generate_cell_video_task
        generate_cell_video_task.delay(self.cell.id, 'x')
        status = cell_video_status(self.cell.id)
        self.assertEqual(status['status'], 'error')
        self.assertIn('网络失败', status['error'])

    def test_missing_cell_noop(self):
        from .tasks import generate_cell_video_task
        result = generate_cell_video_task.delay(9999, 'x')
        self.assertIsNone(result.result)


class EditorAIToolbarRenderTests(TestCase):
    """The four AI buttons render per cell type on the lesson edit page."""

    def test_all_four_toolbar_entries_render(self):
        instructor = _make_user('teacher')
        course = Course.objects.create(
            title='渲染检查', slug='render-check', instructor=instructor,
            difficulty_level='beginner')
        chapter = Chapter.objects.create(course=course, title='第1章', order=1)
        lesson = Lesson.objects.create(chapter=chapter, title='单元1', order=1)
        for order, cell_type in enumerate(('text', 'code', 'image', 'video')):
            Cell.objects.create(
                lesson=lesson, cell_type=cell_type, order=order,
                data={'markdown': '', 'source': '', 'url': '',
                      'source_type': 'youtube'})
        self.client.force_login(instructor)
        response = self.client.get(reverse(
            'learning:lesson-edit', args=[lesson.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn('AI 生成课程内容', html)
        self.assertIn('AI 处理指令：结合本小节前后内容与素材执行', html)  # text cell
        self.assertIn('AI 处理指令：结合本小节前后内容执行', html)      # code cell
        self.assertIn('AI 生成配图', html)        # image cell
        self.assertIn('AI 生成动画', html)        # video cell
        self.assertIn('AI 处理', html)
        # 视频单元格：多行描述文本框 + 编辑/视图双预览（用户反馈「无法预览」）
        self.assertIn('aiVideoTopic', html)
        self.assertIn('videoPreviewHtml', html)
        self.assertIn('ratio ratio-16x9', html)

    def test_video_cell_view_mode_renders_player(self):
        instructor = _make_user('teacher')
        course = Course.objects.create(
            title='视频预览', slug='video-preview', instructor=instructor,
            difficulty_level='beginner')
        chapter = Chapter.objects.create(course=course, title='第1章', order=1)
        lesson = Lesson.objects.create(chapter=chapter, title='单元1', order=1)
        for order, (st, url) in enumerate([
                ('youtube', 'dQw4w9WgXcQ'),
                ('vimeo', '123456'),
                ('manim_generated', '/media/videos/ai/x.mp4'),
                # 历史坏数据：本地文件被误标为 youtube（用户反馈「预览里无法播放」）
                ('youtube', '/media/videos/ai/stale.mp4'),
                ('youtube', 'media/videos/scene_1.mp4'),
        ]):
            Cell.objects.create(
                lesson=lesson, cell_type='video', order=order,
                data={'url': url, 'source_type': st, 'caption': 'c'})
        self.client.force_login(instructor)
        response = self.client.get(reverse(
            'learning:lesson-edit', args=[lesson.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn('youtube.com/embed/dQw4w9WgXcQ', html)
        self.assertIn('player.vimeo.com/video/123456', html)
        self.assertIn('<video controls class="w-100 my-2" '
                      'src="/media/videos/ai/x.mp4">', html)
        # 本地路径 + youtube 标签 → 按直链视频渲染，不生成坏嵌入地址
        self.assertIn('src="/media/videos/ai/stale.mp4">', html)
        self.assertIn('src="/media/videos/scene_1.mp4">', html)
        self.assertNotIn('youtube.com/embed//media/', html)
        self.assertNotIn('youtube.com/embed/media/', html)
