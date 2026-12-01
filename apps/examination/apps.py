from django.apps import AppConfig


class ExaminationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.examination"

    def ready(self):
        # QKV index synchronization (plan v4 Phase 1) — signal registration
        from . import signals  # noqa: F401
