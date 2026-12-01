"""Per-knowledge-point exam analysis tests (plan v3 4.1): aggregation over
graded answers, pending (ungraded essay) exclusion, worst-first ordering,
unbound grouping, and page rendering for student + instructor."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Course, KnowledgePoint
from .kp_analysis import exam_kp_analysis
from .models import (
    Exam, ExamAnswer, Question, StudentExam, TrueFalseQuestion,
)


class KPAnalysisSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='分析课程', slug='analysis-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.kp_a = KnowledgePoint.objects.create(
            course=self.course, title='知识点A')
        self.kp_b = KnowledgePoint.objects.create(
            course=self.course, title='知识点B')
        self.exam = Exam.objects.create(
            title='分析卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course,
            created_by=self.instructor, show_results_immediately=True)
        self.attempt = StudentExam.objects.create(
            student=self.student, exam=self.exam, attempt_number=1,
            time_remaining_seconds=1800, is_submitted=True)

    def _answer(self, kp, is_correct, qtype='true_false', status='graded'):
        question = Question.objects.create(
            exam=self.exam, question_type=qtype,
            question_text=f'Q-{Question.objects.count()}', points=2,
            order=Question.objects.count())
        if qtype == 'true_false':
            TrueFalseQuestion.objects.create(
                question=question, correct_answer=True)
        if kp is not None:
            question.knowledge_points.add(kp)
        return ExamAnswer.objects.create(
            student_exam=self.attempt, question=question,
            is_correct=is_correct,
            points_awarded=2 if is_correct else 0, status=status,
            answer_data={'selected': bool(is_correct)})


class KPAnalysisComputationTests(KPAnalysisSetup):
    def test_per_kp_scores_and_worst_first(self):
        self._answer(self.kp_a, is_correct=True)
        self._answer(self.kp_a, is_correct=False)
        self._answer(self.kp_b, is_correct=True)
        analysis = exam_kp_analysis(self.attempt)
        rows = {r['kp'].id: r for r in analysis['rows']}
        self.assertEqual(rows[self.kp_a.id]['score'], 50)
        self.assertEqual(rows[self.kp_a.id]['state'], '需加强')
        self.assertEqual(rows[self.kp_b.id]['score'], 100)
        self.assertEqual(rows[self.kp_b.id]['state'], '扎实')
        # worst-first
        self.assertEqual(analysis['rows'][0]['kp'].id, self.kp_a.id)

    def test_pending_answers_excluded_from_ratio(self):
        self._answer(self.kp_a, is_correct=False)
        # ungraded essay: is_correct None → pending, not part of the ratio
        self._answer(self.kp_a, None, qtype='essay', status='needs_review')
        analysis = exam_kp_analysis(self.attempt)
        row = analysis['rows'][0]
        self.assertEqual(row['graded'], 1)
        self.assertEqual(row['pending'], 1)
        self.assertEqual(row['score'], 0)

    def test_unbound_questions_grouped_separately(self):
        self._answer(None, is_correct=True)
        self._answer(None, is_correct=False)
        self._answer(self.kp_a, is_correct=True)
        analysis = exam_kp_analysis(self.attempt)
        self.assertEqual(analysis['unbound']['graded'], 2)
        self.assertEqual(analysis['unbound']['correct'], 1)
        self.assertEqual(len(analysis['rows']), 1)

    def test_no_answers(self):
        analysis = exam_kp_analysis(self.attempt)
        self.assertEqual(analysis['rows'], [])
        self.assertEqual(analysis['unbound']['graded'], 0)


class KPAnalysisPageTests(KPAnalysisSetup):
    def test_student_results_page_shows_analysis(self):
        self._answer(self.kp_a, is_correct=False)
        self.client.force_login(self.student)
        response = self.client.get(reverse(
            'examination:exam-results', args=[self.attempt.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '按知识点')
        self.assertContains(response, '知识点A')
        self.assertContains(response, '需加强')

    def test_instructor_review_console_shows_analysis(self):
        # essay answer needing review pulls the attempt into the console
        self._answer(self.kp_a, None, qtype='essay', status='needs_review')
        self.client.force_login(self.instructor)
        response = self.client.get(reverse(
            'examination:exam-review', args=[self.exam.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '按知识点')
        self.assertContains(response, '知识点A')

    def test_other_student_cannot_view_results(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(other)
        response = self.client.get(reverse(
            'examination:exam-results', args=[self.attempt.id]))
        self.assertEqual(response.status_code, 404)
