"""Question-bank page tests (v4 Phase 4 + T57): dashboard aggregates,
QKV-filtered browsing, promote and clone endpoints with ownership gates."""

import json

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Course, KnowledgePoint
from apps.examination.models import (
    Exam, Question, QuestionIndex, TrueFalseQuestion,
)


class BankPageSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='题库课程', slug='bank-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.kp = KnowledgePoint.objects.create(
            course=self.course, title='列表')
        self.exam = Exam.objects.create(
            title='题库卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor,
            course=self.course)
        self.client.force_login(self.instructor)

    def _bank_question(self, text, quality=None):
        question = Question.objects.create(
            exam=None, question_type='true_false', question_text=text,
            points=2, order=0, difficulty='medium',
            quality_score=quality,
            quality_verdict='良' if quality else '')
        TrueFalseQuestion.objects.create(
            question=question, correct_answer=True)
        question.knowledge_points.add(self.kp)
        return question

    def _exam_question(self, text):
        question = Question.objects.create(
            exam=self.exam, question_type='true_false', question_text=text,
            points=2, order=Question.objects.filter(exam=self.exam).count(),
            difficulty='easy')
        TrueFalseQuestion.objects.create(
            question=question, correct_answer=True)
        question.knowledge_points.add(self.kp)
        return question


class BankPageTests(BankPageSetup):
    def test_student_forbidden(self):
        student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(student)
        response = self.client.get(reverse('examination:bank-manage'))
        self.assertEqual(response.status_code, 403)

    def test_page_renders_dashboard_and_list(self):
        self._bank_question('题库中的题目', quality=80)
        self._exam_question('考试中的题目')
        response = self.client.get(reverse('examination:bank-manage'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '题库中的题目')
        self.assertContains(response, '考试中的题目')
        dashboard = {d['title']: d for d in response.context['dashboard']}
        self.assertEqual(dashboard['题库课程']['count'], 1)
        self.assertEqual(dashboard['题库课程']['avg_quality'], 80)
        self.assertContains(response, '入库')
        self.assertContains(response, '克隆到考试')

    def test_qkv_filters(self):
        self._bank_question('列表的题', quality=90)
        self._bank_question('字典的题', quality=50)
        response = self.client.get(reverse('examination:bank-manage'),
                                   {'quality': '70'})
        titles = [q.question_text for q in response.context['questions']]
        self.assertEqual(titles, ['列表的题'])
        response = self.client.get(reverse('examination:bank-manage'),
                                   {'q': '字典'})
        titles = [q.question_text for q in response.context['questions']]
        self.assertEqual(titles, ['字典的题'])


class BankActionTests(BankPageSetup):
    def test_promote_endpoint(self):
        question = self._exam_question('要入库的题')
        response = self.client.post(
            reverse('examination:bank-promote', args=[question.id]),
            data='{}', content_type='application/json')
        self.assertEqual(response.status_code, 200)
        bank = Question.objects.get(exam__isnull=True,
                                    question_text='要入库的题')
        self.assertEqual(bank.source_question_id, question.id)

    def test_promote_foreign_exam_forbidden(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        foreign_exam = Exam.objects.create(
            title='别人的卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=other)
        question = Question.objects.create(
            exam=foreign_exam, question_type='true_false',
            question_text='别人的题', points=2, order=0)
        TrueFalseQuestion.objects.create(
            question=question, correct_answer=True)
        response = self.client.post(
            reverse('examination:bank-promote', args=[question.id]),
            data='{}', content_type='application/json')
        self.assertEqual(response.status_code, 403)

    def test_clone_endpoint(self):
        bank = self._bank_question('待克隆的题')
        response = self.client.post(
            reverse('examination:bank-clone', args=[bank.id]),
            data=json.dumps({'exam_id': self.exam.id}),
            content_type='application/json')
        self.assertEqual(response.status_code, 200)
        clone = Question.objects.get(exam=self.exam,
                                     question_text='待克隆的题')
        self.assertEqual(clone.source_question_id, bank.id)
        self.assertIsNone(bank.exam_id)  # bank row untouched

    def test_clone_rejects_exam_question(self):
        question = self._exam_question('卷内题')
        response = self.client.post(
            reverse('examination:bank-clone', args=[question.id]),
            data=json.dumps({'exam_id': self.exam.id}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_clone_foreign_exam_forbidden(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        foreign_exam = Exam.objects.create(
            title='别人的卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=other)
        bank = self._bank_question('待克隆的题2')
        response = self.client.post(
            reverse('examination:bank-clone', args=[bank.id]),
            data=json.dumps({'exam_id': foreign_exam.id}),
            content_type='application/json')
        self.assertEqual(response.status_code, 403)

    def test_rebuild_keeps_index_for_bank_questions(self):
        from django.core.management import call_command
        bank = self._bank_question('重建后仍在')
        call_command('rebuild_question_index', verbosity=0)
        self.assertTrue(QuestionIndex.objects.filter(
            question=bank).exists())
