"""Difficulty calibration tests (plan v3 1.5): answer-rate statistics with
sample threshold, adjacent-rung suggestions, one-click adopt endpoint, and
manage-page badge rendering."""

import json

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.examination.models import (
    Exam, ExamAnswer, Question, StudentExam, TrueFalseQuestion,
)
from apps.examination.views import (
    CALIBRATION_MIN_SAMPLE, _calibration,
)


class CalibrationSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.exam = Exam.objects.create(
            title='校准卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor)
        self.question = Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text='TF?', points=2, order=0, difficulty='medium')
        TrueFalseQuestion.objects.create(
            question=self.question, correct_answer=True)
        self.client.force_login(self.instructor)

    def _answers(self, correct_count, total=None):
        """Create submitted graded answers (all correct first)."""
        total = total if total is not None else correct_count
        for i in range(total):
            attempt = StudentExam.objects.create(
                student=self.student, exam=self.exam, attempt_number=i + 1,
                time_remaining_seconds=1800, is_submitted=True)
            is_correct = i < correct_count
            ExamAnswer.objects.create(
                student_exam=attempt, question=self.question,
                is_correct=is_correct,
                points_awarded=2 if is_correct else 0, status='graded',
                answer_data={'selected': is_correct})

    def _adopt(self, difficulty):
        return self.client.post(
            reverse('examination:question-difficulty-adopt',
                    args=[self.question.id]),
            data=json.dumps({'difficulty': difficulty}),
            content_type='application/json')


class CalibrationComputationTests(CalibrationSetup):
    def test_insufficient_sample_no_suggestion(self):
        cal = _calibration(
            {'total': CALIBRATION_MIN_SAMPLE - 1, 'rate': 100}, 'medium')
        self.assertFalse(cal['suggestion'])

    def test_too_easy_suggests_next_rung(self):
        cal = _calibration({'total': 25, 'rate': 90}, 'medium')
        self.assertTrue(cal['suggestion'])
        self.assertEqual(cal['verdict'], '偏简单')
        self.assertEqual(cal['new_difficulty'], 'hard')

    def test_too_hard_suggests_previous_rung(self):
        cal = _calibration({'total': 25, 'rate': 30}, 'medium')
        self.assertTrue(cal['suggestion'])
        self.assertEqual(cal['verdict'], '偏难')
        self.assertEqual(cal['new_difficulty'], 'easy')

    def test_extreme_rung_no_suggestion(self):
        # already hardest and still "too easy" → nothing to suggest
        cal = _calibration({'total': 25, 'rate': 100}, 'hard')
        self.assertFalse(cal['suggestion'])
        cal = _calibration({'total': 25, 'rate': 5}, 'easy')
        self.assertFalse(cal['suggestion'])

    def test_reasonable_rate_no_suggestion(self):
        cal = _calibration({'total': 30, 'rate': 65}, 'medium')
        self.assertFalse(cal['suggestion'])


class CalibrationPageAndAdoptTests(CalibrationSetup):
    def test_manage_page_shows_badge_with_sufficient_sample(self):
        self._answers(correct_count=22, total=25)  # 88% → 偏简单
        response = self.client.get(reverse('examination:exam-manage'))
        self.assertContains(response, '偏简单')
        self.assertContains(response, '88%')
        self.assertContains(response, '采纳')

    def test_manage_page_hides_badge_with_insufficient_sample(self):
        self._answers(correct_count=18, total=19)
        response = self.client.get(reverse('examination:exam-manage'))
        self.assertNotContains(response, '偏简单')
        self.assertNotContains(response, '偏难')

    def test_adopt_saves_difficulty(self):
        self._answers(correct_count=22, total=25)
        response = self._adopt('hard')
        self.assertEqual(response.status_code, 200)
        self.question.refresh_from_db()
        self.assertEqual(self.question.difficulty, 'hard')

    def test_adopt_invalid_difficulty_rejected(self):
        response = self._adopt('impossible')
        self.assertEqual(response.status_code, 400)

    def test_adopt_foreign_manager_forbidden(self):
        intruder = User.objects.create_user(
            username='intruder', email='i@example.com',
            password='StrongPass123!', user_type='instructor')
        self.client.force_login(intruder)
        response = self._adopt('hard')
        self.assertEqual(response.status_code, 403)
