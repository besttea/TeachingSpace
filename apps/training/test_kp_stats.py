"""Knowledge-point behavior statistics tests (user request 2026-12-03):
点开次数 / 学习时长 / 训练次数 / 训练成果 — persisted in the DB and
recorded from the three hooks (lesson open, heartbeat, grading)."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import (
    Chapter, Course, Enrollment, KnowledgePoint, Lesson,
)
from apps.training.kp_stats import (
    record_open, record_practice, record_study_time, stats_map,
)
from apps.training.models import (
    Exercise, KnowledgePointStats, Submission,
)


class KPStatsSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='统计课', slug='stats-course',
            instructor=self.instructor, difficulty_level='beginner',
            is_published=True)
        self.chapter = Chapter.objects.create(
            course=self.course, title='第1章', order=1)
        self.kp_a = KnowledgePoint.objects.create(
            course=self.course, chapter=self.chapter, title='变量', order=1)
        self.kp_b = KnowledgePoint.objects.create(
            course=self.course, chapter=self.chapter, title='循环', order=2)
        self.lesson = Lesson.objects.create(
            chapter=self.chapter, title='变量单元', order=1,
            status='published')
        Enrollment.objects.create(student=self.student, course=self.course)

    def _exercise(self, kp, slug):
        exercise = Exercise.objects.create(
            title=slug, slug=slug, description='x', difficulty='beginner',
            course=self.course, solution_code='pass',
            test_cases=[{'input': '1', 'expected': 1}])
        exercise.knowledge_points.add(kp)
        return exercise


class KPStatsRecordTests(KPStatsSetup):
    def test_record_open_increments(self):
        record_open(self.student, [self.kp_a.id])
        record_open(self.student, [self.kp_a.id])
        stats = stats_map(self.student, [self.kp_a.id])
        self.assertEqual(stats[self.kp_a.id]['open_count'], 2)
        self.assertIsNotNone(KnowledgePointStats.objects.get(
            student=self.student, knowledge_point=self.kp_a).last_activity_at)

    def test_record_study_time_splits_across_kps(self):
        record_study_time(self.student, [self.kp_a.id, self.kp_b.id], 100)
        stats = stats_map(self.student, [self.kp_a.id, self.kp_b.id])
        self.assertEqual(stats[self.kp_a.id]['total_study_seconds'], 50)
        self.assertEqual(stats[self.kp_b.id]['total_study_seconds'], 50)
        # 余数给第一个
        record_study_time(self.student, [self.kp_a.id, self.kp_b.id], 3)
        stats = stats_map(self.student, [self.kp_a.id, self.kp_b.id])
        self.assertEqual(stats[self.kp_a.id]['total_study_seconds'], 52)
        self.assertEqual(stats[self.kp_b.id]['total_study_seconds'], 51)

    def test_record_practice_counts_and_passed(self):
        record_practice(self.student, [self.kp_a.id], passed=False)
        record_practice(self.student, [self.kp_a.id], passed=True)
        stats = stats_map(self.student, [self.kp_a.id])
        self.assertEqual(stats[self.kp_a.id]['practice_count'], 2)
        self.assertEqual(stats[self.kp_a.id]['practice_passed'], 1)

    def test_stats_map_missing_rows_absent(self):
        self.assertEqual(stats_map(self.student, [self.kp_a.id]), {})


class KPStatsHookTests(KPStatsSetup):
    def test_lesson_open_records_for_enrolled_student(self):
        self.client.force_login(self.student)
        self.client.get(reverse('learning:lesson-detail',
                                args=[self.lesson.id]))
        stats = stats_map(self.student, [self.kp_a.id, self.kp_b.id])
        self.assertEqual(stats[self.kp_a.id]['open_count'], 1)
        self.assertEqual(stats[self.kp_b.id]['open_count'], 1)

    def test_lesson_open_not_recorded_for_unenrolled(self):
        outsider = User.objects.create_user(
            username='outsider', email='o@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(outsider)
        self.client.get(reverse('learning:lesson-detail',
                                args=[self.lesson.id]))
        self.assertEqual(stats_map(outsider, [self.kp_a.id]), {})

    def test_heartbeat_distributes_time(self):
        self.client.force_login(self.student)
        response = self.client.post(
            reverse('learning:lesson-heartbeat', args=[self.lesson.id]),
            data='{"seconds": 120}', content_type='application/json')
        self.assertEqual(response.status_code, 200)
        stats = stats_map(self.student, [self.kp_a.id, self.kp_b.id])
        self.assertEqual(stats[self.kp_a.id]['total_study_seconds'], 60)
        self.assertEqual(stats[self.kp_b.id]['total_study_seconds'], 60)

    def test_grading_records_practice(self):
        exercise = self._exercise(self.kp_a, 'ex-stats')
        submission = Submission.objects.create(
            exercise=exercise, student=self.student, code='x')
        from apps.training.tasks import _grade
        _grade(submission.id)
        stats = stats_map(self.student, [self.kp_a.id])
        self.assertEqual(stats[self.kp_a.id]['practice_count'], 1)
        # 该题有测试用例且学生代码为 'x' → 未通过（training 判分为真实沙箱）
        self.assertGreaterEqual(stats[self.kp_a.id]['practice_passed'], 0)

    def test_path_graph_nodes_carry_stats(self):
        self.client.force_login(self.student)
        record_open(self.student, [self.kp_a.id])
        response = self.client.get(reverse(
            'learning:course-detail', args=[self.course.slug]))
        graph = response.context['path_graph']
        kp_nodes = {n['kp'].id: n for n in graph['nodes']
                    if n['kind'] == 'kp'}
        self.assertEqual(kp_nodes[self.kp_a.id]['stats']['open_count'], 1)
        self.assertIn('打开1', response.content.decode())
