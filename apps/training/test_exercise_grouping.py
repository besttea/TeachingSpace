"""Exercise-list course grouping tests (user feedback: 练习也应该分课程)."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Course
from .models import Exercise


_counter = {'n': 0}


def _exercise(title, course=None, difficulty='beginner'):
    _counter['n'] += 1
    return Exercise.objects.create(
        title=title, slug=f'ex-{_counter["n"]}', description='x',
        difficulty=difficulty, course=course,
        solution_code='pass', test_cases=[{'input': '1', 'expected': 1}])


class ExerciseCourseGroupingTests(TestCase):
    def setUp(self):
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course_a = Course.objects.create(
            title='课程A', slug='course-a', instructor=self.student,
            difficulty_level='beginner', is_published=True)
        self.course_b = Course.objects.create(
            title='课程B', slug='course-b', instructor=self.student,
            difficulty_level='beginner', is_published=True)
        self.client.force_login(self.student)

    def test_group_orders_courses_first_unlinked_last(self):
        _exercise('A卷练习', course=self.course_a)
        _exercise('无课练习', course=None)
        _exercise('B卷练习', course=self.course_b)
        response = self.client.get(
            reverse('training:exercise-list'), {'group': '1'})
        self.assertTrue(response.context['group_by_course'])
        courses = [e.course_id for e in response.context['exercises']]
        self.assertIsNone(courses[-1])  # unlinked group last
        self.assertIn(self.course_a.id, courses[:2])

    def test_group_keeps_difficulty_progression_inside_group(self):
        _exercise('A-中级', course=self.course_a, difficulty='intermediate')
        _exercise('A-初级', course=self.course_a, difficulty='beginner')
        _exercise('B-初级', course=self.course_b, difficulty='beginner')
        response = self.client.get(
            reverse('training:exercise-list'), {'group': '1'})
        difficulties = [(e.course_id, e.difficulty)
                        for e in response.context['exercises']]
        # within course A: beginner before intermediate
        self.assertLess(
            difficulties.index((self.course_a.id, 'beginner')),
            difficulties.index((self.course_a.id, 'intermediate')))

    def test_group_headers_rendered(self):
        _exercise('A卷练习', course=self.course_a)
        _exercise('无课练习', course=None)
        response = self.client.get(
            reverse('training:exercise-list'), {'group': '1'})
        self.assertContains(response, '课程A')
        self.assertContains(response, '未关联课程')

    def test_course_filter_and_dropdown(self):
        _exercise('A卷练习', course=self.course_a)
        _exercise('B卷练习', course=self.course_b)
        # dropdown lists only courses with exercises
        response = self.client.get(reverse('training:exercise-list'))
        self.assertEqual(
            [c.title for c in response.context['filter_courses']],
            ['课程A', '课程B'])
        # filter narrows the list
        response = self.client.get(
            reverse('training:exercise-list'), {'course': self.course_a.id})
        self.assertEqual(
            [e.title for e in response.context['exercises']], ['A卷练习'])

    def test_empty_course_no_exercises_not_in_dropdown(self):
        Course.objects.create(
            title='空课程', slug='empty-course', instructor=self.student,
            difficulty_level='beginner', is_published=True)
        _exercise('A卷练习', course=self.course_a)
        response = self.client.get(reverse('training:exercise-list'))
        self.assertEqual(
            [c.title for c in response.context['filter_courses']], ['课程A'])
