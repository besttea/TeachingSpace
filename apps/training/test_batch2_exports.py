"""批次② tests (申报书): 班级学情 CSV 导出 (F1) + 脱敏实验数据命令 (G1)."""

import os
import tempfile

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import (
    Chapter, Course, Enrollment, KnowledgePoint,
)
from apps.training.models import Exercise, Submission


class F1CsvExportTests(TestCase):
    def setUp(self):
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='导出课', slug='csv-course',
            instructor=self.instructor, difficulty_level='beginner')
        chapter = Chapter.objects.create(
            course=self.course, title='第1章', order=1)
        self.kp = KnowledgePoint.objects.create(
            course=self.course, chapter=chapter, title='变量')
        Enrollment.objects.create(student=self.student, course=self.course)
        exercise = Exercise.objects.create(
            title='ex', slug='ex', description='x', difficulty='beginner',
            course=self.course, solution_code='pass',
            test_cases=[{'input': '1', 'expected': 1}])
        exercise.knowledge_points.add(self.kp)
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='passed', tests_passed=1,
                                  tests_total=1)

    def _csv_url(self):
        return reverse('learning:instructor-class-mastery-csv',
                       args=[self.course.slug])

    def test_instructor_downloads_csv(self):
        self.client.force_login(self.instructor)
        response = self.client.get(self._csv_url())
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8-sig')
        self.assertIn('student', content)
        self.assertIn('变量', content)          # KP column
        self.assertIn('100', content)           # 掌握率
        self.assertIn('1', content)             # 练习通过

    def test_student_forbidden(self):
        self.client.force_login(self.student)
        response = self.client.get(self._csv_url())
        self.assertEqual(response.status_code, 403)

    def test_foreign_instructor_forbidden(self):
        intruder = User.objects.create_user(
            username='intruder', email='i@example.com',
            password='StrongPass123!', user_type='instructor')
        self.client.force_login(intruder)
        response = self.client.get(self._csv_url())
        self.assertEqual(response.status_code, 403)

    def test_manage_page_has_export_button(self):
        self.client.force_login(self.instructor)
        response = self.client.get(reverse(
            'learning:instructor-course-manage', args=[self.course.slug]))
        self.assertContains(response, '导出 CSV')


class G1ExportCommandTests(TestCase):
    def setUp(self):
        self.student = User.objects.create_user(
            username='paper_student', email='ps@example.com',
            password='StrongPass123!', user_type='student')
        instructor = User.objects.create_user(
            username='paper_teacher', email='pt@example.com',
            password='StrongPass123!', user_type='instructor')
        course = Course.objects.create(
            title='论文课', slug='paper-course',
            instructor=instructor, difficulty_level='beginner')
        Enrollment.objects.create(student=self.student, course=course)
        exercise = Exercise.objects.create(
            title='pex', slug='pex', description='x', difficulty='beginner',
            course=course, solution_code='pass',
            test_cases=[{'input': '1', 'expected': 1}])
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='passed', tests_passed=1,
                                  tests_total=1)
        self.out_dir = tempfile.mkdtemp()

    def test_export_anonymized_by_default(self):
        call_command('export_teaching_data', output=self.out_dir,
                     verbosity=0)
        students_csv = os.path.join(self.out_dir, 'students.csv')
        self.assertTrue(os.path.exists(students_csv))
        content = open(students_csv, encoding='utf-8-sig').read()
        self.assertNotIn('paper_student', content)   # 脱敏
        self.assertEqual(len(content.splitlines()), 2)  # 表头 + 1 行
        submissions_csv = os.path.join(self.out_dir, 'submissions.csv')
        self.assertNotIn('paper_student',
                         open(submissions_csv, encoding='utf-8-sig').read())

    def test_export_keeps_usernames_when_requested(self):
        call_command('export_teaching_data', output=self.out_dir,
                     no_anonymize=True, verbosity=0)
        content = open(os.path.join(self.out_dir, 'students.csv'),
                       encoding='utf-8-sig').read()
        self.assertIn('paper_student', content)

    def test_instructors_not_in_student_rows(self):
        call_command('export_teaching_data', output=self.out_dir,
                     verbosity=0)
        content = open(os.path.join(self.out_dir, 'students.csv'),
                       encoding='utf-8-sig').read()
        # 教师不进入学生聚合行（表头 + 1 行学生）
        self.assertEqual(len(content.splitlines()), 2)
