"""Exam create-form UX tests (plan v3 3.4): AI description autofill
endpoint, course→knowledge-point live info, and client-side validation
markup."""

import json
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Course, KnowledgePoint


class ExamFormUXSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='表单课程', slug='form-course',
            instructor=self.instructor, difficulty_level='beginner')
        KnowledgePoint.objects.create(course=self.course, title='知识点A')
        KnowledgePoint.objects.create(course=self.course, title='知识点B')
        self.client.force_login(self.instructor)


class ExamDescribeTests(ExamFormUXSetup):
    def test_describe_returns_description(self):
        with mock.patch('apps.examination.exam_describe.generate_exam_description',
                        return_value='一份期中考试说明。'):
            response = self.client.post(
                reverse('examination:exam-describe'),
                data=json.dumps({'title': '期中考试'}),
                content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['description'], '一份期中考试说明。')

    def test_describe_empty_title_rejected(self):
        response = self.client.post(
            reverse('examination:exam-describe'),
            data=json.dumps({'title': '  '}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_describe_unconfigured_rejected(self):
        with mock.patch('apps.ai_agents.ai_config.is_configured',
                        return_value=False):
            response = self.client.post(
                reverse('examination:exam-describe'),
                data=json.dumps({'title': '期中考试'}),
                content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_describe_student_forbidden(self):
        student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(student)
        response = self.client.post(
            reverse('examination:exam-describe'),
            data=json.dumps({'title': 'x'}),
            content_type='application/json')
        self.assertEqual(response.status_code, 403)


class ExamCourseKPInfoTests(ExamFormUXSetup):
    def test_own_course_info(self):
        response = self.client.get(
            reverse('examination:exam-course-kp-info'),
            {'course_id': self.course.id})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 2)
        self.assertEqual(data['titles'], ['知识点A', '知识点B'])
        self.assertIn(f'/instructor/course/{self.course.slug}/',
                      data['preview_url'])

    def test_foreign_course_404(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        foreign = Course.objects.create(
            title='别人的课', slug='foreign-course',
            instructor=other, difficulty_level='beginner')
        response = self.client.get(
            reverse('examination:exam-course-kp-info'),
            {'course_id': foreign.id})
        self.assertEqual(response.status_code, 404)

    def test_staff_can_view_any_course(self):
        staff = User.objects.create_user(
            username='staff', email='st@example.com',
            password='StrongPass123!', user_type='instructor', is_staff=True)
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        foreign = Course.objects.create(
            title='别人的课', slug='foreign-course',
            instructor=other, difficulty_level='beginner')
        self.client.force_login(staff)
        response = self.client.get(
            reverse('examination:exam-course-kp-info'),
            {'course_id': foreign.id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 0)


class ExamFormValidationMarkupTests(ExamFormUXSetup):
    def test_form_carries_ux_markup(self):
        response = self.client.get(reverse('examination:exam-create'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'AI 自动补全说明')
        self.assertContains(response, 'kpInfo')
        self.assertContains(response, 'validateExamForm')
        self.assertContains(response, '时长需在 1-600 分钟之间')
