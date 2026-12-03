"""Tests for the course-meta AI helpers (AI 生成简介 / AI 生成封面)."""

import base64
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from .models import Chapter, Course, Lesson

_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class CourseMetaAITests(TestCase):
    """课程简介与封面的 AI 生成（复用 harness 与 ImageSkill）。"""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username="cm_teacher", email="ct@example.com",
            password="StrongPass123!", user_type="instructor")
        self.other = User.objects.create_user(
            username="cm_other", email="co@example.com",
            password="StrongPass123!", user_type="instructor")
        self.course = Course.objects.create(
            title="结构设计软件", slug="ai-meta", description="（暂无描述）",
            instructor=self.instructor, difficulty_level="beginner")
        chapter = Chapter.objects.create(
            course=self.course, title="第1章 框架结构", order=0)
        Lesson.objects.create(
            chapter=chapter, title="1.1 PKPM 建模", order=0, status="published")
        self.client.force_login(self.instructor)

    def _post(self, name, payload=None):
        return self.client.post(
            reverse(name, args=[self.course.slug]),
            data=json.dumps(payload or {}), content_type="application/json")

    # ---- AI 生成简介 ----

    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=True)
    @mock.patch("apps.ai_agents.skills.CourseSkill")
    def test_ai_description_grounded_in_structure(self, skill_cls, _cfg):
        skill_cls.return_value.describe.return_value = {
            "content": "本课程介绍结构设计软件…"}
        with mock.patch("apps.chat.notebook_tools.find_related_sections",
                        return_value=""):
            response = self._post("learning:instructor-course-ai-description",
                                  {"instruction": "突出土木特色"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["content"], "本课程介绍结构设计软件…")
        kwargs = skill_cls.return_value.describe.call_args.kwargs
        self.assertEqual(kwargs["instruction"], "突出土木特色")
        self.assertEqual(skill_cls.return_value.describe.call_args.args[0],
                         "结构设计软件")
        self.assertIn("第1章 框架结构", kwargs["structure"])
        self.assertIn("1.1 PKPM 建模", kwargs["structure"])

    def test_ai_description_permission_denied(self):
        self.client.force_login(self.other)
        response = self._post("learning:instructor-course-ai-description")
        self.assertEqual(response.status_code, 403)

    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=False)
    def test_ai_description_unconfigured(self, _cfg):
        response = self._post("learning:instructor-course-ai-description")
        self.assertEqual(response.status_code, 400)
        self.assertIn("AI 服务未配置", response.json()["error"])

    # ---- AI 生成封面 ----

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=True)
    @mock.patch("apps.ai_agents.skills.ImageSkill")
    def test_ai_cover_seedream_sets_thumbnail(self, skill_cls, _cfg):
        from django.conf import settings
        src_dir = Path(settings.MEDIA_ROOT) / "images" / "ai"
        src_dir.mkdir(parents=True)
        (src_dir / "cover.png").write_bytes(_PNG_1PX)
        skill_cls.return_value.run.return_value = {
            "backend": "doubao_seedream", "success": True,
            "path": "images/ai/cover.png", "url": "/media/images/ai/cover.png"}
        response = self._post("learning:instructor-course-ai-cover")
        self.assertEqual(response.status_code, 200)
        self.course.refresh_from_db()
        self.assertTrue(
            self.course.thumbnail.name.startswith("course_thumbnails/ai-meta_"))
        self.assertTrue(Path(self.course.thumbnail.path).exists())
        self.assertIn("/media/course_thumbnails/", response.json()["url"])

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=True)
    @mock.patch("apps.ai_agents.skills.ImageSkill")
    @mock.patch("apps.video_generator.manim_engine.render_script")
    def test_ai_cover_manim_fallback_sets_thumbnail(self, render_mock,
                                                   skill_cls, _cfg):
        from django.conf import settings
        skill_cls.return_value.run.return_value = {
            "backend": "manim", "script": "class S(Scene): pass",
            "validated": True}
        abs_img = str(Path(settings.MEDIA_ROOT) / "images" / "ai" / "m.png")
        Path(abs_img).parent.mkdir(parents=True)
        Path(abs_img).write_bytes(_PNG_1PX)
        render_mock.return_value = {"success": True, "image_path": abs_img}
        response = self._post("learning:instructor-course-ai-cover")
        self.assertEqual(response.status_code, 200)
        self.course.refresh_from_db()
        self.assertTrue(self.course.thumbnail.name.startswith(
            "course_thumbnails/ai-meta_"))
        self.assertTrue(render_mock.call_args.kwargs["still"])

    def test_ai_cover_permission_denied(self):
        self.client.force_login(self.other)
        response = self._post("learning:instructor-course-ai-cover")
        self.assertEqual(response.status_code, 403)

    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=False)
    @mock.patch("apps.ai_agents.ai_config.image_token", return_value="")
    def test_ai_cover_unconfigured(self, _token, _cfg):
        response = self._post("learning:instructor-course-ai-cover")
        self.assertEqual(response.status_code, 400)
        self.assertIn("AI 服务未配置", response.json()["error"])

    def test_rate_registry_includes_course_meta_endpoints(self):
        from apps.core.rate_limit import ENDPOINT_DEFAULTS
        self.assertEqual(ENDPOINT_DEFAULTS["course_ai_description"],
                         (200, 3600))
        self.assertEqual(ENDPOINT_DEFAULTS["course_ai_cover"], (200, 3600))
