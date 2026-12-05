"""LAN（校园网）部署设置 —— 与 production.py 的差异点全部在此。

评审 P1-5：本文件此前只存在于服务器工作目录（untracked），重装即丢——
现已入库；服务器上的旧副本应删除，一律以仓库为准。
评审 P1-9：早期头注释「缓存用本地内存（未部署 Redis）」已过时——Redis
现已部署，缓存与 Celery broker 均走 REDIS_URL，勿再改回内存缓存。

与 production 的差异：
- ALLOWED_HOSTS 加入局域网地址；
- 过渡期 http（前置 nginx 前）：关闭 SECURE_SSL_REDIRECT / Secure Cookie
  ——评审 P0-2：前置 nginx + 内部 CA 后应删掉这些行，切回 production 的
  HTTPS 全家桶；过渡期至少把防火墙从 10.0.0.0/8 收窄到实际办公网段；
- media 静态提供见 config/urls_lan.py（无鉴权——过渡方案，评审 P0-3：
  计划 nginx X-Accel-Redirect + Django 登录校验）。
"""

from .production import *  # noqa: F401,F403

# ---- LAN hosts ----
ALLOWED_HOSTS = ['10.180.230.252', 'localhost', '127.0.0.1']

# ---- 过渡期 http（评审 P0-2；前置 nginx 后删除本段） ----
SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False

# ---- Redis 已部署（评审 P1-9：注释与实现同步） ----
from decouple import config as _config

CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': _config('REDIS_URL', default='redis://localhost:6379/0'),
    }
}

# ROOT_URLCONF 指向 LAN 版（含 /media/ 静态挂载）
ROOT_URLCONF = 'config.urls_lan'
