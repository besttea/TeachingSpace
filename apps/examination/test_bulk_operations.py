"""Bulk-operation tests (plan v3 3.5): question bulk delete + bulk AI
modify (task skips failures, notifies), exercise bulk delete with
submission-history protection."""

import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Notification, User
from apps.training.models import Exercise, Submission
from apps.examination.models import Exam, Question, TrueFalseQuestion
from apps.examination.tasks import bulk_modify_questions_task, bulk_modify_status


def _user(username, user_type='instructor'):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com',
        password='StrongPass123!', user_type=user_type)


def _exercise(title, created_by=None):
    return Exercise.objects.create(
        title=title, slug=title.replace(' ', '-'), description='x',
        difficulty='beginner', created_by=created_by,
        solution_code='pass', test_cases=[{'input': '1', 'expected': 1}])


class ExamBulkOperationsSetup(TestCase):
    def setUp(self):
        cache.clear()
        self.instructor = _user('teacher')
        self.exam = Exam.objects.create(
            title='批量卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor)
        self.client.force_login(self.instructor)

    def _question(self, text='Q'):
        q = Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text=text, points=2, order=Question.objects.count())
        TrueFalseQuestion.objects.create(question=q, correct_answer=True)
        return q


class ExamBulkDeleteTests(ExamBulkOperationsSetup):
    def test_bulk_delete(self):
        q1 = self._question('A')
        q2 = self._question('B')
        response = self.client.post(
            reverse('examination:exam-questions-bulk-delete',
                    args=[self.exam.id]),
            data=json.dumps({'ids': [q1.id, q2.id]}),
            content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['deleted'], 2)
        self.assertEqual(self.exam.questions.count(), 0)

    def test_partial_ids_only_delete_existing(self):
        q1 = self._question('A')
        response = self.client.post(
            reverse('examination:exam-questions-bulk-delete',
                    args=[self.exam.id]),
            data=json.dumps({'ids': [q1.id, 9999]}),
            content_type='application/json')
        self.assertEqual(response.json()['deleted'], 1)

    def test_empty_selection_rejected(self):
        response = self.client.post(
            reverse('examination:exam-questions-bulk-delete',
                    args=[self.exam.id]),
            data=json.dumps({'ids': []}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_foreign_manager_forbidden(self):
        intruder = _user('intruder')
        self.client.force_login(intruder)
        q1 = self._question('A')
        response = self.client.post(
            reverse('examination:exam-questions-bulk-delete',
                    args=[self.exam.id]),
            data=json.dumps({'ids': [q1.id]}),
            content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.exam.questions.count(), 1)


class ExamBulkModifyTests(ExamBulkOperationsSetup):
    def test_task_modifies_selected_and_skips_failures(self):
        from apps.ai_agents.examination_agent import ExaminationAgent
        q1 = self._question('原文A')
        q2 = self._question('原文B')
        q3 = self._question('原文C')
        with mock.patch.object(ExaminationAgent, 'modify_question',
                               side_effect=[
                                   {'text': '改后A', 'points': 2},
                                   RuntimeError('boom'),
                                   {'text': '改后C', 'points': 3},
                               ]):
            bulk_modify_questions_task.delay(
                self.exam.id, [q1.id, q2.id, q3.id], '更口语化')
        status = bulk_modify_status(self.exam.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['modified'], 2)
        self.assertEqual(status['failed'], 1)
        q1.refresh_from_db()
        q2.refresh_from_db()
        q3.refresh_from_db()
        self.assertEqual(q1.question_text, '改后A')
        self.assertEqual(q2.question_text, '原文B')  # failed → untouched
        self.assertEqual(q3.question_text, '改后C')
        notes = Notification.objects.filter(user=self.instructor)
        self.assertIn('批量', notes.values_list('message', flat=True).first() or '')

    def test_endpoint_gates(self):
        student = _user('student', 'student')
        self.client.force_login(student)
        response = self.client.post(
            reverse('examination:exam-questions-bulk-ai-modify',
                    args=[self.exam.id]),
            data=json.dumps({'ids': [1], 'instruction': 'x'}),
            content_type='application/json')
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.instructor)
        response = self.client.post(
            reverse('examination:exam-questions-bulk-ai-modify',
                    args=[self.exam.id]),
            data=json.dumps({'ids': [], 'instruction': 'x'}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            reverse('examination:exam-questions-bulk-ai-modify',
                    args=[self.exam.id]),
            data=json.dumps({'ids': [1], 'instruction': '  '}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)


class ExerciseBulkDeleteTests(TestCase):
    def setUp(self):
        self.instructor = _user('teacher')
        self.client.force_login(self.instructor)

    def _post(self, ids, force=False):
        return self.client.post(
            reverse('training:exercises-bulk-delete'),
            data=json.dumps({'ids': ids, 'force': '1' if force else ''}),
            content_type='application/json')

    def test_delete_without_history(self):
        ex1 = _exercise('a-one', self.instructor)
        ex2 = _exercise('a-two', self.instructor)
        response = self._post([ex1.id, ex2.id])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['deleted'], 2)
        self.assertEqual(Exercise.objects.count(), 0)

    def test_protected_requires_force_then_deletes(self):
        student = _user('student', 'student')
        ex = _exercise('a-protected', self.instructor)
        Submission.objects.create(exercise=ex, student=student, code='x',
                                  status='failed')
        response = self._post([ex.id])
        self.assertEqual(response.status_code, 409)
        self.assertIn('protected_titles', response.json())
        self.assertTrue(Exercise.objects.filter(pk=ex.id).exists())

        response = self._post([ex.id], force=True)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Exercise.objects.filter(pk=ex.id).exists())

    def test_student_forbidden(self):
        student = _user('student', 'student')
        self.client.force_login(student)
        response = self._post([1])
        self.assertEqual(response.status_code, 403)

    def test_empty_selection_rejected(self):
        response = self._post([])
        self.assertEqual(response.status_code, 400)
