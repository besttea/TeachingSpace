"""DB-backed AI credential tests (user request 2026-12-02): the settings
page can configure API tokens — env priority, DB fallback, masked
display, admin-only writes."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.core.credentials_db import (
    credential, get_ai_credentials, set_ai_credentials, doubao_token,
)
from apps.core.settings_db import set_platform_setting


class CredentialLayerTests(TestCase):
    def test_env_wins_over_db(self):
        set_ai_credentials({'deepseek': {'api_key': 'db-secret'}})
        self.assertEqual(credential('deepseek', 'api_key'), 'db-secret')
        self.assertEqual(
            credential('deepseek', 'api_key', 'env-secret'), 'env-secret')

    def test_empty_fields_keep_existing_on_save(self):
        set_ai_credentials({'anthropic': {'api_key': 'old-key',
                                          'base_url': 'https://old'}})
        set_ai_credentials({'anthropic': {'api_key': '', 'base_url': 'https://new'}})
        creds = get_ai_credentials()['anthropic']
        self.assertEqual(creds['api_key'], 'old-key')  # 留空保持
        self.assertEqual(creds['base_url'], 'https://new')

    def test_doubao_token_env_fallback(self):
        set_ai_credentials({'doubao': {'token': 'db-token'}})
        with self.settings(DOUBAO_IMAGE_API_KEY=''):
            self.assertEqual(doubao_token(), 'db-token')
        with self.settings(DOUBAO_IMAGE_API_KEY='env-token'):
            self.assertEqual(doubao_token(), 'env-token')

    def test_ai_config_api_key_uses_db_when_env_empty(self):
        from apps.ai_agents import ai_config
        set_ai_credentials({ai_config.provider_name(): {'api_key': 'db-key'}})
        with self.settings(AI_PROVIDERS={
                **ai_config.providers(),
                ai_config.provider_name(): {
                    'api_key': '', 'base_url': '',
                    'default_model': 'x'}}):
            # env key empty → DB value takes effect
            self.assertEqual(ai_config.api_key(), 'db-key')


class SettingsPageCredentialTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin', email='a@example.com',
            password='StrongPass123!', user_type='instructor', is_staff=True)
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')

    def test_admin_sees_card_with_status_not_values(self):
        set_ai_credentials({'doubao': {'token': 'super-secret'}})
        self.client.force_login(self.admin)
        response = self.client.get(reverse('accounts:settings'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'API 密钥')
        self.assertContains(response, '已配置')
        self.assertNotContains(response, 'super-secret')  # 永不明文回显

    def test_instructor_does_not_see_card(self):
        self.client.force_login(self.instructor)
        response = self.client.get(reverse('accounts:settings'))
        self.assertNotContains(response, 'cred_anthropic_key')

    def test_instructor_cannot_save_credentials(self):
        self.client.force_login(self.instructor)
        response = self.client.post(reverse('accounts:settings'),
                                    {'cred_doubao_token': 'hacked'})
        self.assertRedirects(response, reverse('accounts:settings'))
        self.assertEqual(get_ai_credentials(), {})

    def test_admin_save_persists_and_keeps_empty(self):
        set_ai_credentials({'anthropic': {'api_key': 'original'}})
        self.client.force_login(self.admin)
        response = self.client.post(reverse('accounts:settings'), {
            'cred_anthropic_key': '',               # 留空 → 保持
            'cred_deepseek_key': 'ds-key',
            'cred_doubao_token': 'doubao-key',
        })
        self.assertRedirects(response, reverse('accounts:settings'))
        creds = get_ai_credentials()
        self.assertEqual(creds['anthropic']['api_key'], 'original')
        self.assertEqual(creds['deepseek']['api_key'], 'ds-key')
        self.assertEqual(creds['doubao']['token'], 'doubao-key')

    def test_cleanup_between_tests(self):
        # stored credentials are DB rows — clear for other suites
        set_platform_setting('ai_credentials', {}, category='ai',
                             description='cleanup')
