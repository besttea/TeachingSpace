"""Regression tests for P0-4 (registration privilege escalation) and
P0-5 (login open redirect)."""

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .models import User, StudentProfile


class RegistrationSecurityTests(TestCase):
    def test_user_type_cannot_be_self_assigned(self):
        """POSTing user_type=admin/instructor must still create a student."""
        for spoofed in ('admin', 'instructor', 'superuser'):
            response = self.client.post(reverse('accounts:register'), {
                'username': f'user_{spoofed}',
                'email': f'{spoofed}@example.com',
                'password': 'StrongPass123!',
                'password_confirm': 'StrongPass123!',
                'user_type': spoofed,
            })
            self.assertEqual(response.status_code, 302)  # success → redirect
            user = User.objects.get(username=f'user_{spoofed}')
            self.assertEqual(user.user_type, 'student')
            self.assertFalse(user.is_staff)
            self.assertFalse(user.is_superuser)
            self.assertTrue(StudentProfile.objects.filter(user=user).exists())
            # registration logs the user in — log out before the next case
            self.client.logout()

    def test_weak_password_rejected(self):
        response = self.client.post(reverse('accounts:register'), {
            'username': 'weakuser',
            'email': 'weak@example.com',
            'password': '123',
            'password_confirm': '123',
        })
        self.assertEqual(response.status_code, 200)  # re-renders form
        self.assertFalse(User.objects.filter(username='weakuser').exists())


class LoginOpenRedirectTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='victim', email='v@example.com', password='StrongPass123!')

    def test_external_next_is_ignored(self):
        response = self.client.post(
            reverse('accounts:login') + '?next=https://evil.example.com/phish',
            {'username': 'victim', 'password': 'StrongPass123!'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('evil.example.com', response['Location'])

    def test_relative_next_is_honored(self):
        response = self.client.post(
            reverse('accounts:login') + '?next=/learning/courses/',
            {'username': 'victim', 'password': 'StrongPass123!'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/learning/courses/')


class LoginRateLimitTests(TestCase):
    """T4: brute-force protection — lock after LOGIN_MAX_ATTEMPTS failures."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='ratelimited', email='rl@example.com',
            password='StrongPass123!')

    def _post_login(self, password):
        return self.client.post(reverse('accounts:login'),
                                {'username': 'ratelimited', 'password': password})

    def test_locked_after_repeated_failures(self):
        from django.core.cache import cache
        cache.clear()
        for _ in range(5):
            response = self._post_login('wrong-password')
            self.assertEqual(response.status_code, 200)
        # 6th attempt is blocked even with the CORRECT password
        response = self._post_login('StrongPass123!')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '尝试次数过多')

    def test_success_resets_counter(self):
        from django.core.cache import cache
        cache.clear()
        for _ in range(4):
            self._post_login('wrong-password')
        # correct password succeeds and resets the failure window
        response = self._post_login('StrongPass123!')
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        for _ in range(5):
            response = self._post_login('wrong-password')
        # still 4 more failures before lockout (counter was reset)
        self.assertNotContains(response, '尝试次数过多')

    def test_db_override_tunes_login_limit(self):
        """评审 P0-1：登录限流接入 rate 注册表，设置页可覆盖。"""
        from django.core.cache import cache
        from apps.core.settings_db import set_platform_setting
        from apps.core.rate_limit import ENDPOINT_DEFAULTS
        cache.clear()
        self.assertEqual(ENDPOINT_DEFAULTS['login_attempt'], (5, 900))
        set_platform_setting('rate:login_attempt',
                             {'limit': 2, 'window_seconds': 300})
        for _ in range(2):
            self._post_login('wrong-password')
        response = self._post_login('StrongPass123!')
        self.assertContains(response, '尝试次数过多')
        self.assertContains(response, '5 分钟')  # 生效窗口取自覆盖值
        cache.clear()


class RateLimitDecoratorTests(SimpleTestCase):
    """T5: per-user rate limiting (cache-backed window)."""

    def test_blocks_after_limit(self):
        from django.core.cache import cache
        from django.test import RequestFactory
        from django.http import JsonResponse
        from apps.core.rate_limit import rate_limit

        cache.clear()

        @rate_limit('test_limit', limit=3, window_seconds=60)
        def view(request):
            return JsonResponse({'ok': True})

        factory = RequestFactory()
        request = factory.post('/x')
        request.user = type('U', (), {'id': 99, 'is_authenticated': True})()

        for _ in range(3):
            self.assertEqual(view(request).status_code, 200)
        self.assertEqual(view(request).status_code, 429)

    def test_counts_per_user(self):
        from django.core.cache import cache
        from django.test import RequestFactory
        from django.http import JsonResponse
        from apps.core.rate_limit import rate_limit

        cache.clear()

        @rate_limit('test_limit2', limit=1, window_seconds=60)
        def view(request):
            return JsonResponse({'ok': True})

        factory = RequestFactory()
        r1 = factory.post('/x')
        r1.user = type('U', (), {'id': 1, 'is_authenticated': True})()
        r2 = factory.post('/x')
        r2.user = type('U', (), {'id': 2, 'is_authenticated': True})()
        self.assertEqual(view(r1).status_code, 200)
        self.assertEqual(view(r2).status_code, 200)  # different user, unaffected


class DashboardActivityTests(TestCase):
    """C: 90-day learning calendar data on the student dashboard."""

    def setUp(self):
        self.student = User.objects.create_user(
            username='cal_student', email='cls@example.com',
            password='StrongPass123!', user_type='student')
        StudentProfile.objects.create(user=self.student)

    def test_activity_includes_actions(self):
        from apps.learning.models import Course, Enrollment
        from apps.training.models import Exercise, Submission
        from apps.examination.models import Exam, StudentExam

        instructor = User.objects.create_user(
            username='cal_teacher', email='clt@example.com',
            password='StrongPass123!', user_type='instructor')
        course = Course.objects.create(
            title='CAL', description='x', instructor=instructor, is_published=True)
        Enrollment.objects.create(student=self.student, course=course)
        exercise = Exercise.objects.create(
            title='E', description='d', solution_code='x',
            test_cases=[{'input': 'f()', 'expected': 1}])
        Submission.objects.create(exercise=exercise, student=self.student, code='x')
        exam = Exam.objects.create(
            title='X', description='x', duration_minutes=10,
            passing_score=60, max_attempts=1, is_published=True,
            created_by=instructor)
        StudentExam.objects.create(
            student=self.student, exam=exam, attempt_number=1,
            time_remaining_seconds=600, score=100, is_submitted=True)

        self.client.force_login(self.student)
        response = self.client.get(reverse('accounts:dashboard'))
        self.assertEqual(response.status_code, 200)
        # today's square carries a title with the count (at least 2 actions)
        self.assertContains(response, '学习日历')
        content = response.content.decode()
        self.assertIn('次活动', content)


class NotificationTests(TestCase):
    """OPTIMIZATION_PLAN T40: in-app notifications — helper, list page,
    mark-read flow, cross-user isolation."""

    def setUp(self):
        self.teacher = User.objects.create_user(
            username='notif_teacher', email='nt@example.com',
            password='StrongPass123!', user_type='instructor')
        self.other = User.objects.create_user(
            username='notif_other', email='no@example.com',
            password='StrongPass123!', user_type='instructor')

    def test_notify_creates_and_truncates(self):
        from apps.core.notifications import notify, notify_task
        n = notify(self.teacher, 'x' * 400, link='/some/where')
        self.assertEqual(self.teacher.notifications.count(), 1)
        self.assertEqual(len(n.message), 300)
        self.assertEqual(n.link, '/some/where')
        self.assertFalse(n.is_read)
        self.assertEqual(n.ntype, 'generation')
        # None recipient is a no-op, never a raise
        self.assertIsNone(notify_task(None, 'no recipient'))
        self.assertEqual(self.teacher.notifications.count(), 1)

    def test_list_page_shows_only_own(self):
        from apps.core.notifications import notify
        notify(self.teacher, '教师的消息')
        notify(self.other, '别人的消息')
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('accounts:notifications'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '教师的消息')
        self.assertNotContains(response, '别人的消息')

    def test_mark_read_clears_own_only(self):
        from apps.core.notifications import notify
        notify(self.teacher, 'A')
        notify(self.teacher, 'B')
        notify(self.other, 'C')
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse('accounts:notifications-mark-read'))
        self.assertRedirects(response, reverse('accounts:notifications'))
        self.assertEqual(
            self.teacher.notifications.filter(is_read=False).count(), 0)
        # the other user's notification is untouched
        self.assertEqual(
            self.other.notifications.filter(is_read=False).count(), 1)

    def test_anonymous_redirected(self):
        response = self.client.get(reverse('accounts:notifications'))
        self.assertEqual(response.status_code, 302)

    def test_unread_context_processor(self):
        from apps.accounts.context_processors import unread_notifications
        from apps.core.notifications import notify
        notify(self.teacher, 'A')
        notify(self.teacher, 'B')

        class _Req:
            pass
        req = _Req()
        req.user = self.teacher
        self.assertEqual(unread_notifications(req)['unread_notifications'], 2)
        req.user = self.other
        self.assertEqual(unread_notifications(req)['unread_notifications'], 0)

        anon = _Req()
        anon.user = None
        self.assertEqual(unread_notifications(anon)['unread_notifications'], 0)

    def test_bell_badge_renders_on_page(self):
        from apps.core.notifications import notify
        notify(self.teacher, '铃声测试')
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('accounts:dashboard'))
        content = response.content.decode()
        # bell link always present for authenticated users…
        self.assertIn(reverse('accounts:notifications'), content)
        # …and the unread badge shows when notifications are pending
        self.assertIn('rounded-pill bg-danger', content)
        self.assertRegex(content, r'>\s*1\s*</span>')
