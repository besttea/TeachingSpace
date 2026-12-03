"""P0 三件套 tests (申报书): A1 learning suggestions, B1 student
learning report, B2 classroom mastery dashboard."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import (
    Chapter, Course, Enrollment, KnowledgePoint, Lesson,
)
from apps.training.classroom import class_mastery
from apps.training.learning_report import course_report
from apps.training.models import Exercise, Submission
from apps.training.recommender import learning_suggestions


class P0Setup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='P0课程', slug='p0-course',
            instructor=self.instructor, difficulty_level='beginner',
            is_published=True)
        self.chapter = Chapter.objects.create(
            course=self.course, title='第1章', order=1)
        self.kp_a = KnowledgePoint.objects.create(
            course=self.course, chapter=self.chapter, title='变量', order=1)
        self.kp_b = KnowledgePoint.objects.create(
            course=self.course, chapter=self.chapter, title='循环', order=2)
        self.kp_b.prerequisites.add(self.kp_a)
        Enrollment.objects.create(student=self.student, course=self.course)
        self.client.force_login(self.student)

    def _exercise(self, kp, slug):
        exercise = Exercise.objects.create(
            title=slug, slug=slug, description='x', difficulty='beginner',
            course=self.course, solution_code='pass',
            test_cases=[{'input': '1', 'expected': 1}])
        exercise.knowledge_points.add(kp)
        return exercise

    def _submission(self, exercise, status):
        return Submission.objects.create(
            exercise=exercise, student=self.student, code='x', status=status,
            tests_passed=1 if status == 'passed' else 0, tests_total=1)


class A1SuggestionTests(P0Setup):
    def test_unmastered_kp_with_action_recommended(self):
        self._exercise(self.kp_a, 'ex-a')
        rows = learning_suggestions(self.student)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['kp'].id, self.kp_a.id)
        self.assertEqual(rows[0]['action']['kind'], 'practice')
        self.assertIn('/exercises/ex-a/', rows[0]['action']['url'])

    def test_prereq_unmet_blocks_recommendation(self):
        # kp_b 的前置 kp_a 未掌握且无资源 → kp_b 不推荐
        self._exercise(self.kp_b, 'ex-b')
        rows = learning_suggestions(self.student)
        self.assertEqual(rows, [])

    def test_prereq_mastered_unlocks(self):
        exercise_a = self._exercise(self.kp_a, 'ex-a')
        self._submission(exercise_a, 'passed')
        self._exercise(self.kp_b, 'ex-b')
        rows = learning_suggestions(self.student)
        # kp_a 已掌握不再推荐；kp_b 前置满足 → 推荐
        self.assertEqual([r['kp'].id for r in rows], [self.kp_b.id])
        self.assertEqual(rows[0]['state'], '未开始')

    def test_failed_exercise_prefers_redo(self):
        exercise = self._exercise(self.kp_a, 'ex-a')
        self._submission(exercise, 'failed')
        rows = learning_suggestions(self.student)
        self.assertEqual(rows[0]['action']['kind'], 'redo')

    def test_lesson_fallback_action(self):
        Lesson.objects.create(chapter=self.chapter, title='变量单元',
                              order=1, status='published')
        rows = learning_suggestions(self.student)
        self.assertEqual(rows[0]['action']['kind'], 'learn')
        self.assertIn('/lessons/', rows[0]['action']['url'])

    def test_no_action_no_recommendation(self):
        # 无练习、无已发布单元 → 无可操作资源，不推荐（建议反馈由报告页呈现）
        rows = learning_suggestions(self.student)
        self.assertEqual(rows, [])

    def test_weakest_first_and_limit(self):
        # 两个前置均已满足的薄弱点：学习中（50%）排在未开始之前
        exercise_a = self._exercise(self.kp_a, 'ex-a')
        self._submission(exercise_a, 'passed')
        self._submission(exercise_a, 'failed')  # 50% → 学习中
        kp_c = KnowledgePoint.objects.create(
            course=self.course, chapter=self.chapter, title='函数', order=3)
        self._exercise(kp_c, 'ex-c')
        rows = learning_suggestions(self.student, limit=3)
        self.assertEqual(rows[0]['kp'].id, self.kp_a.id)  # 学习中优先
        self.assertEqual(rows[0]['state'], '学习中')

    def test_dashboard_renders_suggestions(self):
        exercise = self._exercise(self.kp_a, 'ex-a')
        self._submission(exercise, 'failed')
        response = self.client.get(reverse('accounts:dashboard'))
        self.assertContains(response, '下一步学习建议')
        self.assertContains(response, '重做错题')


class B1ReportTests(P0Setup):
    def test_report_aggregates(self):
        exercise = self._exercise(self.kp_a, 'ex-a')
        self._submission(exercise, 'passed')
        self._submission(exercise, 'failed')  # 最新一次失败 → 学习中 0%
        report = course_report(self.student, self.course)
        self.assertEqual(report['total_kps'], 2)
        self.assertEqual(report['submission_stats']['total'], 2)
        self.assertEqual(report['submission_stats']['pass_rate'], 50)
        self.assertEqual(report['wrong_stats']['active'], 1)
        self.assertEqual(report['mastered_ratio'], 0)  # 最新提交失败 → 未掌握
        self.assertEqual(len(report['weak']), 1)  # 学习中 → 诊断
        self.assertIn('错题', report['weak'][0]['suggestion'])

    def test_report_page_renders(self):
        exercise = self._exercise(self.kp_a, 'ex-a')
        self._submission(exercise, 'failed')
        response = self.client.get(reverse('training:learning-report'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '学习报告')
        self.assertContains(response, '薄弱知识点诊断')
        self.assertContains(response, '变量')

    def test_report_course_filter(self):
        other_course = Course.objects.create(
            title='别的课', slug='p0-other', instructor=self.instructor,
            difficulty_level='beginner', is_published=True)
        Enrollment.objects.create(student=self.student, course=other_course)
        response = self.client.get(reverse('training:learning-report'),
                                   {'course': other_course.id})
        self.assertEqual(response.context['selected_course'].id,
                         other_course.id)

    def test_anonymous_redirected(self):
        self.client.logout()
        response = self.client.get(reverse('training:learning-report'))
        self.assertEqual(response.status_code, 302)


class B2ClassroomTests(P0Setup):
    def test_matrix_rows_and_warning(self):
        exercise = self._exercise(self.kp_a, 'ex-a')
        self._submission(exercise, 'passed')  # 该生掌握 1/2 = 50%
        data = class_mastery(self.course)
        self.assertEqual(len(data['rows']), 1)
        row = data['rows'][0]
        self.assertEqual(row['states'][self.kp_a.id], '已掌握')
        self.assertEqual(row['states'][self.kp_b.id], '未开始')
        self.assertEqual(row['ratio'], 50)
        self.assertFalse(row['warned'])

    def test_warned_when_low(self):
        data = class_mastery(self.course)
        self.assertEqual(data['rows'][0]['ratio'], 0)
        self.assertTrue(data['rows'][0]['warned'])
        self.assertEqual(len(data['warned']), 1)

    def test_only_enrolled_students(self):
        User.objects.create_user(
            username='outsider', email='o@example.com',
            password='StrongPass123!', user_type='student')
        data = class_mastery(self.course)
        usernames = {r['student'].username for r in data['rows']}
        self.assertIn('student', usernames)
        self.assertNotIn('outsider', usernames)

    def test_course_page_shows_dashboard_for_instructor(self):
        self.client.force_login(self.instructor)
        response = self.client.get(reverse(
            'learning:instructor-course-manage', args=[self.course.slug]))
        self.assertContains(response, '班级学情')
        self.assertContains(response, '预警')

    def test_course_page_hides_dashboard_for_student(self):
        response = self.client.get(reverse(
            'learning:course-detail', args=[self.course.slug]))
        self.assertNotContains(response, '班级学情')
