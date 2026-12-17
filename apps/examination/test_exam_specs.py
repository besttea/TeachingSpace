"""Question type/points plan tests (user request 2026-12-02): exams declare
题型与分值, generation follows the plan exactly — planner skipped, points
server-forced; empty plan keeps auto distribution."""

import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.examination.models import Exam
from apps.examination.tasks import generate_exam_questions_task


class SpecsSetup(TestCase):
    def setUp(self):
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.exam = Exam.objects.create(
            title='配置卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor)
        self.client.force_login(self.instructor)

    def _generate(self, specs=None):
        with mock.patch('apps.ai_agents.skills.ExamSkill') as skill_cls:
            skill_cls.return_value.run.return_value = {
                'questions': [], 'code_validated': '0/0',
                'duplicates_skipped': 0,
            }
            generate_exam_questions_task.delay(
                self.exam.id, count=30, question_specs=specs)
            return skill_cls.return_value.run.call_args.kwargs

    def _post_generate(self, specs):
        with mock.patch('apps.ai_agents.ai_config.is_configured',
                        return_value=True):
            return self.client.post(
                reverse('examination:exam-ai-generate', args=[self.exam.id]),
                data=json.dumps({'count': 20, 'difficulty': 'intermediate',
                                 'knowledge_point_ids': [],
                                 'question_specs': specs}),
                content_type='application/json')


class SkillSpecModeTests(SpecsSetup):
    # 一个最小有效题目：worker 空响应会触发重试（exam_skill 2026-12-17），
    # 这里的断言只关心规划/点数/调用次数，所以让每次调用都直接返回有效题。
    _VALID_Q = {'type': 'multiple_choice', 'text': 'Q', 'points': 4,
                'options': {'A': '1', 'B': '2'}, 'correct_answer': 'A'}

    def test_spec_mode_skips_planner_and_forces_points(self):
        from apps.ai_agents.skills import ExamSkill
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        return_value=dict(self._VALID_Q)) as call:
            ExamSkill().run(
                '列表', 'intermediate', 30,
                question_specs=[
                    {'type': 'multiple_choice', 'count': 2, 'points': 4},
                    {'type': 'true_false', 'count': 1, 'points': 2},
                ])
        # planner never called: every harness call is a worker question call
        prompts = [c.args[0] if c.args else c.kwargs.get('prompt', '')
                   for c in call.call_args_list]
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all('Create ONE' in p for p in prompts))
        points_line = [p for p in prompts if 'exactly 4 points' in p]
        self.assertEqual(len(points_line), 2)

    def test_spec_normalization_drops_invalid_rows(self):
        from apps.ai_agents.skills import ExamSkill
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        return_value=dict(self._VALID_Q)) as call:
            ExamSkill().run(
                '列表', 'intermediate', 30,
                question_specs=[
                    {'type': 'unknown', 'count': 5, 'points': 10},
                    {'type': 'code', 'count': 0, 'points': 5},
                    {'type': 'essay', 'count': 1, 'points': 999},
                    {'type': 'true_false', 'count': 2, 'points': 3},
                ])
        # only the valid true_false row survives → 2 worker calls
        self.assertEqual(len(call.call_args_list), 2)

    def test_empty_specs_keep_planner(self):
        from apps.ai_agents.skills import ExamSkill
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        return_value={'types': ['true_false']}) as call:
            ExamSkill().run('列表', 'intermediate', 1, question_specs=[])
        prompts = [c.args[0] if c.args else c.kwargs.get('prompt', '')
                   for c in call.call_args_list]
        self.assertTrue(any('type distribution' in p or 'types' in p
                            for p in prompts))


class SpecsPersistenceTests(SpecsSetup):
    def test_task_persists_specs_and_passes_them(self):
        specs = [{'type': 'code', 'count': 2, 'points': 10}]
        kwargs = self._generate(specs=specs)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.question_specs, specs)
        self.assertEqual(kwargs['question_specs'], specs)

    def test_task_uses_stored_specs_when_none_passed(self):
        self.exam.question_specs = [{'type': 'essay', 'count': 3, 'points': 6}]
        self.exam.save()
        kwargs = self._generate(specs=None)
        self.assertEqual(kwargs['question_specs'],
                         [{'type': 'essay', 'count': 3, 'points': 6}])

    def test_generate_endpoint_normalizes_and_persists(self):
        with mock.patch('apps.ai_agents.skills.ExamSkill') as skill_cls:
            skill_cls.return_value.run.return_value = {
                'questions': [], 'code_validated': '0/0',
                'duplicates_skipped': 0,
            }
            response = self._post_generate([
                {'type': 'multiple_choice', 'count': 5, 'points': 4},
                {'type': 'bogus', 'count': 3, 'points': 9},
                {'type': 'true_false', 'count': 0, 'points': 2},
            ])
        self.assertEqual(response.status_code, 200, response.content)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.question_specs,
                         [{'type': 'multiple_choice', 'count': 5, 'points': 4}])

    def test_generate_endpoint_empty_specs_allowed(self):
        with mock.patch('apps.ai_agents.skills.ExamSkill') as skill_cls:
            skill_cls.return_value.run.return_value = {
                'questions': [], 'code_validated': '0/0',
                'duplicates_skipped': 0,
            }
            response = self._post_generate([])
        self.assertEqual(response.status_code, 200, response.content)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.question_specs, [])


class SpecsFormTests(SpecsSetup):
    def test_create_form_saves_specs(self):
        response = self.client.post(reverse('examination:exam-create'), {
            'title': '表单配置卷', 'description': 'x',
            'duration_minutes': '30', 'passing_score': '60',
            'max_attempts': '3',
            'spec_count_multiple_choice': '8',
            'spec_points_multiple_choice': '4',
            'spec_count_code': '2',
            'spec_points_code': '10',
            'spec_count_true_false': '0',   # 该题型不生成
            'spec_points_true_false': '2',
            'spec_count_essay': 'x',        # 非法值被跳过
            'spec_points_essay': '6',
        })
        self.assertRedirects(response, reverse('examination:exam-manage'))
        exam = Exam.objects.get(title='表单配置卷')
        self.assertEqual(exam.question_specs, [
            {'type': 'multiple_choice', 'count': 8, 'points': 4},
            {'type': 'code', 'count': 2, 'points': 10},
        ])

    def test_edit_form_updates_specs_and_prefills(self):
        self.exam.question_specs = [
            {'type': 'true_false', 'count': 5, 'points': 2}]
        self.exam.save()
        response = self.client.get(reverse(
            'examination:exam-edit', args=[self.exam.id]))
        self.assertContains(response, '题型与分值配置')
        self.assertContains(response, 'value="5"')
        response = self.client.post(
            reverse('examination:exam-edit', args=[self.exam.id]), {
                'title': '配置卷', 'description': 'x',
                'duration_minutes': '30', 'passing_score': '60',
                'max_attempts': '3',
                'spec_count_multiple_choice': '10',
                'spec_points_multiple_choice': '3',
            })
        self.assertRedirects(response, reverse('examination:exam-manage'))
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.question_specs,
                         [{'type': 'multiple_choice', 'count': 10, 'points': 3}])

    def test_manage_page_dialog_prefill(self):
        self.exam.question_specs = [
            {'type': 'code', 'count': 3, 'points': 15}]
        self.exam.save()
        response = self.client.get(reverse('examination:exam-manage'))
        content = response.content.decode()
        self.assertIn('aiGenerateFlow', content)
        # specs JSON embedded for the dialog prefill — Django escapes quotes
        # inside the onclick attribute (&quot;)
        self.assertIn('&quot;type&quot;: &quot;code&quot;', content)
