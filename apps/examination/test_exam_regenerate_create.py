"""Tests for exam regenerate (AI 重新生成) and manual question creation
(添加题目) — 用户要求：生成试卷后可用 AI 重来，还能编辑添加。"""

import json
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Course, KnowledgePoint
from .models import Exam, MultipleChoiceQuestion, Question


def _make_user(username, user_type='instructor'):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com',
        password='StrongPass123!', user_type=user_type)


class ExamRegenerateTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = _make_user('reg_teacher')
        self.client.force_login(self.instructor)
        self.exam = Exam.objects.create(
            title='再生卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor)
        Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text='旧题目', points=2, order=0)

    def _post(self, **payload):
        data = dict(count=10, difficulty='intermediate')
        data.update(payload)
        return self.client.post(
            reverse('examination:exam-ai-generate', args=[self.exam.id]),
            data=json.dumps(data), content_type='application/json')

    def test_non_empty_without_replace_still_rejected(self):
        response = self._post()
        self.assertEqual(response.status_code, 400)
        self.assertIn('已有题目', response.json()['error'])

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    @mock.patch('apps.ai_agents.skills.ExamSkill')
    def test_replace_clears_old_and_regenerates(self, mock_skill, _cfg):
        mock_skill.return_value.run.return_value = {
            'questions': [], 'code_validated': '0/0',
            'duplicates_skipped': 0}
        response = self._post(replace=True)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['success'])
        self.assertEqual(self.exam.questions.count(), 0)  # 旧题已清
        mock_skill.return_value.run.assert_called_once()

    @mock.patch('apps.ai_agents.ai_config.is_configured', return_value=True)
    def test_replace_published_rejected(self, _cfg):
        self.exam.is_published = True
        self.exam.save()
        response = self._post(replace=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn('下线', response.json()['error'])
        self.assertEqual(self.exam.questions.count(), 1)  # 未被清空


class QuestionCreateTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = _make_user('qc_teacher')
        self.client.force_login(self.instructor)
        self.course = Course.objects.create(
            title='创建课程', slug='qc-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.kp = KnowledgePoint.objects.create(
            course=self.course, title='列表', order=0)
        self.exam = Exam.objects.create(
            title='手动卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor,
            course=self.course)

    def _create_url(self, q_type):
        return f"{reverse('examination:question-create', args=[self.exam.id])}?type={q_type}"

    def test_form_renders_per_type(self):
        for q_type in ('multiple_choice', 'true_false', 'code', 'essay'):
            response = self.client.get(self._create_url(q_type))
            self.assertEqual(response.status_code, 200, q_type)
            self.assertContains(response, '添加题目')

    def test_create_multiple_choice_with_kp(self):
        response = self.client.post(self._create_url('multiple_choice'), {
            'question_type': 'multiple_choice',
            'text': '列表用什么括号？', 'points': '4',
            'option_a': '[]', 'option_b': '()', 'option_c': '{}',
            'option_d': '<>', 'correct_answer': 'A',
            'explanation': '列表用方括号',
            'knowledge_points': [str(self.kp.id)],
        })
        self.assertRedirects(response, reverse('examination:exam-manage'))
        question = Question.objects.get(exam=self.exam)
        self.assertEqual(question.question_type, 'multiple_choice')
        self.assertEqual(question.points, 4)
        specific = MultipleChoiceQuestion.objects.get(question=question)
        self.assertEqual(specific.correct_answer, 'A')
        self.assertEqual(list(question.knowledge_points.all()), [self.kp])

    def test_create_code_question_sandbox_validated(self):
        response = self.client.post(self._create_url('code'), {
            'question_type': 'code',
            'text': '写 add 函数', 'points': '10',
            'starter_code': 'def add(a, b):\n    pass',
            'solution_code': 'def add(a, b):\n    return a + b',
            'test_cases': json.dumps(
                [{'input': 'add(1, 2)', 'expected': 3}]),
            'explanation': '直接相加',
        })
        self.assertRedirects(response, reverse('examination:exam-manage'))
        self.assertEqual(Question.objects.filter(exam=self.exam).count(), 1)

    def test_create_code_question_bad_solution_rejected(self):
        response = self.client.post(self._create_url('code'), {
            'question_type': 'code',
            'text': '写 add 函数', 'points': '10',
            'solution_code': 'def add(a, b):\n    return a - b',
            'test_cases': json.dumps(
                [{'input': 'add(1, 2)', 'expected': 3}]),
        })
        self.assertRedirects(response, self._create_url('code'))
        self.assertEqual(Question.objects.filter(exam=self.exam).count(), 0)

    def test_published_exam_rejected(self):
        self.exam.is_published = True
        self.exam.save()
        response = self.client.get(self._create_url('multiple_choice'))
        self.assertRedirects(response, reverse('examination:exam-manage'))
        self.assertEqual(Question.objects.filter(exam=self.exam).count(), 0)

    def test_other_instructor_forbidden(self):
        other = _make_user('qc_other')
        self.client.force_login(other)
        response = self.client.get(self._create_url('multiple_choice'))
        self.assertEqual(response.status_code, 403)
