"""Exam-question quality assessment tests (plan v3 1.4): grader skill
parsing, per-question endpoint (ownership/config gates + persistence),
whole-exam batch task (failures skipped, notification), and badges on the
manage page."""

import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Notification, User
from .models import Exam, Question, TrueFalseQuestion
from .tasks import exam_grade_status, grade_exam_questions_task


def _make_user(username, user_type='instructor'):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com',
        password='StrongPass123!', user_type=user_type)


class QualitySetup(TestCase):
    def setUp(self):
        cache.clear()
        self.instructor = _make_user('teacher')
        self.exam = Exam.objects.create(
            title='质量卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor)
        self.question = Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text='Python 支持多继承。', points=2, order=0)
        TrueFalseQuestion.objects.create(
            question=self.question, correct_answer=True)
        self.client.force_login(self.instructor)

    def _grade_payload(self):
        return json.dumps({})


class QuestionGradeSkillTests(QualitySetup):
    def test_skill_parses_valid_result(self):
        from apps.ai_agents.skills import QuestionGradeSkill
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        return_value={'score': 92, 'verdict': '优',
                                      'issues': ['无'],
                                      'suggestions': ['保持']}):
            result = QuestionGradeSkill().run({'type': 'true_false'})
        self.assertEqual(result['score'], 92)
        self.assertEqual(result['verdict'], '优')

    def test_skill_neutral_on_garbage_and_failure(self):
        from apps.ai_agents.skills import QuestionGradeSkill
        for bad in ('oops', {'score': 'x', 'verdict': '极好'}, [1, 2]):
            with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                            return_value=bad):
                result = QuestionGradeSkill().run({'type': 'x'})
            self.assertIsNone(result['score'])
            self.assertEqual(result['verdict'], '')
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        side_effect=RuntimeError('boom')):
            self.assertEqual(
                QuestionGradeSkill().run({'type': 'x'})['issues'], [])


class QuestionGradeEndpointTests(QualitySetup):
    GRADE_URL = 'examination:question-ai-grade'

    def test_grade_saves_result(self):
        from apps.ai_agents.skills.question_grader import QuestionGradeSkill
        with mock.patch.object(QuestionGradeSkill, 'run', return_value={
                'score': 78, 'verdict': '良',
                'issues': ['表述可更精确'], 'suggestions': ['补充示例']}):
            response = self.client.post(reverse(
                self.GRADE_URL, args=[self.question.id]),
                data='{}', content_type='application/json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['score'], 78)
        self.assertEqual(body['verdict'], '良')
        self.question.refresh_from_db()
        self.assertEqual(self.question.quality_score, 78)
        self.assertEqual(self.question.quality_verdict, '良')
        self.assertEqual(self.question.quality_feedback['issues'],
                         ['表述可更精确'])

    def test_foreign_instructor_forbidden(self):
        intruder = _make_user('intruder')
        self.client.force_login(intruder)
        response = self.client.post(reverse(
            self.GRADE_URL, args=[self.question.id]),
            data='{}', content_type='application/json')
        self.assertEqual(response.status_code, 403)

    def test_unconfigured_rejected(self):
        with mock.patch('apps.ai_agents.ai_config.is_configured',
                        return_value=False):
            response = self.client.post(reverse(
                self.GRADE_URL, args=[self.question.id]),
                data='{}', content_type='application/json')
        self.assertEqual(response.status_code, 400)


class WholeExamGradeTests(QualitySetup):
    def setUp(self):
        super().setUp()
        self.q2 = Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text='列表可变。', points=2, order=1)
        TrueFalseQuestion.objects.create(question=self.q2, correct_answer=True)

    def test_batch_task_grades_all_and_notifies(self):
        from apps.ai_agents.skills.question_grader import QuestionGradeSkill
        with mock.patch.object(QuestionGradeSkill, 'run', return_value={
                'score': 60, 'verdict': '需修改', 'issues': ['a'],
                'suggestions': ['b']}):
            grade_exam_questions_task.delay(self.exam.id)
        status = exam_grade_status(self.exam.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['graded'], 2)
        self.question.refresh_from_db()
        self.q2.refresh_from_db()
        self.assertEqual(self.question.quality_verdict, '需修改')
        self.assertEqual(self.q2.quality_verdict, '需修改')
        notes = Notification.objects.filter(user=self.instructor)
        self.assertIn('评估', notes.values_list('message', flat=True).first() or '')

    def test_batch_task_skips_failures(self):
        from apps.ai_agents.skills.question_grader import QuestionGradeSkill
        with mock.patch.object(QuestionGradeSkill, 'run',
                               side_effect=RuntimeError('boom')):
            grade_exam_questions_task.delay(self.exam.id)
        status = exam_grade_status(self.exam.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['graded'], 0)
        self.assertEqual(status['failed'], 2)
        self.question.refresh_from_db()
        self.assertIsNone(self.question.quality_score)

    def test_batch_endpoint_requires_manager(self):
        student = _make_user('student', 'student')
        self.client.force_login(student)
        response = self.client.post(reverse(
            'examination:exam-ai-grade-all', args=[self.exam.id]))
        self.assertEqual(response.status_code, 403)

    def test_manage_page_shows_badges(self):
        self.question.quality_score = 88
        self.question.quality_verdict = '良'
        self.question.save()
        response = self.client.get(reverse('examination:exam-manage'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '良')
