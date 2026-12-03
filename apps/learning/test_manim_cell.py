"""Tests for the Manim animation cell (自写/粘贴程序 + AI 生成 + 本地渲染)."""

import json
import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from .models import Cell, Chapter, Course, Lesson

_VALID_SCRIPT = (
    "from manim import *\n\n\n"
    "class S(Scene):\n"
    "    def construct(self):\n"
    "        self.add(Circle())\n"
)


class ManimCellSetup(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username="m_teacher", email="mt@example.com",
            password="StrongPass123!", user_type="instructor")
        self.student = User.objects.create_user(
            username="m_student", email="ms@example.com",
            password="StrongPass123!", user_type="student")
        course = Course.objects.create(
            title="Manim 课", slug="manim-course", instructor=self.instructor,
            difficulty_level="beginner")
        chapter = Chapter.objects.create(course=course, title="第1章", order=0)
        self.lesson = Lesson.objects.create(
            chapter=chapter, title="动画单元", order=0, status="draft")
        self.manim_cell = Cell.objects.create(
            lesson=self.lesson, cell_type="manim", order=0,
            data={"script": _VALID_SCRIPT, "url": "", "caption": ""})
        self.client.force_login(self.instructor)

    def _post(self, name, pk=None, payload=None):
        args = [pk] if pk else []
        return self.client.post(
            reverse(name, args=args),
            data=json.dumps(payload or {}), content_type="application/json")


class ManimCellModelTests(ManimCellSetup):
    def test_create_manim_cell_defaults(self):
        response = self._post("learning:cell-create", payload={
            "lesson_id": self.lesson.id, "cell_type": "manim", "order": 5})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertIn("from manim import *", body["cell"]["data"]["script"])

    def test_type_conversion_to_manim_resets_data(self):
        text = Cell.objects.create(
            lesson=self.lesson, cell_type="text", order=1,
            data={"markdown": "旧内容", "rendered_html": ""})
        response = self._post("learning:cell-update", pk=text.pk, payload={
            "data": {"markdown": "旧内容"}, "cell_type": "manim"})
        self.assertEqual(response.status_code, 200)
        text.refresh_from_db()
        self.assertEqual(text.cell_type, "manim")
        self.assertEqual(text.data, {"script": "", "prompt": "",
                                     "url": "", "caption": ""})


class ManimCellAIEndpointTests(ManimCellSetup):
    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=True)
    @mock.patch("apps.ai_agents.skills.VideoSkill")
    def test_ai_manim_generates_and_passes_existing_script(self, skill_cls, _cfg):
        skill_cls.return_value.generate_script.return_value = {
            "script": "class S(Scene): pass", "validated": True}
        response = self._post("learning:cell-ai-manim", pk=self.manim_cell.pk,
                              payload={"instruction": "把场景改成 3D 视角",
                                       "current": "class S(Scene):\n    pass"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["script"], "class S(Scene): pass")
        kwargs = skill_cls.return_value.generate_script.call_args.kwargs
        self.assertEqual(kwargs["existing"], "class S(Scene):\n    pass")
        self.assertEqual(
            skill_cls.return_value.generate_script.call_args.args[0],
            "把场景改成 3D 视角")

    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=True)
    def test_ai_manim_empty_instruction_rejected(self, _cfg):
        response = self._post("learning:cell-ai-manim", pk=self.manim_cell.pk,
                              payload={"instruction": "  "})
        self.assertEqual(response.status_code, 400)

    @mock.patch("apps.ai_agents.ai_config.is_configured", return_value=False)
    def test_ai_manim_unconfigured(self, _cfg):
        response = self._post("learning:cell-ai-manim", pk=self.manim_cell.pk,
                              payload={"instruction": "切线"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("AI 服务未配置", response.json()["error"])

    def test_ai_manim_student_403(self):
        self.client.force_login(self.student)
        response = self._post("learning:cell-ai-manim", pk=self.manim_cell.pk,
                              payload={"instruction": "切线"})
        self.assertEqual(response.status_code, 403)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ManimCellRenderTests(ManimCellSetup):
    def _patch_render(self):
        from django.conf import settings
        patcher = mock.patch(
            "apps.video_generator.manim_engine.render_script")
        render_mock = patcher.start()
        self.addCleanup(patcher.stop)

        def fake_render(script, **kwargs):
            out = Path(settings.MEDIA_ROOT) / "videos" / "cell_manim.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"fake mp4")
            return {"success": True, "video_path": str(out),
                    "duration_ms": 4000}
        render_mock.side_effect = fake_render
        return render_mock

    def test_render_fills_url_and_creates_video_record(self):
        render_mock = self._patch_render()
        response = self._post("learning:cell-manim-render",
                              pk=self.manim_cell.pk,
                              payload={"script": _VALID_SCRIPT})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["status"]["status"], "done")
        self.manim_cell.refresh_from_db()
        self.assertTrue(self.manim_cell.data["url"].startswith("/media/videos/"))
        from .models import Video
        video = Video.objects.get(cell=self.manim_cell)
        self.assertEqual(video.source_type, "manim_generated")
        self.assertEqual(video.manim_script, _VALID_SCRIPT.strip())
        self.assertEqual(video.generation_status, "completed")
        self.assertTrue(render_mock.call_args.kwargs["quality"])

    def test_render_invalid_script_rejected_before_queue(self):
        response = self._post("learning:cell-manim-render",
                              pk=self.manim_cell.pk,
                              payload={"script": "def broken("})
        self.assertEqual(response.status_code, 400)
        self.assertIn("校验失败", response.json()["error"])

    def test_render_empty_script_rejected(self):
        response = self._post("learning:cell-manim-render",
                              pk=self.manim_cell.pk,
                              payload={"script": "  "})
        self.assertEqual(response.status_code, 400)

    def test_render_student_403(self):
        self.client.force_login(self.student)
        response = self._post("learning:cell-manim-render",
                              pk=self.manim_cell.pk,
                              payload={"script": _VALID_SCRIPT})
        self.assertEqual(response.status_code, 403)

    def test_status_endpoint(self):
        from .tasks import cell_manim_status
        cell_manim_status(self.manim_cell.id)  # key untouched → 'none'
        response = self.client.get(reverse(
            "learning:cell-manim-status", args=[self.manim_cell.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"]["status"], "none")


class ManimCellRenderTemplateTests(TestCase):
    def test_editor_renders_manim_controls(self):
        instructor = User.objects.create_user(
            username="m_t2", email="mt2@example.com",
            password="StrongPass123!", user_type="instructor")
        course = Course.objects.create(
            title="渲染", slug="manim-render-tpl", instructor=instructor,
            difficulty_level="beginner")
        chapter = Chapter.objects.create(course=course, title="第1章", order=0)
        lesson = Lesson.objects.create(chapter=chapter, title="单元", order=0)
        Cell.objects.create(
            lesson=lesson, cell_type="manim", order=0,
            data={"script": "", "url": "", "caption": ""})
        self.client.force_login(instructor)
        response = self.client.get(reverse(
            "learning:lesson-edit", args=[lesson.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("Add Manim Cell", html)
        self.assertIn("AI 生成程序", html)
        self.assertIn("渲染动画", html)
        self.assertIn('x-codemirror="cellData.script"', html)
        self.assertIn("manim-render", html)
        # 指令文本绑定 cellData.prompt（随单元格保存，用户反馈「生成完
        # 原来的文本被清了」）
        self.assertIn('x-model="cellData.prompt"', html)

    def test_lesson_detail_renders_manim_player(self):
        instructor = User.objects.create_user(
            username="m_t3", email="mt3@example.com",
            password="StrongPass123!", user_type="instructor")
        course = Course.objects.create(
            title="详情", slug="manim-detail-tpl", instructor=instructor,
            difficulty_level="beginner", is_published=True)
        chapter = Chapter.objects.create(course=course, title="第1章", order=0)
        lesson = Lesson.objects.create(
            chapter=chapter, title="单元", order=0, status="published")
        Cell.objects.create(
            lesson=lesson, cell_type="manim", order=0,
            data={"script": "", "url": "/media/videos/ai/x.mp4", "caption": "动画"})
        self.client.force_login(instructor)
        response = self.client.get(reverse(
            "learning:lesson-detail", args=[lesson.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("<video controls>", html)
        self.assertIn('src="/media/videos/ai/x.mp4"', html)
        self.assertIn("动画", html)


class ManimScriptSkillTests(TestCase):
    """VideoSkill.generate_script：新生成 + 指令式修改。"""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def _patch(self, script="class S(Scene):\n    def construct(self):\n        pass"):
        from django.core.cache import cache
        cache.clear()
        harness = mock.patch(
            "apps.ai_agents.skills.cell_skills.HarnessCore.call",
            return_value=script).start()
        mock.patch(
            "apps.video_generator.script_validator.validate_script",
            return_value=[]).start()
        self.addCleanup(mock.patch.stopall)
        return harness

    def test_generate_script_fresh(self):
        harness = self._patch()
        from apps.ai_agents.skills import VideoSkill
        result = VideoSkill().generate_script("函数切线动画")
        self.assertTrue(result["validated"])
        self.assertEqual(result["topic"], "函数切线动画")
        prompt = harness.call_args[0][0]
        self.assertIn("函数切线动画", prompt)
        self.assertNotIn("当前脚本", prompt)

    def test_generate_script_revises_existing(self):
        harness = self._patch()
        from apps.ai_agents.skills import VideoSkill
        result = VideoSkill().generate_script(
            "改成 3D 视角", existing="class S(Scene):\n    pass")
        self.assertTrue(result["validated"])
        prompt = harness.call_args[0][0]
        self.assertIn("当前脚本", prompt)
        self.assertIn("class S(Scene):", prompt)
        self.assertIn("改成 3D 视角", prompt)
        self.assertIn("COMPLETE updated script", prompt)

    def test_rate_registry_includes_manim_cell(self):
        from apps.core.rate_limit import ENDPOINT_DEFAULTS
        self.assertEqual(ENDPOINT_DEFAULTS["cell_ai_manim"], (200, 3600))
        self.assertEqual(ENDPOINT_DEFAULTS["cell_manim_render"], (20, 3600))
