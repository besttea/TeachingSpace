"""Web settings page tests: role-gated sections, persistence, and the
DB > env > defaults layering for rate limits / skill params / cost limit."""

import json

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import PlatformSetting, User
from apps.ai_agents.skill_config import DEFAULTS
from apps.core.settings_db import (
    delete_platform_setting, get_platform_setting, set_platform_setting,
)


def _make_user(username, user_type='student', **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com',
        password='StrongPass123!', user_type=user_type, **extra)


class SettingsModelCardTests(TestCase):
    """模型选择卡：存储语义（只收非空字段、整存整替、留空复位）与渲染."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        PlatformSetting.objects.all().delete()
        self.instructor = _make_user('teacher', 'instructor')
        self.client.force_login(self.instructor)

    def test_instructor_sees_model_card_student_does_not(self):
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, '模型选择')
        self.assertContains(response, 'name="model_default"')
        self.assertContains(response, 'name="model_image_backend"')
        self.assertContains(response, 'name="model_video"')
        self.assertContains(response, 'name="model_video_backend"')
        student = _make_user('student')
        self.client.force_login(student)
        response = self.client.get(reverse('accounts:settings'))
        self.assertNotContains(response, 'name="model_default"')
        self.assertNotContains(response, 'name="model_image_backend"')
        self.assertNotContains(response, 'name="model_video_backend"')

    def test_post_stores_only_non_blank_fields(self):
        self.client.post(reverse('accounts:settings'), {
            'model_default': 'deepseek-chat',
            'model_worker': '  ',          # whitespace = blank = not stored
            'model_image': 'custom-img',
            'model_image_backend': 'manim',
            'model_video': 'custom-vid',
            'model_video_backend': 'doubao_seedance',
        })
        self.assertEqual(get_platform_setting('ai_models'),
                         {'default': 'deepseek-chat',
                          'image': 'custom-img',
                          'image_backend': 'manim',
                          'video': 'custom-vid',
                          'video_backend': 'doubao_seedance'})

    def test_post_blank_everything_resets(self):
        set_platform_setting('ai_models', {'worker': 'w-x'}, category='ai')
        self.client.post(reverse('accounts:settings'), {'heartbeat_enabled': ''})
        self.assertEqual(get_platform_setting('ai_models'), {})

    def test_post_unknown_backend_not_stored(self):
        self.client.post(reverse('accounts:settings'), {
            'model_default': 'x',
            'model_image_backend': 'hacker',
            'model_video_backend': 'hacker',
        })
        stored = get_platform_setting('ai_models')
        self.assertNotIn('image_backend', stored)
        self.assertNotIn('video_backend', stored)

    def test_get_shows_stored_value_and_effective_placeholder(self):
        set_platform_setting('ai_models', {'worker': 'w-x'}, category='ai')
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, 'value="w-x"')
        self.assertContains(response, 'placeholder="w-x"')

    def test_get_shows_video_backend_options_and_effective(self):
        """The video select offers both backends and its "自动" label
        follows the effective backend (default: Doubao Seedance)."""
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, 'value="doubao_seedance"')
        self.assertContains(response, '跟随默认：豆包 Seedance')
        set_platform_setting('ai_models', {'video_backend': 'manim'},
                             category='ai')
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, '跟随默认：Manim 动画')


class SettingsPageRoleTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        PlatformSetting.objects.all().delete()

    def test_student_sees_personal_only(self):
        student = _make_user('student')
        self.client.force_login(student)
        response = self.client.get(reverse('accounts:settings'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '个人偏好')
        self.assertContains(response, '学习时长心跳')
        # section content (form fields), not labels — HTML comments carry
        # the section titles even when the section is not rendered
        self.assertNotContains(response, 'skill_exam_generation')
        self.assertNotContains(response, 'rate_limit_exercise_submit')

    def test_instructor_sees_ai_params_not_global(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, 'skill_exam_generation')
        self.assertContains(response, '默认章节数')
        self.assertNotContains(response, 'rate_limit_exercise_submit')
        self.assertNotContains(response, 'ai_cost_limit_daily')

    def test_admin_sees_everything(self):
        admin = _make_user('admin', 'admin', is_staff=True)
        self.client.force_login(admin)
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, 'skill_exam_generation')
        self.assertContains(response, 'rate_limit_exercise_submit')
        self.assertContains(response, 'ai_cost_limit_daily')

    def test_admin_sees_all_rate_endpoints(self):
        """限流卡覆盖全部端点（含单元格 AI 与批量修改——旧版只列 9 个）。"""
        admin = _make_user('admin', 'admin', is_staff=True)
        self.client.force_login(admin)
        response = self.client.get(reverse('accounts:settings'))
        for key in ('rate_limit_cell_ai_text', 'rate_limit_cell_ai_video',
                    'rate_limit_exam_describe', 'rate_limit_question_ai_grade',
                    'rate_limit_exam_questions_bulk_ai_modify',
                    'rate_limit_exam_ai_grade_all'):
            self.assertContains(response, key)

    def test_instructor_saves_skill_params(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        response = self.client.post(reverse('accounts:settings'), {
            'default_difficulty': 'advanced',
            'default_chapter_count': '7',
            'default_lessons_per_chapter': '3',
            'default_exam_question_count': '15',
            'skill_exam_generation': '{"temperature": 0.6}',
            'skill_course_design': '',  # 留空 → 恢复默认
        })
        self.assertRedirects(response, reverse('accounts:settings'))
        instructor.refresh_from_db()
        self.assertEqual(instructor.preferences['default_difficulty'],
                         'advanced')
        self.assertEqual(instructor.preferences['default_chapter_count'], 7)
        self.assertEqual(instructor.preferences['default_lessons_per_chapter'], 3)
        stored = get_platform_setting('ai_skill_params:exam_generation')
        self.assertEqual(stored, {'temperature': 0.6})
        self.assertEqual(
            get_platform_setting('ai_skill_params:course_design', 'x'), {})

    def test_lessons_per_chapter_preference_defaults_and_clamps(self):
        """0 = auto (the default); the form's fixed values are capped at 6."""
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        for posted, expected in (({}, 0), ({'default_lessons_per_chapter': ''}, 0),
                                 ({'default_lessons_per_chapter': 'abc'}, 0),
                                 ({'default_lessons_per_chapter': '5'}, 5),
                                 ({'default_lessons_per_chapter': '99'}, 6),
                                 ({'default_lessons_per_chapter': '-1'}, 0)):
            with self.subTest(posted=posted):
                self.client.post(reverse('accounts:settings'), posted)
                instructor.refresh_from_db()
                self.assertEqual(
                    instructor.preferences['default_lessons_per_chapter'], expected)

    def test_course_design_structured_fields_saved(self):
        """The structured course_design form replaces the raw-JSON-only card,
        layering over the effective values so knobs the form omits survive."""
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        self.client.post(reverse('accounts:settings'), {
            'cd_outline_temperature': '0.4',
            'cd_max_lessons_per_chapter': '5',
            'cd_max_cells_per_lesson': '12',
        })
        stored = get_platform_setting('ai_skill_params:course_design')
        self.assertEqual(stored['outline_temperature'], 0.4)
        self.assertEqual(stored['max_lessons_per_chapter'], 5)
        self.assertEqual(stored['max_cells_per_lesson'], 12)
        # untouched knobs keep their effective (default) values
        self.assertEqual(stored['min_lessons_per_chapter'], 2)
        self.assertEqual(stored['outline_batch_max_tokens'], 3000)
        self.assertEqual(stored['deep_content_temperature'], 0.5)

    def test_course_design_structured_values_clamped(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        self.client.post(reverse('accounts:settings'), {
            'cd_max_lessons': '999',
            'cd_min_lessons_per_chapter': '0',
            'cd_outline_repair_attempts': '-4',
        })
        stored = get_platform_setting('ai_skill_params:course_design')
        self.assertEqual(stored['max_lessons'], 50)
        self.assertEqual(stored['min_lessons_per_chapter'], 1)
        self.assertEqual(stored['outline_repair_attempts'], 0)

    def test_course_design_malformed_field_keeps_effective_value(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        self.client.post(reverse('accounts:settings'), {
            'cd_outline_batch_size': 'abc',
            'cd_max_cells_per_lesson': '7',
        })
        stored = get_platform_setting('ai_skill_params:course_design')
        # a field the page could not parse keeps the DEFAULT, not a blank
        self.assertEqual(stored['outline_batch_size'],
                         DEFAULTS['course_design']['outline_batch_size'])
        self.assertEqual(stored['max_cells_per_lesson'], 7)

    def test_course_design_advanced_json_overrides_structured(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        self.client.post(reverse('accounts:settings'), {
            'cd_outline_temperature': '0.2',
            'skill_course_design': '{"outline_temperature": 0.9,'
                                   ' "outline_max_tokens": 1500}',
        })
        stored = get_platform_setting('ai_skill_params:course_design')
        self.assertEqual(stored['outline_temperature'], 0.9)
        self.assertEqual(stored['outline_max_tokens'], 1500)

    def test_course_design_invalid_advanced_json_rejected(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        set_platform_setting('ai_skill_params:course_design',
                             {'outline_temperature': 0.7})
        response = self.client.post(reverse('accounts:settings'), {
            'cd_outline_temperature': '0.2',
            'skill_course_design': 'not json{',
        })
        self.assertRedirects(response, reverse('accounts:settings'))
        # the stored value is untouched — the malformed post wrote nothing
        self.assertEqual(
            get_platform_setting('ai_skill_params:course_design'),
            {'outline_temperature': 0.7})

    def test_course_design_card_shows_structured_fields(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, 'name="cd_min_lessons_per_chapter"')
        self.assertContains(response, 'name="cd_outline_batch_size"')
        self.assertContains(response, '高级 JSON')
        # course_design renders exactly one textarea (the advanced JSON
        # overlay) — the generic per-skill textarea loop skips it
        self.assertContains(response, 'name="skill_course_design"', count=1)
        self.assertContains(response, 'name="skill_exam_generation"')

    def test_invalid_skill_json_rejected(self):
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        response = self.client.post(reverse('accounts:settings'), {
            'skill_exam_generation': 'not json{'})
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(
            get_platform_setting('ai_skill_params:exam_generation'))

    def test_admin_saves_rate_limits(self):
        admin = _make_user('admin', 'admin', is_staff=True)
        self.client.force_login(admin)
        self.client.post(reverse('accounts:settings'), {
            'rate_limit_exercise_submit': '100',
            'rate_window_exercise_submit': '600',
            'ai_cost_limit_daily': '12.5',
        })
        self.assertEqual(get_platform_setting('rate:exercise_submit'),
                         {'limit': 100, 'window_seconds': 600})
        self.assertEqual(get_platform_setting('ai_cost_limit_daily'), 12.5)

    def test_admin_clears_rate_override_restores_default(self):
        """双空输入 = 清除覆盖（旧版会把空输入存成 limit=1）。"""
        set_platform_setting('rate:cell_ai_text',
                             {'limit': 5, 'window_seconds': 60})
        admin = _make_user('admin', 'admin', is_staff=True)
        self.client.force_login(admin)
        self.client.post(reverse('accounts:settings'), {
            'rate_limit_cell_ai_text': '',
            'rate_window_cell_ai_text': '',
        })
        self.assertIsNone(get_platform_setting('rate:cell_ai_text'))

    def test_admin_partial_rate_input_keeps_default_for_blank_field(self):
        admin = _make_user('admin', 'admin', is_staff=True)
        self.client.force_login(admin)
        self.client.post(reverse('accounts:settings'), {
            'rate_limit_kp_extract': '50',
            'rate_window_kp_extract': '',
        })
        self.assertEqual(get_platform_setting('rate:kp_extract'),
                         {'limit': 50, 'window_seconds': 3600})

    def test_student_saves_heartbeat_preference(self):
        student = _make_user('student')
        self.client.force_login(student)
        self.client.post(reverse('accounts:settings'), {})
        student.refresh_from_db()
        self.assertFalse(student.preferences['heartbeat_enabled'])
        self.client.post(reverse('accounts:settings'),
                         {'heartbeat_enabled': 'on'})
        student.refresh_from_db()
        self.assertTrue(student.preferences['heartbeat_enabled'])


class RateRegistryDefaultsTests(TestCase):
    """ENDPOINT_DEFAULTS 是装饰器与设置页共用的单一来源（AI 生成类放宽）。"""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        PlatformSetting.objects.all().delete()

    def test_registry_defaults(self):
        from apps.core.rate_limit import ENDPOINT_DEFAULTS
        # AI generation endpoints: generous, own-token usage
        for key in ('lesson_ai_generate', 'cell_ai_text', 'kp_extract',
                    'exam_ai_generate', 'exercise_ai_draft'):
            self.assertEqual(ENDPOINT_DEFAULTS[key], (200, 3600), key)
        # resource endpoints stay tight
        self.assertEqual(ENDPOINT_DEFAULTS['exercise_submit'], (10, 60))
        self.assertEqual(ENDPOINT_DEFAULTS['kernel_execute'], (60, 300))

    def test_decorator_uses_registry_default(self):
        """不带显式参数的装饰器取注册表默认值（200/小时）。"""
        from django.core.cache import cache
        from django.http import JsonResponse
        from apps.core.rate_limit import rate_limit

        @rate_limit('cell_ai_text')
        def fake_view(request):
            return JsonResponse({'ok': True})

        request = type('Req', (), {'user': type('U', (), {
            'is_authenticated': True, 'id': 4242})()})()
        cache.set('rate:cell_ai_text:4242', 200, 3600)
        blocked = fake_view(request)
        self.assertEqual(blocked.status_code, 429)
        body = json.loads(blocked.content)
        self.assertIn('每 60 分钟最多 200 次', body['error'])


class SettingsLayeringTests(TestCase):
    """DB settings layer over code defaults / env / .env."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        PlatformSetting.objects.all().delete()

    def test_skill_params_db_layer_wins(self):
        from apps.ai_agents.skill_config import skill_params
        base = skill_params('exam_generation')
        self.assertNotEqual(base['temperature'], 0.9)
        set_platform_setting('ai_skill_params:exam_generation',
                             {'temperature': 0.9, 'max_questions': 5})
        overridden = skill_params('exam_generation')
        self.assertEqual(overridden['temperature'], 0.9)
        self.assertEqual(overridden['max_questions'], 5)
        # untouched knobs keep defaults
        self.assertEqual(overridden['dedup_threshold'],
                         base['dedup_threshold'])
        # cleanup returns to defaults (cache invalidation on delete)
        delete_platform_setting('ai_skill_params:exam_generation')
        restored = skill_params('exam_generation')
        self.assertEqual(restored['temperature'], base['temperature'])

    def test_rate_limit_db_override(self):
        from apps.core.rate_limit import rate_limit
        from django.http import JsonResponse

        captured = {}

        @rate_limit('test_setting_limit', limit=2, window_seconds=60)
        def fake_view(request):
            captured['called'] = captured.get('called', 0) + 1
            return JsonResponse({'ok': True})

        request = type('Req', (), {'user': type('U', (), {
            'is_authenticated': True, 'id': 777})()})()
        set_platform_setting('rate:test_setting_limit',
                             {'limit': 1, 'window_seconds': 60})
        first = fake_view(request)
        second = fake_view(request)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        body = json.loads(second.content)
        self.assertIn('最多 1 次', body['error'])

    def test_platform_setting_crud_and_cache(self):
        set_platform_setting('k', {'a': 1}, category='t', description='d')
        self.assertEqual(get_platform_setting('k'), {'a': 1})
        self.assertEqual(get_platform_setting('missing', 'fallback'),
                         'fallback')
        delete_platform_setting('k')
        self.assertIsNone(get_platform_setting('k'))

    def test_cost_limit_db_layer(self):
        from apps.ai_agents.models import AIGenerationHistory
        instructor = _make_user('teacher', 'instructor')
        self.client.force_login(instructor)
        AIGenerationHistory.objects.create(
            agent='x', model='m', success=True, input_tokens=1,
            output_tokens=1, estimated_cost_usd=5.0)
        set_platform_setting('ai_cost_limit_daily', 4.0)
        from apps.ai_agents.models import daily_cost_exceeded
        self.assertTrue(daily_cost_exceeded())
        set_platform_setting('ai_cost_limit_daily', 100.0)
        self.assertFalse(daily_cost_exceeded())
