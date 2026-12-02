"""Role-aware per-user AI credential tests (user request 2026-12-02,
round 3): the platform uses SEVERAL models (chat/planner/worker/grader/
image/video) with DIFFERENT tokens — every teacher configures their own
credentials PER ROLE.

Covers: user role-layer storage (keep/clear), the user → default → env →
admin role → admin default resolution, harness client isolation, and the
settings page (role-keyed cards, values never echoed)."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.core.credentials_db import (
    get_ai_credentials, get_user_credentials, set_ai_credentials,
    set_ai_user, set_user_credentials, user_credential,
)
from apps.core.settings_db import set_platform_setting


class RoleResolutionTests(TestCase):
    def setUp(self):
        # PlatformSetting reads are cached (300s) outside the DB rollback —
        # clear the cache so each test starts with a clean layer state.
        from django.core.cache import cache
        cache.clear()
        self.user = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')

    def test_user_role_key_wins(self):
        from apps.ai_agents import ai_config
        provider = ai_config.provider_name()
        set_user_credentials(self.user, {'worker_api_key': 'worker-key'})
        set_ai_user(self.user)
        try:
            # env layer emptied — the dev .env/system env must not leak
            with self.settings(AI_PROVIDERS={
                    **ai_config.providers(),
                    provider: {'api_key': '', 'base_url': '',
                               'default_model': 'x'}}):
                self.assertEqual(
                    ai_config.role_api_key('worker'), 'worker-key')
                # other roles fall back to the generic chain
                self.assertEqual(ai_config.role_api_key('planner'), '')
        finally:
            set_ai_user(None)

    def test_user_role_falls_back_to_user_default_then_env_then_admin(self):
        from apps.ai_agents import ai_config
        provider = ai_config.provider_name()
        set_ai_credentials({
            'default': {'api_key': 'admin-default'},
            'planner': {'api_key': 'admin-planner'},
        })
        set_user_credentials(self.user, {'api_key': 'user-default'})
        set_ai_user(self.user)
        try:
            # planner 无个人配置 → 个人默认
            self.assertEqual(ai_config.role_api_key('planner'), 'user-default')
        finally:
            set_ai_user(None)
        # 无用户绑定 → env
        with self.settings(AI_PROVIDERS={
                **ai_config.providers(),
                provider: {'api_key': 'env-key', 'base_url': '',
                           'default_model': 'x'}}):
            self.assertEqual(ai_config.role_api_key('planner'), 'env-key')
        # 无用户、无 env → admin 角色 → admin 默认
        with self.settings(AI_PROVIDERS={
                **ai_config.providers(),
                provider: {'api_key': '', 'base_url': '',
                           'default_model': 'x'}}):
            self.assertEqual(ai_config.role_api_key('planner'), 'admin-planner')
            self.assertEqual(ai_config.role_api_key('grader'), 'admin-default')

    def test_user_role_base_url_wins(self):
        from apps.ai_agents import ai_config
        set_user_credentials(self.user, {'planner_base_url': 'https://planner'})
        set_ai_user(self.user)
        try:
            self.assertEqual(
                ai_config.role_base_url('planner'), 'https://planner')
        finally:
            set_ai_user(None)

    def test_image_token_chain(self):
        from apps.ai_agents import ai_config
        set_ai_credentials({'image': {'token': 'admin-image'}})
        with self.settings(DOUBAO_IMAGE_API_KEY=''):
            self.assertEqual(ai_config.image_token(), 'admin-image')
        set_user_credentials(self.user, {'image_token': 'user-image'})
        set_ai_user(self.user)
        try:
            with self.settings(DOUBAO_IMAGE_API_KEY=''):
                self.assertEqual(ai_config.image_token(), 'user-image')
        finally:
            set_ai_user(None)

    def test_video_token_chain(self):
        from apps.ai_agents import ai_config
        set_user_credentials(self.user, {'video_token': 'user-video'})
        set_ai_user(self.user)
        try:
            with self.settings(DOUBAO_VIDEO_API_KEY=''):
                self.assertEqual(ai_config.video_token(), 'user-video')
        finally:
            set_ai_user(None)

    def test_user_save_keep_clear(self):
        set_user_credentials(self.user, {'worker_api_key': 'w1',
                                         'image_token': 'img1'})
        set_user_credentials(self.user, {'worker_api_key': ''})
        self.assertEqual(user_credential(self.user, 'worker_api_key'), 'w1')
        set_user_credentials(self.user, {}, clears=['worker_api_key'])
        self.assertEqual(user_credential(self.user, 'worker_api_key'), '')
        self.assertEqual(user_credential(self.user, 'image_token'), 'img1')


class HarnessClientIsolationTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_client_cache_keyed_by_resolved_key(self):
        import apps.ai_agents.harness as harness_module
        from apps.ai_agents.harness import HarnessCore
        user_a = User.objects.create_user(
            username='a', email='a@example.com',
            password='StrongPass123!', user_type='instructor')
        user_b = User.objects.create_user(
            username='b', email='b@example.com',
            password='StrongPass123!', user_type='instructor')
        set_user_credentials(user_a, {'api_key': 'key-a'})
        set_user_credentials(user_b, {'api_key': 'key-b'})
        set_ai_user(user_a)
        client_a = HarnessCore.client_for('some-model', 'worker')
        set_ai_user(user_b)
        client_b = HarnessCore.client_for('some-model', 'worker')
        self.assertIsNot(client_a, client_b)
        set_ai_user(None)
        harness_module._clients.clear()


class SettingsPageRoleCardsTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.admin = User.objects.create_user(
            username='admin', email='a@example.com',
            password='StrongPass123!', user_type='instructor', is_staff=True)
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')

    def test_instructor_saves_per_role(self):
        self.client.force_login(self.instructor)
        self.client.post(reverse('accounts:settings'), {
            'user_cred_api_key': 'chat-key',
            'user_cred_worker_api_key': 'gen-key',
            'user_cred_image_token': 'img-token',
            'user_cred_video_token': 'vid-token',
        })
        self.instructor.refresh_from_db()
        self.assertEqual(user_credential(self.instructor, 'api_key'), 'chat-key')
        self.assertEqual(user_credential(self.instructor, 'worker_api_key'),
                         'gen-key')
        self.assertEqual(user_credential(self.instructor, 'image_token'),
                         'img-token')
        self.assertEqual(user_credential(self.instructor, 'video_token'),
                         'vid-token')

    def test_card_renders_roles_and_never_echoes(self):
        set_user_credentials(self.instructor, {'worker_api_key': 'secret-x'})
        self.client.force_login(self.instructor)
        response = self.client.get(reverse('accounts:settings'))
        self.assertContains(response, '默认（聊天 / 兜底）')
        self.assertContains(response, 'user_cred_worker_api_key')
        self.assertNotContains(response, 'secret-x')

    def test_admin_global_role_save(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('accounts:settings'), {
            'cred_planner_api_key': 'p-key',
            'cred_image_token': 'img-global',
        })
        creds = get_ai_credentials()
        self.assertEqual(creds['planner']['api_key'], 'p-key')
        self.assertEqual(creds['image']['token'], 'img-global')

    def test_student_has_no_credential_inputs(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('accounts:settings'))
        self.assertNotContains(response, 'user_cred_api_key')

    def test_cleanup(self):
        set_platform_setting('ai_credentials', {}, category='ai',
                             description='cleanup')
        for user in (self.instructor, self.admin):
            set_user_credentials(user, {}, clears=list(
                get_user_credentials(user).keys()))
