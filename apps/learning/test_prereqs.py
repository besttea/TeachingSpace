"""Knowledge-point prerequisite tests (plan v3 1.3): cycle guard, AI
suggestion skill/task (suggest-only), confirmed apply endpoint, manual
edit integration, and the student learning-path context."""

import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from .models import Chapter, Course, Enrollment, KnowledgePoint, prereq_would_cycle
from .tasks import prereq_status, suggest_prereqs_task


class PrereqSetup(TestCase):
    def setUp(self):
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='前置课程', slug='prereq-course',
            instructor=self.instructor, difficulty_level='beginner',
            is_published=True)
        Chapter.objects.create(course=self.course, title='第1章', order=1)
        self.kp_a = KnowledgePoint.objects.create(
            course=self.course, title='变量', order=1)
        self.kp_b = KnowledgePoint.objects.create(
            course=self.course, title='循环', order=2)
        self.kp_c = KnowledgePoint.objects.create(
            course=self.course, title='列表', order=3)

    def _manage(self):
        self.client.force_login(self.instructor)

    def _enroll(self):
        Enrollment.objects.create(student=self.student, course=self.course)


class CycleGuardTests(PrereqSetup):
    def test_self_edge_is_a_cycle(self):
        self.assertTrue(prereq_would_cycle(self.kp_a.id, self.kp_a.id))

    def test_acyclic_edge_allowed(self):
        self.assertFalse(prereq_would_cycle(self.kp_b.id, self.kp_a.id))

    def test_transitive_cycle_detected(self):
        # A ← B ← C exists; adding A ← C (A depends on C) closes the loop
        self.kp_b.prerequisites.add(self.kp_a)
        self.kp_c.prerequisites.add(self.kp_b)
        self.assertTrue(prereq_would_cycle(self.kp_a.id, self.kp_c.id))
        # the reverse is fine (C depends on A transitively already)
        self.assertFalse(prereq_would_cycle(self.kp_c.id, self.kp_a.id))


class PrereqSkillTests(PrereqSetup):
    KPS = [
        {'id': 1, 'title': '变量', 'description': 'd1', 'chapter_title': '第1章'},
        {'id': 2, 'title': '循环', 'description': 'd2', 'chapter_title': '第1章'},
        {'id': 3, 'title': '列表', 'description': 'd3', 'chapter_title': '第2章'},
    ]

    def test_valid_pairs_filtered_and_deduped(self):
        from apps.ai_agents.skills import PrereqSkill
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        return_value={'pairs': [
                            {'after': 2, 'before': 1},
                            {'after': 3, 'before': 2},
                            {'after': 99, 'before': 1},   # unknown id
                            {'after': 3, 'before': 3},    # self
                            {'after': 2, 'before': 1},    # duplicate
                            {'after': 1, 'before': 2},    # reverse of kept pair
                        ]}):
            pairs = PrereqSkill().run(self.KPS)['pairs']
        self.assertEqual(pairs, [[2, 1], [3, 2]])

    def test_garbage_response_yields_empty(self):
        from apps.ai_agents.skills import PrereqSkill
        for bad in ('not json', {'pairs': 'x'}, {'pairs': [{'after': 'a'}]}):
            with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                            return_value=bad):
                self.assertEqual(PrereqSkill().run(self.KPS)['pairs'], [])

    def test_harness_failure_never_raises(self):
        from apps.ai_agents.skills import PrereqSkill
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        side_effect=RuntimeError('boom')):
            self.assertEqual(PrereqSkill().run(self.KPS)['pairs'], [])


class PrereqTaskTests(PrereqSetup):
    def test_task_suggests_but_does_not_apply(self):
        with mock.patch('apps.ai_agents.skills.PrereqSkill') as skill_cls:
            skill_cls.return_value.run.return_value = {
                'pairs': [[self.kp_b.id, self.kp_a.id],
                          [self.kp_c.id, self.kp_b.id]]}
            suggest_prereqs_task.delay(self.course.id)
        status = prereq_status(self.course.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(len(status['pairs']), 2)
        self.assertEqual(status['pairs'][0]['before_title'], '变量')
        # suggest-only invariant: nothing written to the M2M
        self.assertEqual(self.kp_b.prerequisites.count(), 0)

    def test_task_failure_publishes_error_and_notifies(self):
        from apps.accounts.models import Notification
        with mock.patch('apps.ai_agents.skills.PrereqSkill') as skill_cls:
            skill_cls.return_value.run.side_effect = RuntimeError('boom')
            suggest_prereqs_task.delay(self.course.id)
        self.assertEqual(prereq_status(self.course.id)['status'], 'error')
        notes = Notification.objects.filter(user=self.instructor)
        self.assertIn('失败', notes.values_list('message', flat=True).first() or '')


class PrereqEndpointTests(PrereqSetup):
    def test_suggest_requires_manager(self):
        self.client.force_login(self.student)
        response = self.client.post(reverse(
            'learning:course-prereq-suggest', args=[self.course.id]))
        self.assertEqual(response.status_code, 403)

    def test_suggest_unconfigured_rejected(self):
        self._manage()
        with mock.patch('apps.ai_agents.ai_config.is_configured',
                        return_value=False):
            response = self.client.post(reverse(
                'learning:course-prereq-suggest', args=[self.course.id]))
        self.assertEqual(response.status_code, 400)

    def test_apply_success_adds_edge(self):
        self._manage()
        response = self.client.post(
            reverse('learning:course-prereq-apply', args=[self.course.id]),
            data=json.dumps({'kp_id': self.kp_b.id,
                             'prereq_id': self.kp_a.id}),
            content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.assertTrue(self.kp_b.prerequisites.filter(id=self.kp_a.id).exists())

    def test_apply_rejects_foreign_course_kp(self):
        other_course = Course.objects.create(
            title='别的课', slug='other-course',
            instructor=self.instructor, difficulty_level='beginner')
        foreign = KnowledgePoint.objects.create(
            course=other_course, title='外来知识点')
        self._manage()
        response = self.client.post(
            reverse('learning:course-prereq-apply', args=[self.course.id]),
            data=json.dumps({'kp_id': self.kp_b.id,
                             'prereq_id': foreign.id}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_apply_rejects_cycle(self):
        self.kp_b.prerequisites.add(self.kp_a)
        self._manage()
        # A depends on B would close A ← B loop
        response = self.client.post(
            reverse('learning:course-prereq-apply', args=[self.course.id]),
            data=json.dumps({'kp_id': self.kp_a.id,
                             'prereq_id': self.kp_b.id}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('循环', response.json()['error'])
        self.assertEqual(self.kp_a.prerequisites.count(), 0)

    def test_apply_rejects_foreign_manager(self):
        intruder = User.objects.create_user(
            username='intruder', email='i@example.com',
            password='StrongPass123!', user_type='instructor')
        self.client.force_login(intruder)
        response = self.client.post(
            reverse('learning:course-prereq-apply', args=[self.course.id]),
            data=json.dumps({'kp_id': self.kp_b.id,
                             'prereq_id': self.kp_a.id}),
            content_type='application/json')
        self.assertEqual(response.status_code, 403)

    def test_kp_update_sets_valid_prereqs_only(self):
        self.kp_c.prerequisites.add(self.kp_b)  # C depends on B
        self._manage()
        # ask: B depends on {A (valid), B (self), C (cycle: C→B already)}
        response = self.client.post(
            reverse('learning:kp-update', args=[self.kp_b.id]),
            data=json.dumps({'title': '循环',
                             'prerequisite_ids': [self.kp_a.id, self.kp_b.id,
                                                  self.kp_c.id]}),
            content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.kp_b.prerequisites.filter(id=self.kp_a.id).exists())
        self.assertFalse(self.kp_b.prerequisites.filter(id=self.kp_b.id).exists())
        self.assertFalse(self.kp_b.prerequisites.filter(id=self.kp_c.id).exists())


class StudentPathTests(PrereqSetup):
    def test_path_shown_to_enrolled_student_with_states(self):
        from apps.training.models import Exercise, Submission
        self.kp_b.prerequisites.add(self.kp_a)
        exercise = Exercise.objects.create(
            title='ex', slug='ex', description='x', difficulty='beginner',
            solution_code='def f():\n    return 1',
            test_cases=[{'input': 'f()', 'expected': 1}])
        exercise.knowledge_points.add(self.kp_a)
        Submission.objects.create(exercise=exercise, student=self.student,
                                  code='x', status='passed', tests_passed=1,
                                  tests_total=1)
        self._enroll()
        self.client.force_login(self.student)
        response = self.client.get(reverse(
            'learning:course-detail', args=[self.course.slug]))
        self.assertEqual(response.status_code, 200)
        rows = {r['kp'].id: r for r in response.context['kp_path']}
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[self.kp_a.id]['state'], '已掌握')
        self.assertEqual(rows[self.kp_b.id]['state'], '未开始')
        # B's prerequisite A is mastered → not blocked
        self.assertFalse(rows[self.kp_b.id]['blocked'])
        self.assertContains(response, '知识点学习路径')

    def test_unmet_prereq_blocks(self):
        self.kp_b.prerequisites.add(self.kp_a)
        self._enroll()
        self.client.force_login(self.student)
        response = self.client.get(reverse(
            'learning:course-detail', args=[self.course.slug]))
        rows = {r['kp'].id: r for r in response.context['kp_path']}
        self.assertTrue(rows[self.kp_b.id]['blocked'])
        self.assertEqual(rows[self.kp_b.id]['unmet'], [self.kp_a])

    def test_path_hidden_for_non_enrolled(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse(
            'learning:course-detail', args=[self.course.slug]))
        self.assertNotIn('kp_path', response.context)
