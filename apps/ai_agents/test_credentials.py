"""Per-user AI credential tests (user request 2026-12-02, corrected):
EVERY teacher configures their OWN token — user → env → admin global.

Covers: user-layer storage (keep/clear), the user → env → admin
resolution order in ai_config, the request-middleware binding, and the
settings page (instructors can save their own, values never echoed)."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.core.credentials_db import (
    credential, get_ai_credentials, get_user_credentials, set_ai_credentials,
    set_ai_user, set_user_credentials, user_credential, doubao_token,
)
from apps.core.settings_db import set_platform_setting


class UserCredentialLayerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')

    def test_save_keep_and_clear(self):
        set_user_credentials(self.user, {'api_key': 'own-key',
                                         'base_url': 'https://own'})
        self.assertEqual(user_credential(self.user, 'api_key'), 'own-key')
        # 留空保持
        set_user_credentials(self.user, {'api_key': ''})
        self.assertEqual(user_credential(self.user, 'api_key'), 'own-key')
        # 显式清除
        set_user_credentials(self.user, {}, clears=['api_key'])
        self.assertEqual(user_credential(self.user, 'api_key'), '')
        self.assertEqual(user_credential(self.user, 'base_url'), 'https://own')

    def test_user_key_wins_over_env_and_admin(self):
        from apps.ai_agents import ai_config
        provider = ai_config.provider_name()
        set_ai_credentials({provider: {'api_key': 'admin-key'}})
        set_user_credentials(self.user, {'api_key': 'user-key'})
        set_ai_user(self.user)
        try:
            # 用户绑定 → 自己的 key 优先于 env 与管理员全局
            self.assertEqual(ai_config.api_key(), 'user-key')
        finally:
            set_ai_user(None)

    def test_unconfigured_user_falls_back_to_env_then_admin(self):
        from apps.ai_agents import ai_config
        provider = ai_config.provider_name()
        set_ai_credentials({provider: {'api_key': 'admin-key'}})
        set_ai_user(self.user)
        try:
            with self.settings(AI_PROVIDERS={
                    **ai_config.providers(),
                    provider: {'api_key': 'env-key', 'base_url': '',
                               'default_model': 'x'}}):
                self.assertEqual(ai_config.api_key(), 'env-key')
            with self.settings(AI_PROVIDERS={
                    **ai_config.providers(),
                    provider: {'api_key': '', 'base_url': '',
                               'default_model': 'x'}}):
                self.assertEqual(ai_config.api_key(), 'admin-key')
        finally:
            set_ai_user(None)

    def test_base_url_user_layer(self):
        from apps.ai_agents import ai_config
        set_user_credentials(self.user, {'base_url': 'https://my-proxy'})
        set_ai_user(self.user)
        try:
            self.assertEqual(ai_config.base_url(), 'https://my-proxy')
        finally:
            set_ai_user(None)

    def test_doubao_user_token_wins(self):
        set_ai_credentials({'doubao': {'token': 'admin-token'}})
        set_user_credentials(self.user, {'doubao_token': 'own-doubao'})
        set_ai_user(self.user)
        try:
            with self.settings(DOUBAO_IMAGE_API_KEY=''):
                self.assertEqual(doubao_token(), 'own-doubao')
        finally:
            set_ai_user(None)

    def test_platform_layer_env_wins_over_db(self):
        set_ai_credentials({'deepseek': {'api_key': 'db-secret'}})
        self.assertEqual(credential('deepseek', 'api_key'), 'db-secret')
        self.assertEqual(
            credential('deepseek', 'api_key', 'env-secret'), 'env-secret')


class SettingsPageUserCredentialTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin', email='a@example.com',
            password='StrongPass123!', user_type='instructor', is_staff=True)
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')

    def test_instructor_sees_own_card_and_saves(self):
        self.client.force_login(self.instructor)
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, '我的 API 密钥')
        response = self.client.post(reverse('accounts:settings'), {
            'user_cred_api_key': 'teacher-own-key',
            'user_cred_doubao_token': 'teacher-doubao',
        })
        self.assertRedirects(response, reverse('accounts:settings'))
        self.instructor.refresh_from_db()
        self.assertEqual(user_credential(self.instructor, 'api_key'),
                         'teacher-own-key')
        self.assertEqual(user_credential(self.instructor, 'doubao_token'),
                         'teacher-doubao')

    def test_values_never_echoed(self):
        set_user_credentials(self.instructor, {'api_key': 'super-secret'})
        self.client.force_login(self.instructor)
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, '已配置')
        self.assertNotContains(response, 'super-secret')

    def test_student_does_not_see_own_card(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('accounts:settings'))
        # 学生看不到个人密钥输入框（HTML 注释不含表单控件）
        self.assertNotContains(response, 'user_cred_api_key')

    def test_clear_checkbox_wipes_value(self):
        set_user_credentials(self.instructor, {'api_key': 'old-key'})
        self.client.force_login(self.instructor)
        self.client.post(reverse('accounts:settings'), {
            'user_cred_clear_api_key': 'on',
        })
        self.instructor.refresh_from_db()
        self.assertEqual(user_credential(self.instructor, 'api_key'), '')

    def test_instructor_cannot_write_global(self):
        self.client.force_login(self.instructor)
        self.client.post(reverse('accounts:settings'),
                         {'cred_doubao_token': 'hacked'})
        self.assertEqual(get_ai_credentials(), {})

    def test_admin_global_still_works(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('accounts:settings'),
                         {'cred_deepseek_key': 'global-key'})
        creds = get_ai_credentials()
        self.assertEqual(creds['deepseek']['api_key'], 'global-key')

    def test_cleanup_between_tests(self):
        set_platform_setting('ai_credentials', {}, category='ai',
                             description='cleanup')
        set_user_credentials(self.instructor, {}, clears=list(
            get_user_credentials(self.instructor).keys()))
