"""Course seed package round-trip tests (export_course_data / load_course_data).

用户需求：本地课程打包进仓库分支，别人 clone 后可一键部署。
"""

import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.accounts.models import User
from .models import Cell, Chapter, Course, KnowledgePoint, Lesson


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class CourseSeedRoundTripTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username="seed_teacher", email="st@example.com",
            password="StrongPass123!", user_type="instructor",
            is_superuser=True)
        self.out = tempfile.mkdtemp(prefix="seed-out-")
        course = Course.objects.create(
            title="共享课程", slug="shared-course", description="介绍",
            instructor=self.instructor, difficulty_level="beginner",
            is_published=True, estimated_duration_hours=6)
        ch1 = Chapter.objects.create(course=course, title="第1章", order=0)
        ch2 = Chapter.objects.create(course=course, title="第2章", order=1)
        for idx, ch in enumerate((ch1, ch2)):
            lesson = Lesson.objects.create(
                chapter=ch, title=f"{idx + 1}.1 单元", order=0,
                status="published", created_by=self.instructor)
            Cell.objects.create(lesson=lesson, cell_type="text", order=0,
                                data={"markdown": f"讲解{idx}"})
        # image cell referencing a media file that will travel with the seed
        from django.conf import settings
        img_dir = Path(settings.MEDIA_ROOT) / "images" / "ai"
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / "seed.png").write_bytes(b"\x89PNG fake")
        Cell.objects.create(
            lesson=Lesson.objects.first(), cell_type="image", order=1,
            data={"url": "/media/images/ai/seed.png", "caption": "图"})
        kp1 = KnowledgePoint.objects.create(
            course=course, chapter=ch1, title="基础", order=0)
        kp2 = KnowledgePoint.objects.create(
            course=course, chapter=ch2, title="进阶", order=1)
        kp2.prerequisites.add(kp1)
        self.course_id = course.id

    def test_export_load_round_trip(self):
        call_command("export_course_data", output=self.out,
                     courses="shared-course", verbosity=0)
        out_dir = Path(self.out)
        self.assertTrue((out_dir / "courses" / "shared-course.json").exists())
        self.assertTrue((out_dir / "media" / "images" / "ai" / "seed.png").exists())

        # wipe everything course-side, including the media file
        from django.conf import settings
        Course.objects.filter(id=self.course_id).delete()
        (Path(settings.MEDIA_ROOT) / "images" / "ai" / "seed.png").unlink()

        call_command("load_course_data", dir=str(out_dir / "courses"),
                     instructor="seed_teacher", verbosity=0)

        course = Course.objects.get(slug="shared-course")
        self.assertEqual(course.title, "共享课程")
        self.assertTrue(course.is_published)
        self.assertEqual(course.instructor, self.instructor)
        self.assertEqual(course.chapters.count(), 2)
        lessons = Lesson.objects.filter(chapter__course=course).order_by("id")
        self.assertEqual(lessons.count(), 2)
        self.assertEqual(lessons[0].status, "published")
        cells = Cell.objects.filter(lesson__chapter__course=course).order_by("id")
        self.assertEqual(cells.count(), 3)
        self.assertEqual(
            [c.cell_type for c in cells], ["text", "image", "text"])
        self.assertEqual(cells[0].data["markdown"], "讲解0")
        # media restored from the seed package
        self.assertTrue((Path(settings.MEDIA_ROOT) / "images" / "ai" / "seed.png")
                        .exists())
        # knowledge points + prerequisite restored by title
        kps = KnowledgePoint.objects.filter(course=course)
        self.assertEqual(kps.count(), 2)
        adv = kps.get(title="进阶")
        self.assertIn("基础", [p.title for p in adv.prerequisites.all()])

    def test_load_is_idempotent(self):
        call_command("export_course_data", output=self.out,
                     courses="shared-course", verbosity=0)
        Course.objects.filter(id=self.course_id).delete()
        out_dir = Path(self.out)
        for _ in range(2):
            call_command("load_course_data", dir=str(out_dir / "courses"),
                         instructor="seed_teacher", verbosity=0)
        course = Course.objects.get(slug="shared-course")
        self.assertEqual(course.chapters.count(), 2)
        self.assertEqual(
            Lesson.objects.filter(chapter__course=course).count(), 2)
        self.assertEqual(
            KnowledgePoint.objects.filter(course=course).count(), 2)

    def test_load_without_instructor_never_creates_users(self):
        call_command("export_course_data", output=self.out,
                     courses="shared-course", verbosity=0)
        Course.objects.filter(id=self.course_id).delete()
        User.objects.all().delete()  # no instructor / superuser at all
        before = User.objects.count()
        out_dir = Path(self.out)
        call_command("load_course_data", dir=str(out_dir / "courses"),
                     verbosity=0)
        self.assertEqual(User.objects.count(), before)  # 绝不创建用户
        self.assertFalse(Course.objects.filter(slug="shared-course").exists())
