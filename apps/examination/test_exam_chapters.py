"""Exam chapter-scoping tests (user request 2026-12-02): select chapters on
create/edit, AI generation draws only from those chapters' knowledge
points, and the manage page shows the coverage badge."""

from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import Chapter, Course, KnowledgePoint
from apps.examination.models import Exam
from apps.examination.tasks import generate_exam_questions_task

_UNSET = object()


class ChapterScopeSetup(TestCase):
    def setUp(self):
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='章节课程', slug='chapter-course',
            instructor=self.instructor, difficulty_level='beginner')
        self.ch1 = Chapter.objects.create(
            course=self.course, title='第1章 基础', order=1)
        self.ch2 = Chapter.objects.create(
            course=self.course, title='第2章 进阶', order=2)
        self.kp1 = KnowledgePoint.objects.create(
            course=self.course, chapter=self.ch1, title='变量')
        self.kp2 = KnowledgePoint.objects.create(
            course=self.course, chapter=self.ch2, title='递归')
        self.kp_free = KnowledgePoint.objects.create(
            course=self.course, chapter=None, title='游离知识点')
        self.client.force_login(self.instructor)

    def _create(self, chapters=None, course=_UNSET):
        # course omitted → 本课程；course=None → 显式无课程
        if course is _UNSET:
            course = self.course
        data = {
            'title': '章节卷', 'description': 'x',
            'duration_minutes': '30', 'passing_score': '60',
            'max_attempts': '3',
            'course_id': course.id if course else '',
        }
        if chapters is not None:
            data['chapters'] = [str(c.id) for c in chapters]
        return self.client.post(reverse('examination:exam-create'), data)

    def _generate(self, exam, kps=None):
        with mock.patch('apps.ai_agents.skills.ExamSkill') as skill_cls:
            skill_cls.return_value.run.return_value = {
                'questions': [], 'code_validated': '0/0',
                'duplicates_skipped': 0,
            }
            generate_exam_questions_task.delay(
                exam.id, count=3, knowledge_points=kps)
            return skill_cls.return_value.run.call_args.kwargs


class ChaptersEndpointTests(ChapterScopeSetup):
    def test_own_course_chapters_with_kp_counts(self):
        response = self.client.get(
            reverse('examination:exam-course-chapters'),
            {'course_id': self.course.id})
        self.assertEqual(response.status_code, 200)
        chapters = response.json()['chapters']
        self.assertEqual([c['title'] for c in chapters],
                         ['第1章 基础', '第2章 进阶'])
        self.assertEqual(chapters[0]['kp_count'], 1)

    def test_foreign_course_404(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        foreign = Course.objects.create(
            title='别人的课', slug='foreign-ch',
            instructor=other, difficulty_level='beginner')
        response = self.client.get(
            reverse('examination:exam-course-chapters'),
            {'course_id': foreign.id})
        self.assertEqual(response.status_code, 404)

    def test_student_forbidden(self):
        student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.client.force_login(student)
        response = self.client.get(
            reverse('examination:exam-course-chapters'),
            {'course_id': self.course.id})
        self.assertEqual(response.status_code, 403)


class ChapterScopedCreateTests(ChapterScopeSetup):
    def test_create_with_chapters(self):
        response = self._create(chapters=[self.ch1, self.ch2])
        self.assertRedirects(response, reverse('examination:exam-manage'))
        exam = Exam.objects.get(title='章节卷')
        self.assertEqual(
            set(exam.chapters.values_list('id', flat=True)),
            {self.ch1.id, self.ch2.id})

    def test_create_ignores_foreign_chapter(self):
        other = User.objects.create_user(
            username='other', email='o@example.com',
            password='StrongPass123!', user_type='instructor')
        foreign_course = Course.objects.create(
            title='别的课', slug='foreign-ch2',
            instructor=other, difficulty_level='beginner')
        foreign_ch = Chapter.objects.create(
            course=foreign_course, title='别人的章节', order=1)
        response = self._create(chapters=[self.ch1, foreign_ch])
        self.assertRedirects(response, reverse('examination:exam-manage'))
        exam = Exam.objects.get(title='章节卷')
        self.assertEqual(
            list(exam.chapters.values_list('id', flat=True)), [self.ch1.id])

    def test_create_without_course_drops_chapters(self):
        self._create(chapters=[self.ch1], course=None)
        exam = Exam.objects.get(title='章节卷')
        self.assertEqual(exam.chapters.count(), 0)

    def test_edit_updates_chapters(self):
        exam = Exam.objects.create(
            title='待编辑卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course,
            created_by=self.instructor)
        exam.chapters.set([self.ch1])
        response = self.client.post(
            reverse('examination:exam-edit', args=[exam.id]), {
                'title': '待编辑卷', 'description': 'x',
                'duration_minutes': '30', 'passing_score': '60',
                'max_attempts': '3', 'course_id': self.course.id,
                'chapters': [str(self.ch2.id)],
            })
        self.assertRedirects(response, reverse('examination:exam-manage'))
        exam.refresh_from_db()
        self.assertEqual(
            list(exam.chapters.values_list('id', flat=True)), [self.ch2.id])

    def test_manage_page_shows_coverage_badge(self):
        self._create(chapters=[self.ch1, self.ch2])
        response = self.client.get(reverse('examination:exam-manage'))
        self.assertContains(response, '覆盖 2 章')

    def test_kp_dialog_respects_chapter_scope(self):
        """The generate dialog offers only the covered chapters' KPs —
        matching the actual generation scope."""
        exam = Exam.objects.create(
            title='弹窗卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course,
            created_by=self.instructor)
        exam.chapters.set([self.ch1])
        response = self.client.get(reverse(
            'examination:exam-ai-knowledge-points', args=[exam.id]))
        self.assertEqual(response.status_code, 200)
        titles = [kp['title'] for kp in response.json()['knowledge_points']]
        self.assertEqual(titles, ['变量'])  # 递归与游离知识点被排除

    def test_kp_dialog_full_list_without_scope(self):
        exam = Exam.objects.create(
            title='弹窗卷2', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course,
            created_by=self.instructor)
        response = self.client.get(reverse(
            'examination:exam-ai-knowledge-points', args=[exam.id]))
        titles = sorted(kp['title']
                        for kp in response.json()['knowledge_points'])
        self.assertEqual(titles, ['变量', '游离知识点', '递归'])


class ChapterScopedGenerationTests(ChapterScopeSetup):
    def _exam(self, chapters=None):
        exam = Exam.objects.create(
            title='生成卷', description='x', duration_minutes=30,
            passing_score=60, max_attempts=3, course=self.course,
            created_by=self.instructor)
        if chapters:
            exam.chapters.set(chapters)
        return exam

    def test_course_wide_without_scope(self):
        kwargs = self._generate(self._exam())
        titles = [kp['title'] for kp in kwargs['knowledge_points']]
        self.assertEqual(sorted(titles), ['变量', '游离知识点', '递归'])

    def test_chapter_scope_filters_kps(self):
        exam = self._exam(chapters=[self.ch1])
        kwargs = self._generate(exam)
        titles = [kp['title'] for kp in kwargs['knowledge_points']]
        self.assertEqual(titles, ['变量'])

    def test_scope_intersects_explicit_selection(self):
        exam = self._exam(chapters=[self.ch1])
        kwargs = self._generate(exam, kps=[
            {'id': self.kp1.id, 'title': '变量', 'description': ''},
            {'id': self.kp2.id, 'title': '递归', 'description': ''},
        ])
        titles = [kp['title'] for kp in kwargs['knowledge_points']]
        self.assertEqual(titles, ['变量'])
