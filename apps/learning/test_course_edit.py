"""Tests for the in-platform course editor (简介与封面)."""

import base64
import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from .models import Course

_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class CourseEditTests(TestCase):
    """课程设置编辑：标题/简介/难度/学时/封面。"""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # 课程列表页有内容版本缓存，测试间必须隔离
        self.instructor = User.objects.create_user(
            username="ce_teacher", email="ct@example.com",
            password="StrongPass123!", user_type="instructor")
        self.other = User.objects.create_user(
            username="ce_other", email="co@example.com",
            password="StrongPass123!", user_type="instructor")
        self.student = User.objects.create_user(
            username="ce_student", email="cs@example.com",
            password="StrongPass123!", user_type="student")
        self.course = Course.objects.create(
            title="旧标题", slug="edit-course", description="旧简介",
            instructor=self.instructor, difficulty_level="beginner",
            estimated_duration_hours=10, is_published=False)
        self.client.force_login(self.instructor)

    def _png(self, name="cover.png"):
        return SimpleUploadedFile(name, _PNG_1PX, content_type="image/png")

    def test_instructor_saves_metadata_and_thumbnail(self):
        response = self.client.post(
            reverse("learning:instructor-course-edit",
                    args=[self.course.slug]),
            {"title": "新标题", "description": "这是新的课程简介",
             "difficulty": "intermediate", "estimated_duration_hours": "24",
             "thumbnail": self._png()})
        self.assertEqual(response.status_code, 302)
        self.course.refresh_from_db()
        self.assertEqual(self.course.title, "新标题")
        self.assertEqual(self.course.description, "这是新的课程简介")
        self.assertEqual(self.course.difficulty_level, "intermediate")
        self.assertEqual(self.course.estimated_duration_hours, 24)
        self.assertTrue(self.course.thumbnail.name.endswith(".png"))
        # the file actually landed on disk
        self.assertTrue(self.course.thumbnail.path and
                        Path(self.course.thumbnail.path).exists())

    def test_other_instructor_forbidden(self):
        self.client.force_login(self.other)
        response = self.client.post(
            reverse("learning:instructor-course-edit",
                    args=[self.course.slug]),
            {"title": "x", "description": "y"})
        self.assertEqual(response.status_code, 403)

    def test_student_forbidden(self):
        self.client.force_login(self.student)
        response = self.client.post(
            reverse("learning:instructor-course-edit",
                    args=[self.course.slug]),
            {"title": "x", "description": "y"})
        self.assertEqual(response.status_code, 403)

    def test_remove_thumbnail_clears_cover(self):
        self.course.thumbnail = self._png("old.png")
        self.course.save()
        self.assertTrue(self.course.thumbnail)
        response = self.client.post(
            reverse("learning:instructor-course-edit",
                    args=[self.course.slug]),
            {"title": "新标题", "description": "d", "remove_thumbnail": "on"})
        self.assertEqual(response.status_code, 302)
        self.course.refresh_from_db()
        self.assertFalse(self.course.thumbnail)

    def test_empty_title_rejected(self):
        response = self.client.post(
            reverse("learning:instructor-course-edit",
                    args=[self.course.slug]),
            {"title": "  ", "description": "y"})
        self.assertEqual(response.status_code, 302)
        self.course.refresh_from_db()
        self.assertEqual(self.course.title, "旧标题")

    def test_oversized_thumbnail_rejected(self):
        big = SimpleUploadedFile(
            "big.png", b"x" * (5 * 1024 * 1024 + 1), content_type="image/png")
        response = self.client.post(
            reverse("learning:instructor-course-edit",
                    args=[self.course.slug]),
            {"title": "新标题", "description": "d", "thumbnail": big})
        self.assertEqual(response.status_code, 302)
        self.course.refresh_from_db()
        self.assertFalse(self.course.thumbnail)
        self.assertEqual(self.course.title, "旧标题")  # 未保存任何修改

    def test_manage_page_renders_settings_form(self):
        response = self.client.get(
            reverse("learning:instructor-course-manage",
                    args=[self.course.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "课程设置（简介与封面）")
        self.assertContains(response, 'name="thumbnail"')
        self.assertContains(response, 'name="description"')
        self.assertContains(response, "保存课程设置")

    def test_get_edit_url_redirects_to_manage(self):
        """评审 P2-12：手敲/收藏的编辑 URL 不再返回裸 405。"""
        response = self.client.get(
            reverse("learning:instructor-course-edit",
                    args=[self.course.slug]))
        self.assertEqual(response.status_code, 302)
        self.assertIn("instructor/course/edit-course/",
                      response["Location"])

    def test_course_list_shows_description_and_thumbnail(self):
        self.course.is_published = True
        self.course.description = "面向土木工程学生的结构设计软件课程"
        self.course.thumbnail = self._png("cover.png")
        self.course.save()
        response = self.client.get(reverse("learning:course-list"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("面向土木工程学生的结构设计软件课程", html)
        self.assertIn("course_thumbnails/cover", html)

    def test_course_list_hides_placeholder_description(self):
        self.course.is_published = True
        self.course.description = "（暂无描述）"
        self.course.save()
        response = self.client.get(reverse("learning:course-list"))
        html = response.content.decode("utf-8")
        self.assertNotIn("（暂无描述）", html)
