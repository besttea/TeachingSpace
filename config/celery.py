"""Celery application for teaching_space.

Usage:
    celery -A config worker -l info --pool=solo      (Windows dev)
    celery -A config worker -l info                  (Linux/prod)

Development: CELERY_TASK_ALWAYS_EAGER defaults to DEBUG, so tasks run
inline in the web process and no Redis broker is required. Set
CELERY_ALWAYS_EAGER=False (with a running Redis) to use the real queue.

Import-safety: ``config/__init__.py`` imports this module very early during
Django settings loading, so nothing here may touch Django models at import
time. Task discovery therefore runs in the worker's MAIN process
(``worker_init``) — the main process holds the task registry that routes
incoming task messages, so registering tasks only in child processes made
production workers drop every task as unregistered (review P1-6). The
child-process hook keeps ``django.setup()`` idempotent per process.
"""

import logging
import os

from celery import Celery
from celery.signals import task_failure, worker_init, worker_process_init

logger = logging.getLogger('celery.tasks')

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.development')

app = Celery('teaching_space')
app.config_from_object('django.conf:settings', namespace='CELERY')


def _autodiscover(**kwargs):
    """django.setup() + task discovery — idempotent, safe in every process.

    Discovery is EXPLICIT (review P1-6): Celery's built-in lazy fixup-based
    discovery fires on the ``import_modules`` signal, which runs before
    ``worker_init`` — connecting it there never fires and the main-process
    task registry stays empty (production workers drop every task as
    unregistered). We compute the package list from INSTALLED_APPS and
    force-import ``<app>/tasks.py`` in the worker's MAIN process instead.
    """
    import django

    try:
        django.setup()
    except RuntimeError:
        pass  # already configured (web process / eager)
    from django.conf import settings
    packages = [
        app_name for app_name in settings.INSTALLED_APPS
        if app_name.startswith('apps.')
    ]
    app.autodiscover_tasks(packages, force=True)


# worker_init fires in the MAIN worker process: discovery here registers
# tasks in the routing registry before the worker accepts any task.
# worker_process_init covers child processes (Windows solo pool: the same
# process, so the second call is a harmless no-op).
worker_init.connect(_autodiscover, weak=False)
worker_process_init.connect(_autodiscover, weak=False)


def _on_task_failure(sender=None, task_id=None, exception=None, args=None,
                     kwargs=None, **kw):
    """Log every failed task at CRITICAL (OPTIMIZATION_PLAN 6.4: task
    failure alerting). The production file handler and — when SENTRY_DSN is
    configured — the Sentry logging integration both capture this level."""
    logger.critical(
        'Celery task FAILED: id=%s name=%s exc=%r args=%r kwargs=%r',
        task_id, getattr(sender, 'name', sender), exception, args, kwargs)


task_failure.connect(_on_task_failure, weak=False)
