"""QKV question-index tests (plan v4 Phase 1): signal synchronization,
fingerprint dedup, answer-stat refresh, the query API, and the rebuild
command."""

from django.core.management import call_command
from django.test import TestCase

from apps.accounts.models import User
from apps.learning.models import Course, KnowledgePoint
from .models import (
    Exam, ExamAnswer, Question, QuestionIndex, StudentExam, TrueFalseQuestion,
)
from .question_bank import (
    find_duplicates, index_digest, near_duplicates, promote_to_bank,
    query_questions, stats_for, use_in_exam,
)
from .signals import question_fingerprint


class QKVSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='索引课程', slug='index-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.kp = KnowledgePoint.objects.create(
            course=self.course, title='列表')
        self.exam = Exam.objects.create(
            title='索引卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor,
            course=self.course)
        self.question = Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text='Python 列表可变。', points=2, order=0,
            difficulty='easy')
        TrueFalseQuestion.objects.create(
            question=self.question, correct_answer=True)
        self.question.knowledge_points.add(self.kp)

    def _answer(self, question, is_correct):
        attempt = StudentExam.objects.create(
            student=self.student, exam=self.exam,
            attempt_number=StudentExam.objects.count() + 1,
            time_remaining_seconds=1800, is_submitted=True)
        ExamAnswer.objects.create(
            student_exam=attempt, question=question, is_correct=is_correct,
            points_awarded=2 if is_correct else 0, status='graded',
            answer_data={'selected': is_correct})


class SignalSyncTests(QKVSetup):
    def test_question_save_creates_index_row(self):
        row = QuestionIndex.objects.get(question=self.question)
        self.assertEqual(row.course_id, self.course.id)
        self.assertEqual(row.difficulty, 'easy')
        self.assertEqual(row.kp_ids, [self.kp.id])
        self.assertEqual(row.fingerprint, question_fingerprint(self.question))

    def test_text_change_refreshes_fingerprint(self):
        old = question_fingerprint(self.question)
        self.question.question_text = '完全不同的题干内容'
        self.question.save()
        row = QuestionIndex.objects.get(question=self.question)
        self.assertNotEqual(row.fingerprint, old)
        self.assertEqual(row.fingerprint, question_fingerprint(self.question))

    def test_kp_m2m_change_refreshes_kp_ids(self):
        kp2 = KnowledgePoint.objects.create(course=self.course, title='字典')
        self.question.knowledge_points.add(kp2)
        row = QuestionIndex.objects.get(question=self.question)
        self.assertEqual(row.kp_ids, sorted([self.kp.id, kp2.id]))
        self.question.knowledge_points.remove(kp2)
        row.refresh_from_db()
        self.assertEqual(row.kp_ids, [self.kp.id])

    def test_answer_save_refreshes_stats(self):
        self._answer(self.question, True)
        self._answer(self.question, False)
        row = QuestionIndex.objects.get(question=self.question)
        self.assertEqual(row.answer_total, 2)
        self.assertEqual(row.answer_correct, 1)
        self.assertEqual(row.pass_rate, 50)

    def test_pending_answer_does_not_count(self):
        attempt = StudentExam.objects.create(
            student=self.student, exam=self.exam, attempt_number=1,
            time_remaining_seconds=1800, is_submitted=True)
        ExamAnswer.objects.create(
            student_exam=attempt, question=self.question, is_correct=None,
            status='needs_review', answer_data={'text': 'x'})
        row = QuestionIndex.objects.get(question=self.question)
        self.assertEqual(row.answer_total, 0)


class QueryAPITests(QKVSetup):
    def _other_question(self, text, difficulty='hard', quality=80):
        q = Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text=text, points=2,
            order=Question.objects.count(), difficulty=difficulty,
            quality_score=quality, quality_verdict='良')
        TrueFalseQuestion.objects.create(question=q, correct_answer=True)
        return q

    def test_filter_by_difficulty_and_quality(self):
        hard = self._other_question('另一题', difficulty='hard', quality=90)
        result = query_questions(difficulty='hard')
        self.assertEqual(result, [hard])
        result = query_questions(min_quality=85)
        self.assertEqual(result, [hard])

    def test_filter_by_course_and_kp(self):
        self._other_question('另一题')
        result = query_questions(course=self.course.id)
        self.assertEqual(len(result), 2)
        result = query_questions(kp_ids=[self.kp.id])
        self.assertEqual(result, [self.question])  # only kp-bound one

    def test_pass_rate_band_excludes_ungraded(self):
        self._answer(self.question, True)
        self._answer(self.question, False)  # 50%
        other = self._other_question('未作答的题')
        result = query_questions(max_pass_rate=60)
        self.assertEqual(result, [self.question])
        self.assertNotIn(other, result)

    def test_exclude_list(self):
        other = self._other_question('另一题')
        result = query_questions(exclude_question_ids=[other.id])
        self.assertEqual(result, [self.question])

    def test_find_duplicates_by_fingerprint(self):
        dup = Question.objects.create(
            exam=self.exam, question_type='true_false',
            question_text='Python 列表可变。', points=2,
            order=Question.objects.count(), difficulty='easy')
        TrueFalseQuestion.objects.create(question=dup, correct_answer=False)
        dups = find_duplicates(dup)
        self.assertEqual(dups, [self.question])

    def test_near_duplicates_threshold(self):
        self._other_question('Python 列表是可变的吗')
        matches = near_duplicates('Python 列表可变吗', threshold=0.8)
        self.assertGreaterEqual(len(matches), 1)

    def test_stats_and_digest(self):
        stats = stats_for(self.question.id)
        self.assertEqual(stats['kp_ids'], [self.kp.id])
        self.assertEqual(stats['course_id'], self.course.id)
        digest = index_digest(self.question)
        self.assertEqual(digest['question_id'], self.question.id)
        self.assertIn('text', digest['q'])

    def test_rebuild_command_is_idempotent(self):
        self._answer(self.question, True)
        call_command('rebuild_question_index', verbosity=0)
        self.assertEqual(QuestionIndex.objects.count(), 1)
        row = QuestionIndex.objects.get(question=self.question)
        self.assertEqual(row.answer_total, 1)
        call_command('rebuild_question_index', verbosity=0)
        self.assertEqual(QuestionIndex.objects.count(), 1)


class BankLifecycleTests(QKVSetup):
    """v4 Phase 2: promote → bank query → use in exam, provenance and
    idempotency."""

    def test_promote_creates_bank_clone_with_provenance(self):
        bank = promote_to_bank(self.question)
        self.assertIsNone(bank.exam_id)
        self.assertEqual(bank.source_question_id, self.question.id)
        self.assertEqual(bank.question_text, self.question.question_text)
        self.assertEqual(bank.difficulty, 'easy')  # not the hardcoded medium
        # typed row cloned
        self.assertTrue(
            bank.get_specific_question().correct_answer is True)
        # knowledge points copied
        self.assertEqual(
            list(bank.knowledge_points.values_list('id', flat=True)),
            [self.kp.id])
        # index row exists with kp-derived course fallback
        row = QuestionIndex.objects.get(question=bank)
        self.assertEqual(row.course_id, self.course.id)
        # the original exam question is untouched
        self.question.refresh_from_db()
        self.assertIsNotNone(self.question.exam_id)

    def test_promote_is_idempotent_by_fingerprint(self):
        first = promote_to_bank(self.question)
        second = promote_to_bank(self.question)
        self.assertEqual(first.id, second.id)
        self.assertEqual(QuestionIndex.objects.filter(
            question__exam__isnull=True).count(), 1)

    def test_use_in_exam_clones_bank_question(self):
        from apps.examination.models import Exam
        bank = promote_to_bank(self.question)
        other_exam = Exam.objects.create(
            title='另一卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor)
        clone = use_in_exam(bank, other_exam, order=3)
        self.assertEqual(clone.exam_id, other_exam.id)
        self.assertEqual(clone.source_question_id, bank.id)
        self.assertEqual(clone.order, 3)
        self.assertEqual(
            list(clone.knowledge_points.values_list('id', flat=True)),
            [self.kp.id])
        # the bank row itself stays in the bank
        bank.refresh_from_db()
        self.assertIsNone(bank.exam_id)

    def test_use_in_exam_rejects_non_bank_question(self):
        with self.assertRaises(ValueError):
            use_in_exam(self.question, self.exam)

    def test_bank_only_query(self):
        promote_to_bank(self.question)
        result = query_questions(bank_only=True)
        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0].exam_id)
        # default query still includes the exam question
        self.assertEqual(len(query_questions()), 2)

    def test_promote_command(self):
        call_command('promote_exam_to_bank', exam_id=self.exam.id,
                     verbosity=0)
        self.assertEqual(QuestionIndex.objects.filter(
            question__exam__isnull=True).count(), 1)
        # idempotent
        call_command('promote_exam_to_bank', exam_id=self.exam.id,
                     verbosity=0)
        self.assertEqual(QuestionIndex.objects.filter(
            question__exam__isnull=True).count(), 1)
