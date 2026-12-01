"""Exam manage-page filter/sort/group tests (plan v3 4.4, T48)."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Course
from .models import Exam, Question


class ExamFiltersSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course_a = Course.objects.create(
            title='课程A', slug='course-a',
            instructor=self.instructor, difficulty_level='beginner')
        self.course_b = Course.objects.create(
            title='课程B', slug='course-b',
            instructor=self.instructor, difficulty_level='beginner')
        self.client.force_login(self.instructor)

    def _exam(self, title, course=None, published=False, questions=0):
        exam = Exam.objects.create(
            title=title, description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=course,
            created_by=self.instructor, is_published=published)
        for i in range(questions):
            Question.objects.create(
                exam=exam, question_type='true_false',
                question_text=f'Q{i}', points=2, order=i)
        return exam

    def _get(self, **params):
        return self.client.get(reverse('examination:exam-manage'), params)


class ExamFilterTests(ExamFiltersSetup):
    def test_course_filter(self):
        self._exam('A卷', course=self.course_a)
        self._exam('B卷', course=self.course_b)
        self._exam('无课卷', course=None)
        response = self._get(course=self.course_a.id)
        titles = [e.title for e in response.context['exams']]
        self.assertEqual(titles, ['A卷'])

    def test_status_filter(self):
        self._exam('草稿卷', published=False)
        self._exam('发布卷', published=True)
        response = self._get(status='draft')
        self.assertEqual(
            [e.title for e in response.context['exams']], ['草稿卷'])
        response = self._get(status='published')
        self.assertEqual(
            [e.title for e in response.context['exams']], ['发布卷'])

    def test_sort_by_question_count(self):
        self._exam('少题卷', questions=1)
        self._exam('多题卷', questions=5)
        response = self._get(sort='questions')
        self.assertEqual(
            [e.title for e in response.context['exams']], ['多题卷', '少题卷'])

    def test_group_by_course_orders_courses_first(self):
        self._exam('A卷', course=self.course_a)
        self._exam('B卷', course=self.course_b)
        self._exam('无课卷', course=None)
        response = self._get(group='1')
        self.assertTrue(response.context['group_by_course'])
        courses = [e.course_id for e in response.context['exams']]
        self.assertIsNone(courses[-1])  # unlinked group last
        self.assertIn(self.course_a.id, courses[:2])

    def test_other_instructors_exams_not_listed(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        self._exam('我的卷')
        Exam.objects.create(
            title='别人的卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=other)
        response = self._get()
        self.assertEqual(
            [e.title for e in response.context['exams']], ['我的卷'])

    def test_filter_courses_only_with_exams(self):
        Course.objects.create(
            title='空课程', slug='empty-course',
            instructor=self.instructor, difficulty_level='beginner')
        self._exam('A卷', course=self.course_a)
        response = self._get()
        self.assertEqual(
            [c.title for c in response.context['filter_courses']], ['课程A'])

    def test_student_forbidden(self):
        student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(student)
        response = self._get()
        self.assertEqual(response.status_code, 403)
