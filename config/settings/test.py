"""Django settings for the automated test suite.

评审 P1-8：测试环境必须**不依赖 .env / 本机状态**——此前 .env 里的
``CELERY_ALWAYS_EAGER=False`` 会让动画类用例在本地假失败。本文件把测试
环境钉死为：

- Celery eager（任务内联执行，无需 Redis broker）；
- LocMemCache（进程内隔离缓存，不碰本机 Redis）；
- 独立 SQLite 测试库（文件名 test.sqlite3，由 Django 自动加 test_ 前缀）；
- Media/static 落到临时目录，不污染工作树。

（.env 仍会被 python-decouple 读取——如 SECRET_KEY——但 eager/缓存/数据库
均在此显式覆盖，.env 对测试行为不再有任何影响。）

固定命令：
``DJANGO_SETTINGS_MODULE=config.settings.test python -m pytest -q -m "not slow"``
（CI 与本地同一条命令，不再靠人工 export 环境变量。）
"""

import tempfile

from .development import *  # noqa: F401,F403

# ---- test isolation ----

# Celery always eager: no broker dependency, retries never propagate
CELERY_TASK_ALWAYS_EAGER = True

# Per-process in-memory cache: no shared Redis state, tests clear it freely
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'test-suite',
    }
}

# Separate test database file (never touch dev db.sqlite3)
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'test.sqlite3',  # noqa: F405
    }
}

# Media/static under a per-run temp dir — no writes into the working tree
MEDIA_ROOT = tempfile.mkdtemp(prefix='test-media-')
STATIC_ROOT = tempfile.mkdtemp(prefix='test-static-')

# Console email stays the dev default — fine for tests.
