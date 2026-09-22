"""Model-routing DB override tests: the settings page's ``ai_models``
PlatformSetting layer sits above env/settings (user request 2026-09-22:
所有模型都可以在设置里设置大模型的选择)."""

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from apps.accounts.models import PlatformSetting
from apps.core.settings_db import set_platform_setting

from . import ai_config
from .ai_config import ai_models_override
from .harness import HarnessCore


class AiModelsDBOverrideTests(TestCase):
    """DB layer wins over env; blank values fall through (needs DB)."""

    def setUp(self):
        cache.clear()
        PlatformSetting.objects.all().delete()
        self.baseline = ai_config.model_name()

    def _store(self, value):
        set_platform_setting('ai_models', value, category='ai')

    def test_model_name_honors_db_default(self):
        self._store({'default': 'db-model'})
        self.assertEqual(ai_config.model_name(), 'db-model')

    def test_role_model_db_beats_env(self):
        self._store({'planner': 'db-planner'})
        self.assertEqual(HarnessCore.role_model('planner'), 'db-planner')

    def test_role_falls_back_to_db_default(self):
        self._store({'default': 'db-model'})
        # env AI_WORKER_MODEL (deepseek-flash in .env) must not mask the
        # DB default — unset it so the chain reaches model_name()
        with override_settings(AI_WORKER_MODEL=''):
            self.assertEqual(HarnessCore.role_model('worker'), 'db-model')

    def test_blank_and_whitespace_values_fall_through(self):
        self._store({'default': '', 'worker': '   '})
        self.assertEqual(ai_config.model_name(), self.baseline)
        self.assertEqual(ai_models_override(), {})

    def test_reset_empty_dict_restores_env_defaults(self):
        self._store({'default': 'db-model'})
        self.assertEqual(ai_config.model_name(), 'db-model')
        self._store({})
        self.assertEqual(ai_config.model_name(), self.baseline)

    def test_malformed_db_value_ignored(self):
        PlatformSetting.objects.create(key='ai_models', value='not-a-dict')
        self.assertEqual(ai_models_override(), {})
        self.assertEqual(ai_config.model_name(), self.baseline)


class AiModelsPrecedenceTests(SimpleTestCase):
    """Pure env precedence (no DB) — the chain below the DB layer."""

    def setUp(self):
        # The whole-table settings cache is process-global: drop anything a
        # previous TestCase stored so these DB-less reads stay clean.
        cache.clear()

    def _provider_default(self):
        return ai_config.active_provider().get('default_model', '')

    def test_active_model_beats_ai_model(self):
        with override_settings(AI_ACTIVE_MODEL='app-x', AI_MODEL='os-y'):
            self.assertEqual(ai_config.model_name(), 'app-x')

    def test_ai_model_beats_provider_default(self):
        with override_settings(AI_ACTIVE_MODEL='', AI_MODEL='os-y'):
            self.assertEqual(ai_config.model_name(), 'os-y')

    def test_provider_default_last(self):
        with override_settings(AI_ACTIVE_MODEL='', AI_MODEL=''):
            self.assertEqual(ai_config.model_name(), self._provider_default())

    def test_role_models_chain_to_env_then_default(self):
        with override_settings(AI_ACTIVE_MODEL='', AI_MODEL='',
                               AI_PLANNER_MODEL='planner-env',
                               AI_WORKER_MODEL='', AI_GRADER_MODEL=''):
            self.assertEqual(HarnessCore.role_model('planner'), 'planner-env')
            self.assertEqual(HarnessCore.role_model('worker'),
                             self._provider_default())
            self.assertEqual(HarnessCore.role_model('grader'),
                             self._provider_default())
