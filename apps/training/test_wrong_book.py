"""Wrong-question book tests (plan v3 2.3): collection rules (latest-failed
exercise submissions + wrong exam answers), course→KP grouping, archive
toggle with ownership, and page rendering."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Chapter, Course, KnowledgePoint
from apps.examination.models import (
    Exam, ExamAnswer, Question, StudentExam, TrueFalseQuestion,
)
from .models import Exercise, Submission
from .wrong_book import (
    archived_keys, own_item_key, set_archived, wrong_book,
)


class WrongBookSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='错题课程', slug='wrong-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.chapter = Chapter.objects.create(
            course=self.course, title='第1章', order=1)
        self.kp = KnowledgePoint.objects.create(
            course=self.course, chapter=self.chapter, title='列表')
        self.client.force_login(self.student)

    def _exercise(self, kp, slug):
        exercise = Exercise.objects.create(
            title=slug, slug=slug, description='x', difficulty='beginner',
            solution_code='def f():\n    return 1',
            test_cases=[{'input': 'f()', 'expected': 1}])
        if kp is not None:
            exercise.knowledge_points.add(kp)
        return exercise

    def _wrong_exam_answer(self, kp, is_correct):
        exam = Exam.objects.create(
            title='错题卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course,
            created_by=self.instructor)
        question = Question.objects.create(
            exam=exam, question_type='true_false', question_text='TF?',
            points=2, order=0)
        TrueFalseQuestion.objects.create(question=question, correct_answer=True)
        question.knowledge_points.add(kp)
        attempt = StudentExam.objects.create(
            student=self.student, exam=exam, attempt_number=1,
            time_remaining_seconds=1800, is_submitted=True)
        ExamAnswer.objects.create(
            student_exam=attempt, question=question, is_correct=is_correct,
            points_awarded=2 if is_correct else 0, status='graded',
            answer_data={'selected': is_correct})
        return exam, question


class WrongBookCollectionTests(WrongBookSetup):
    def test_failed_latest_exercise_collected(self):
        exercise = self._exercise(self.kp, 'exfail')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        book = wrong_book(self.student)
        self.assertEqual(book['active_count'], 1)
        item = book['groups'][0]['kp_groups'][0]['items'][0]
        self.assertEqual(item['key'], f'ex:{exercise.id}')
        self.assertEqual(item['kind'], 'exercise')
        self.assertEqual(item['kps'], [self.kp])

    def test_later_pass_clears_exercise(self):
        exercise = self._exercise(self.kp, 'exretry')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='y', status='passed', tests_passed=1,
                                  tests_total=1)
        book = wrong_book(self.student)
        self.assertEqual(book['active_count'], 0)

    def test_wrong_exam_answer_collected_correct_not(self):
        self._wrong_exam_answer(self.kp, is_correct=False)
        self._wrong_exam_answer(self.kp, is_correct=True)
        book = wrong_book(self.student)
        self.assertEqual(book['active_count'], 1)
        item = book['groups'][0]['kp_groups'][0]['items'][0]
        self.assertEqual(item['kind'], 'exam')
        wrong_attempt = StudentExam.objects.get(answers__is_correct=False)
        self.assertEqual(item['attempt_id'], wrong_attempt.id)

    def test_unsubmitted_attempt_not_collected(self):
        exam = Exam.objects.create(
            title='未交卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course,
            created_by=self.instructor)
        question = Question.objects.create(
            exam=exam, question_type='true_false', question_text='TF?',
            points=2, order=0)
        attempt = StudentExam.objects.create(
            student=self.student, exam=exam, attempt_number=1,
            time_remaining_seconds=1800, is_submitted=False)
        ExamAnswer.objects.create(
            student_exam=attempt, question=question, is_correct=False,
            points_awarded=0, status='graded', answer_data={'selected': False})
        self.assertEqual(wrong_book(self.student)['active_count'], 0)

    def test_other_students_do_not_contaminate(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='student')
        exercise = self._exercise(self.kp, 'exother')
        Submission.objects.create(exercise=exercise, student=other,
                                  code='x', status='failed')
        self.assertEqual(wrong_book(self.student)['active_count'], 0)

    def test_unbound_kp_grouped_as_unbound(self):
        exercise = self._exercise(None, 'exfree')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        book = wrong_book(self.student)
        group = book['groups'][0]['kp_groups'][0]
        self.assertIsNone(group['kp'])

    def test_review_link_via_kp_chapter(self):
        """T46: a wrong item's KP → chapter → first published lesson."""
        from apps.learning.models import Lesson
        Lesson.objects.create(
            chapter=self.chapter, title='列表单元', status='published', order=1)
        exercise = self._exercise(self.kp, 'exreview')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        book = wrong_book(self.student)
        item = book['groups'][0]['kp_groups'][0]['items'][0]
        self.assertIsNotNone(item['review_link'])
        self.assertIn('/lessons/', item['review_link'][0])
        self.assertIn('列表单元', item['review_link'][1])

    def test_no_review_link_without_published_lesson(self):
        exercise = self._exercise(self.kp, 'exnoreview')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        item = wrong_book(self.student)['groups'][0]['kp_groups'][0]['items'][0]
        self.assertIsNone(item['review_link'])


class WrongBookArchiveTests(WrongBookSetup):
    def test_toggle_archives_and_restores(self):
        exercise = self._exercise(self.kp, 'exarc')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        key = f'ex:{exercise.id}'
        set_archived(self.student, key, archived=True)
        self.assertIn(key, archived_keys(self.student))
        book = wrong_book(self.student)
        self.assertEqual(book['active_count'], 0)
        self.assertEqual(book['archived_count'], 1)

        set_archived(self.student, key, archived=False)
        book = wrong_book(self.student)
        self.assertEqual(book['active_count'], 1)
        self.assertEqual(book['archived_count'], 0)


class WrongBookEndpointTests(WrongBookSetup):
    def test_page_renders_items_and_links(self):
        exercise = self._exercise(self.kp, 'expage')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        self._wrong_exam_answer(self.kp, is_correct=False)
        response = self.client.get(reverse('training:wrong-book'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '错题本')
        self.assertContains(response, 'expage')
        self.assertContains(response, '错题卷')
        self.assertContains(response, '列表')  # KP badge
        self.assertContains(response, '去练习')
        self.assertContains(response, reverse(
            'training:exercise-detail', args=[exercise.slug]))

    def test_toggle_endpoint_archives_own_item(self):
        exercise = self._exercise(self.kp, 'extoggle')
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='failed')
        key = f'ex:{exercise.id}'
        response = self.client.post(reverse('training:wrong-book-toggle'),
                                    {'key': key})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['archived'])
        # the endpoint saves on request.user — a fresh DB row; the local
        # instance is stale until refreshed
        self.student.refresh_from_db()
        self.assertIn(key, archived_keys(self.student))
        # toggle back
        response = self.client.post(reverse('training:wrong-book-toggle'),
                                    {'key': key})
        self.assertFalse(response.json()['archived'])
        self.student.refresh_from_db()
        self.assertNotIn(key, archived_keys(self.student))

    def test_toggle_rejects_bad_key_and_foreign_item(self):
        response = self.client.post(reverse('training:wrong-book-toggle'),
                                    {'key': 'zz:1'})
        self.assertEqual(response.status_code, 400)

        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='student')
        exercise = self._exercise(self.kp, 'exforeign')
        Submission.objects.create(exercise=exercise, student=other,
                                  code='x', status='failed')
        self.assertTrue(own_item_key(other, f'ex:{exercise.id}'))
        self.assertFalse(own_item_key(self.student, f'ex:{exercise.id}'))
        response = self.client.post(reverse('training:wrong-book-toggle'),
                                    {'key': f'ex:{exercise.id}'})
        self.assertEqual(response.status_code, 404)

    def test_anonymous_redirected(self):
        self.client.logout()
        response = self.client.get(reverse('training:wrong-book'))
        self.assertEqual(response.status_code, 302)
