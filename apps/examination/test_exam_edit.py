"""Exam metadata editing tests (user-reported: generated drafts had no way
to be modified — questions were editable but the exam itself was not)."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Course
from apps.examination.models import Exam


class ExamEditSetup(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course_a = Course.objects.create(
            title='课程A', slug='edit-course-a',
            instructor=self.instructor, difficulty_level='beginner')
        self.course_b = Course.objects.create(
            title='课程B', slug='edit-course-b',
            instructor=self.instructor, difficulty_level='beginner')
        self.exam = Exam.objects.create(
            title='草稿卷', description='原说明', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course_a,
            created_by=self.instructor, is_published=False,
            show_results_immediately=True, randomize_questions=True)
        self.client.force_login(self.instructor)

    def _edit_url(self):
        return reverse('examination:exam-edit', args=[self.exam.id])

    def _post(self, **overrides):
        data = {
            'title': '改后的卷',
            'description': '新说明',
            'duration_minutes': '45',
            'passing_score': '70',
            'max_attempts': '5',
            'course_id': self.course_b.id,
            'show_results_immediately': 'off',
            'randomize_questions': 'off',
        }
        data.update(overrides)
        return self.client.post(self._edit_url(), data)


class ExamEditTests(ExamEditSetup):
    def test_get_prefills_form(self):
        response = self.client.get(self._edit_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '编辑考试')
        self.assertContains(response, '草稿卷')
        self.assertContains(response, '保存修改')

    def test_post_updates_all_fields(self):
        response = self._post()
        self.assertRedirects(response, reverse('examination:exam-manage'))
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.title, '改后的卷')
        self.assertEqual(self.exam.description, '新说明')
        self.assertEqual(self.exam.duration_minutes, 45)
        self.assertEqual(self.exam.passing_score, 70)
        self.assertEqual(self.exam.max_attempts, 5)
        self.assertEqual(self.exam.course_id, self.course_b.id)
        self.assertFalse(self.exam.show_results_immediately)
        self.assertFalse(self.exam.randomize_questions)

    def test_published_exam_cannot_be_edited(self):
        self.exam.is_published = True
        self.exam.save()
        response = self._post()
        self.assertRedirects(response, reverse('examination:exam-manage'))
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.title, '草稿卷')  # untouched

    def test_invalid_ranges_rejected(self):
        response = self._post(duration_minutes='0', passing_score='101',
                              max_attempts='99')
        self.assertRedirects(response, self._edit_url())
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.duration_minutes, 30)  # untouched

    def test_foreign_instructor_forbidden(self):
        intruder = User.objects.create_user(
            username='intruder', email='i@example.com',
            password='StrongPass123!', user_type='instructor')
        self.client.force_login(intruder)
        response = self.client.get(self._edit_url())
        self.assertEqual(response.status_code, 403)

    def test_student_forbidden(self):
        student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(student)
        response = self.client.get(self._edit_url())
        self.assertEqual(response.status_code, 403)

    def test_manage_page_shows_edit_button_for_drafts(self):
        response = self.client.get(reverse('examination:exam-manage'))
        self.assertContains(response, f'/examination/manage/{self.exam.id}/edit/')

    def test_manage_page_hides_edit_for_published(self):
        self.exam.is_published = True
        self.exam.save()
        response = self.client.get(reverse('examination:exam-manage'))
        self.assertNotContains(
            response, f'/examination/manage/{self.exam.id}/edit/')
