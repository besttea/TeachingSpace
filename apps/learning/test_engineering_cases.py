"""Engineering case tests (申报书批次③·D1 一期): model, instructor CRUD
with ownership gates, student visibility (published courses only), course
page cards, and chat-assistant digest inclusion."""

import json

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import (
    Chapter, Course, EngineeringCase, KnowledgePoint,
)
from apps.chat.notebook_tools import get_course_digest


class CaseSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='案例课', slug='case-course',
            instructor=self.instructor, difficulty_level='beginner',
            is_published=True)
        chapter = Chapter.objects.create(
            course=self.course, title='第1章', order=1)
        self.kp = KnowledgePoint.objects.create(
            course=self.course, chapter=chapter, title='结构分析')

    def _create_case(self, title='单层厂房排架设计'):
        case = EngineeringCase.objects.create(
            course=self.course, title=title, description='案例简介',
            background='工程背景文本',
            steps=[{'title': '建模', 'content': '建立计算模型'}],
            images=[{'url': '/media/images/fig1.png', 'caption': '图1'}])
        case.knowledge_points.add(self.kp)
        return case


class CaseCrudTests(CaseSetup):
    def test_create_case_with_kps(self):
        self.client.force_login(self.instructor)
        response = self.client.post(
            reverse('learning:instructor-case-create',
                    args=[self.course.slug]), {
                'title': '新案例',
                'description': 'd',
                'background': 'b',
                'steps': json.dumps([{'title': 's', 'content': 'c'}]),
                'images': json.dumps([{'url': '/x.png', 'caption': 'c'}]),
                'knowledge_points': [str(self.kp.id)],
            })
        self.assertRedirects(response, reverse(
            'learning:instructor-course-manage', args=[self.course.slug]))
        case = EngineeringCase.objects.get(title='新案例')
        self.assertEqual(case.steps[0]['title'], 's')
        self.assertEqual(list(case.knowledge_points.values_list('id', flat=True)),
                         [self.kp.id])

    def test_create_invalid_json_dropped(self):
        self.client.force_login(self.instructor)
        self.client.post(
            reverse('learning:instructor-case-create',
                    args=[self.course.slug]),
            {'title': '坏JSON', 'steps': 'not-json', 'images': '[1]'})
        case = EngineeringCase.objects.get(title='坏JSON')
        self.assertEqual(case.steps, [])
        self.assertEqual(case.images, [])

    def test_edit_and_delete(self):
        case = self._create_case()
        self.client.force_login(self.instructor)
        self.client.post(reverse('learning:instructor-case-edit',
                                 args=[case.id]),
                         {'title': '改名案例', 'background': '新背景',
                          'steps': '[]', 'images': '[]',
                          'knowledge_points': []})
        case.refresh_from_db()
        self.assertEqual(case.title, '改名案例')
        self.assertEqual(case.background, '新背景')
        self.assertEqual(case.knowledge_points.count(), 0)
        self.client.post(reverse('learning:instructor-case-delete',
                                 args=[case.id]))
        self.assertFalse(EngineeringCase.objects.filter(pk=case.id).exists())

    def test_foreign_instructor_forbidden(self):
        case = self._create_case()
        intruder = User.objects.create_user(
            username='intruder', email='i@example.com',
            password='StrongPass123!', user_type='instructor')
        self.client.force_login(intruder)
        response = self.client.post(
            reverse('learning:instructor-case-create',
                    args=[self.course.slug]), {'title': 'x'})
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            reverse('learning:instructor-case-delete', args=[case.id]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(EngineeringCase.objects.filter(pk=case.id).exists())


class CaseVisibilityTests(CaseSetup):
    def test_student_sees_published_course_cases(self):
        case = self._create_case()
        self.client.force_login(self.student)
        response = self.client.get(reverse(
            'learning:course-detail', args=[self.course.slug]))
        self.assertContains(response, '工程案例')
        self.assertContains(response, case.title)
        detail = self.client.get(reverse('learning:case-detail',
                                         args=[case.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, '工程背景文本')
        self.assertContains(detail, '建模')

    def test_draft_course_case_hidden_from_student(self):
        case = self._create_case()
        self.course.is_published = False
        self.course.save()
        self.client.force_login(self.student)
        detail = self.client.get(reverse('learning:case-detail',
                                         args=[case.id]))
        self.assertEqual(detail.status_code, 404)

    def test_instructor_sees_manage_card(self):
        self._create_case()
        self.client.force_login(self.instructor)
        response = self.client.get(reverse(
            'learning:instructor-course-manage', args=[self.course.slug]))
        self.assertContains(response, '工程案例库')
        self.assertContains(response, '单层厂房排架设计')

    def test_chat_digest_includes_cases(self):
        self._create_case()
        result = get_course_digest('案例课')
        self.assertIn('工程案例', result['digest'])
        self.assertIn('单层厂房排架设计', result['digest'])
