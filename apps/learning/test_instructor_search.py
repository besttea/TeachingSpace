"""Workspace aggregated search tests (plan v3 3.2): instructor-only,
grouped results across all six content kinds, cross-instructor isolation."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Chapter, Course, KnowledgePoint, Lesson
from apps.training.models import Exercise
from apps.examination.models import Exam


class InstructorSearchSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='Python 程序设计', slug='py-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.chapter = Chapter.objects.create(
            course=self.course, title='Python 基础章', order=1)
        Lesson.objects.create(chapter=self.chapter, title='Python 变量', order=1)
        KnowledgePoint.objects.create(course=self.course, title='Python 列表')
        Exercise.objects.create(
            title='Python 反转练习', slug='py-ex', description='x',
            difficulty='beginner', created_by=self.instructor,
            solution_code='pass', test_cases=[{'input': '1', 'expected': 1}])
        Exam.objects.create(
            title='Python 期中卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor)
        self.client.force_login(self.instructor)


class InstructorSearchTests(InstructorSearchSetup):
    URL = 'learning:instructor-search'

    def test_student_forbidden(self):
        student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(student)
        response = self.client.get(reverse(self.URL), {'q': 'Python'})
        self.assertEqual(response.status_code, 403)

    def test_empty_query_returns_no_groups(self):
        response = self.client.get(reverse(self.URL))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['groups'], [])

    def test_all_six_kinds_grouped(self):
        response = self.client.get(reverse(self.URL), {'q': 'Python'})
        self.assertEqual(response.status_code, 200)
        names = {g['name'] for g in response.json()['groups']}
        self.assertEqual(names, {'课程', '章节', '课程单元', '练习', '考试', '知识点'})
        course_group = [g for g in response.json()['groups']
                        if g['name'] == '课程'][0]
        self.assertEqual(course_group['items'][0]['label'], 'Python 程序设计')
        self.assertIn('/instructor/course/py-course/',
                      course_group['items'][0]['url'])

    def test_no_match_returns_empty(self):
        response = self.client.get(reverse(self.URL), {'q': '不存在的关键词'})
        self.assertEqual(response.json()['groups'], [])

    def test_other_instructors_content_hidden(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        Course.objects.create(
            title='别人的 Python 课', slug='other-py',
            instructor=other, difficulty_level='beginner')
        response = self.client.get(reverse(self.URL), {'q': '别人的'})
        self.assertEqual(response.json()['groups'], [])


class OnboardingBannerTests(InstructorSearchSetup):
    """T42: first-visit instructor onboarding banner (closable, persisted
    client-side via localStorage — server renders markup + dismiss logic)."""

    def test_banner_rendered_on_dashboard(self):
        response = self.client.get(reverse('learning:instructor-dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '新教师上手三步')
        self.assertContains(response, 'onboardBanner')
        self.assertContains(response, 'onboarding-dismissed')
