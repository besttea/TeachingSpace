"""v4 Phase 3 tests: bank-first generation (candidate material injection)
and the course-scoped fingerprint dedup backstop."""

from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from apps.accounts.models import User
from apps.learning.models import Course, KnowledgePoint
from apps.examination.models import (
    Exam, Question, TrueFalseQuestion,
)
from apps.examination.question_bank import (
    bank_candidate_text, fingerprint_exists_in_course,
)
from apps.examination.tasks import (
    exam_gen_status, generate_exam_questions_task,
)


class Phase3Setup(TestCase):
    def setUp(self):
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='三阶段课程', slug='phase3-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.kp = KnowledgePoint.objects.create(
            course=self.course, title='列表')
        self.exam = Exam.objects.create(
            title='三阶段卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, created_by=self.instructor,
            course=self.course)


class BankCandidateTests(Phase3Setup):
    def _bank_question(self, text, quality=80):
        question = Question.objects.create(
            exam=None, question_type='true_false', question_text=text,
            points=2, order=0, difficulty='easy',
            quality_score=quality, quality_verdict='良')
        TrueFalseQuestion.objects.create(
            question=question, correct_answer=True)
        question.knowledge_points.add(self.kp)
        return question

    def test_candidates_grounded_in_kp_and_quality(self):
        self._bank_question('列表推导式测试', quality=85)
        self._bank_question('低质量的题', quality=40)
        text = bank_candidate_text(
            kp_ids=[self.kp.id], course=self.course.id, min_quality=60)
        self.assertIn('列表推导式测试', text)
        self.assertNotIn('低质量的题', text)
        # no bank rows → empty material (never an error)
        self.assertEqual(bank_candidate_text(kp_ids=[999]), '')

    def test_fingerprint_exists_scoped_to_course(self):
        other_course = Course.objects.create(
            title='别的课', slug='other-phase3',
            instructor=self.instructor, difficulty_level='beginner')
        self._bank_question('课程内已有的题目')
        q_dict = {'type': 'true_false', 'text': '课程内已有的题目'}
        self.assertTrue(fingerprint_exists_in_course(q_dict, self.course.id))
        self.assertFalse(fingerprint_exists_in_course(q_dict, other_course.id))
        # normalization: whitespace/case-insensitive
        q_dict = {'type': 'true_false', 'text': '  课程内已有的题目  '}
        self.assertTrue(fingerprint_exists_in_course(q_dict, self.course.id))

    def test_exam_skill_prompt_injection(self):
        from apps.ai_agents.skills import ExamSkill
        with mock.patch('apps.ai_agents.harness.HarnessCore.call',
                        return_value={'types': ['true_false']}) as call:
            ExamSkill().run(
                '列表', 'intermediate', 1,
                knowledge_points=[{'id': self.kp.id, 'title': '列表',
                                   'description': ''}],
                bank_material={self.kp.id: 'BANK-素材'})
        # planner call + worker call; the worker call carries the material
        prompts = [c.kwargs.get('prompt') or c.args[0]
                   if c.args else '' for c in call.call_args_list]
        worker_prompts = [p for p in prompts if 'question bank' in p]
        self.assertEqual(len(worker_prompts), 1)
        self.assertIn('BANK-素材', worker_prompts[0])


class TaskDedupTests(Phase3Setup):
    def _seed_bank_question(self, text):
        question = Question.objects.create(
            exam=None, question_type='true_false', question_text=text,
            points=2, order=0, difficulty='easy')
        TrueFalseQuestion.objects.create(
            question=question, correct_answer=True)
        question.knowledge_points.add(self.kp)
        return question

    def test_task_skips_course_duplicates(self):
        self._seed_bank_question('重复的题目')
        generated = [
            {'type': 'true_false', 'text': '重复的题目', 'points': 2,
             'correct_answer': True, 'explanation': ''},
            {'type': 'true_false', 'text': '全新的题目', 'points': 2,
             'correct_answer': True, 'explanation': ''},
        ]
        with mock.patch('apps.ai_agents.skills.ExamSkill') as skill_cls:
            skill_cls.return_value.run.return_value = {
                'questions': generated,
                'code_validated': '0/0',
                'duplicates_skipped': 0,
            }
            generate_exam_questions_task.delay(
                self.exam.id, count=2, knowledge_points=[
                    {'id': self.kp.id, 'title': '列表',
                     'description': ''}])
        status = exam_gen_status(self.exam.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['saved'], 1)
        self.assertEqual(status['duplicates_skipped'], 1)
        self.assertEqual(
            list(self.exam.questions.values_list('question_text', flat=True)),
            ['全新的题目'])
