"""LAN root URL conf（config/settings/lan.py 使用）。

在标准 urls 之上，用 django.views.static.serve 挂载 /media/ 与 /static/。

安全提示（评审 P0-3）：media 由此**无鉴权**静态提供——课件、AI 渲染的
mp4 只要知道路径即可下载。过渡缓解：
- 上传/生成文件名已带随机分量（`secrets.token_hex`），路径不可猜；
- 长期方案：nginx `internal` + X-Accel-Redirect，Django 侧做登录校验，
  届时删除本文件中的 static() 挂载。
"""

from django.conf import settings
from django.conf.urls.static import static

from config.urls import urlpatterns  # noqa: F401 — 标准路由全部继承

urlpatterns = urlpatterns + static(
    settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
urlpatterns = urlpatterns + static(
    settings.STATIC_URL, document_root=settings.STATIC_ROOT)
