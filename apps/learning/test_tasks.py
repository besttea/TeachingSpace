"""Celery task tests for the learning app: early returns, success status
publishing and eager-mode failure handling (OPTIMIZATION_PLAN 2.3).

Tasks are invoked through their callable (eager dispatch) so ``self`` is
bound and ``request.is_eager`` behaves like the dev/prod default.
"""

from unittest import mock

from django.test import TestCase

from apps.accounts.models import Notification, User
from .models import Chapter, Course, Lesson
from .tasks import (
    course_design_status, design_course_outline_task,
    generate_lesson_cells_task, lesson_gen_status,
)


def _make_lesson(instructor):
    course = Course.objects.create(
        title='任务测试课程', slug='task-test', instructor=instructor,
        difficulty_level='beginner')
    chapter = Chapter.objects.create(course=course, title='第1章', order=1)
    return Lesson.objects.create(chapter=chapter, title='单元1', order=1)


class TaskEarlyReturnTests(TestCase):
    """Tasks on missing rows must be no-ops (async races are safe)."""

    def test_outline_task_missing_course(self):
        from django.core.cache import cache
        cache.clear()
        result = design_course_outline_task.delay(9999)
        self.assertIsNone(result.result)
        self.assertEqual(course_design_status(9999), {'status': 'none'})

    def test_lesson_task_missing_lesson(self):
        from django.core.cache import cache
        cache.clear()
        result = generate_lesson_cells_task.delay(9999)
        self.assertIsNone(result.result)
        self.assertEqual(lesson_gen_status(9999), {'status': 'none'})


class LessonGenTaskTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.lesson = _make_lesson(self.instructor)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value=[])
    @mock.patch('apps.ai_agents.learning_agent.LearningAgent')
    def test_success_publishes_done_status(self, agent_cls, _find):
        agent_cls.return_value.generate_lesson_content.return_value = {
            'cells': [
                {'type': 'text', 'content': '# 标题'},
                {'type': 'code', 'content': 'print(1)'},
            ]
        }
        generate_lesson_cells_task.delay(self.lesson.id)
        status = lesson_gen_status(self.lesson.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['cell_count'], 2)
        self.assertEqual(self.lesson.cells.count(), 2)
        cell_types = sorted(self.lesson.cells.values_list('cell_type', flat=True))
        self.assertEqual(cell_types, ['code', 'text'])
        # T40: completion notification for the course instructor
        notes = Notification.objects.filter(user=self.instructor)
        self.assertEqual(notes.count(), 1)
        self.assertIn('单元1', notes[0].message)
        self.assertIn(f'/lessons/{self.lesson.id}/edit/', notes[0].link)
        self.assertFalse(notes[0].is_read)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value=[])
    @mock.patch('apps.ai_agents.learning_agent.LearningAgent')
    def test_failure_publishes_error_status(self, agent_cls, _find):
        agent_cls.return_value.generate_lesson_content.side_effect = RuntimeError('boom')
        generate_lesson_cells_task.delay(self.lesson.id)
        status = lesson_gen_status(self.lesson.id)
        self.assertEqual(status['status'], 'error')
        self.assertIn('boom', status['error'])
        self.assertEqual(self.lesson.cells.count(), 0)
        # T40: failure is notified too — instructors must not miss a
        # failed generation (they are no longer on the polling page)
        notes = Notification.objects.filter(user=self.instructor)
        self.assertEqual(notes.count(), 1)
        self.assertIn('失败', notes[0].message)


class CourseDesignTaskTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='大纲任务课程', slug='outline-task', instructor=self.instructor,
            difficulty_level='beginner')

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value=[])
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_success_creates_chapters_and_lessons(self, skill_cls, _find):
        skill_cls.return_value.run.return_value = {
            'chapters': [
                {'title': '第1章 基础',
                 'lessons': [{'title': '单元一'}, {'title': '单元二'}]},
                {'title': '第2章 进阶',
                 'lessons': [{'title': '单元三'}]},
            ]
        }
        design_course_outline_task.delay(self.course.id)
        status = course_design_status(self.course.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['chapters'], 2)
        self.assertEqual(status['lessons'], 3)
        self.assertEqual(self.course.chapters.count(), 2)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value=[])
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_failure_publishes_error_and_leaves_no_partial_rows(self, skill_cls, _find):
        skill_cls.return_value.run.side_effect = RuntimeError('boom')
        design_course_outline_task.delay(self.course.id)
        status = course_design_status(self.course.id)
        self.assertEqual(status['status'], 'error')
        self.assertEqual(self.course.chapters.count(), 0)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value=[])
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_empty_outline_publishes_error_not_done(self, skill_cls, _find):
        """Zero chapters must never be published as 'done' — that silent
        success is what hid the bug (user-reported 2026-09-18)."""
        skill_cls.return_value.run.return_value = {'chapters': []}
        design_course_outline_task.delay(self.course.id)
        status = course_design_status(self.course.id)
        self.assertEqual(status['status'], 'error')
        self.assertIn('大纲为空', status['error'])
        self.assertNotIn('chapters', status)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value=[])
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_published_counts_come_from_the_database(self, skill_cls, _find):
        """Counts are read back from the DB (a rolled-back write once
        published 'done' with counts the rows did not back)."""
        skill_cls.return_value.run.return_value = {
            'chapters': [
                {'title': '第1章', 'lessons': [{'title': '1.1'}]},
                {'title': '第2章 无单元', 'lessons': []},
            ],
            'lesson_count': 99,   # a lie — the DB has 1 lesson
        }
        design_course_outline_task.delay(self.course.id)
        status = course_design_status(self.course.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['chapters'], 2)
        self.assertEqual(status['lessons'], 1)


class KPExtractTaskTests(TestCase):
    """Knowledge-point extraction task: grounding chain, merge dedup,
    missing rows, failure atomicity."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='提炼课程', slug='kp-task', instructor=self.instructor,
            difficulty_level='beginner')

    def _add_chapter(self, title, order, markdown='', lesson_title='单元'):
        from .models import Cell
        chapter = Chapter.objects.create(course=self.course, title=title,
                                         order=order)
        if markdown:
            lesson = Lesson.objects.create(chapter=chapter, title=lesson_title,
                                           order=1, status='published')
            Cell.objects.create(lesson=lesson, cell_type='text', order=0,
                                data={'markdown': markdown})
        return chapter

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.KnowledgeSkill')
    def test_extract_merges_and_dedups_across_chapters(self, skill_cls, _find):
        from .tasks import extract_knowledge_points_task, kp_extract_status
        self._add_chapter('第1章 列表', 1, '列表是可变的，支持索引。' * 20,
                          lesson_title='1.1 列表')
        self._add_chapter('第2章 元组', 2, '元组是不可变的序列。' * 20,
                          lesson_title='2.1 元组')
        skill = skill_cls.return_value

        def fake_extract(section_title, section_text='', source_material=''):
            if section_title.startswith('1.1'):
                return [{'title': '列表', 'description': 'x',
                         'difficulty': 'beginner'},
                        {'title': '列表推导式', 'description': 'x',
                         'difficulty': 'intermediate'}]
            # 2.1: 一条与上一节重复, 一条新
            return [{'title': '列表', 'description': 'x',
                     'difficulty': 'beginner'},
                    {'title': '元组不可变性', 'description': 'x',
                     'difficulty': 'beginner'}]
        skill.extract.side_effect = fake_extract

        extract_knowledge_points_task.delay(self.course.id)
        status = kp_extract_status(self.course.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['points_created'], 3)
        self.assertEqual(status['duplicates_skipped'], 1)
        self.assertEqual(status['chapters_processed'], 2)
        self.assertEqual(status['sections_processed'], 2)
        titles = set(self.course.knowledge_points.values_list('title', flat=True))
        self.assertEqual(titles, {'列表', '列表推导式', '元组不可变性'})

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.KnowledgeSkill')
    def test_every_section_is_extracted(self, skill_cls, _find):
        """用户反馈：每章每个小节都要总结——同一章多个小节各自提炼，
        无文本小节也按标题自主提炼，无小节章节走章节级兜底。"""
        from .models import Cell, Lesson
        from .tasks import extract_knowledge_points_task, kp_extract_status

        chapter = Chapter.objects.create(course=self.course, title='第1章',
                                         order=1)
        for order, (title, markdown) in enumerate([
                ('1.1 变量', '变量赋值与作用域。' * 30),
                ('1.2 循环', ''),
                ('1.3 函数', '函数定义与调用。' * 30)], start=1):
            lesson = Lesson.objects.create(chapter=chapter, title=title,
                                           order=order, status='published')
            if markdown:
                Cell.objects.create(lesson=lesson, cell_type='text', order=0,
                                    data={'markdown': markdown})
        Chapter.objects.create(course=self.course, title='第2章 空章', order=2)

        skill = skill_cls.return_value

        def fake_extract(section_title, section_text='', source_material=''):
            # unique point per section (cross-section dedup must not eat them)
            return [{'title': f'知识点-{section_title}', 'description': 'x',
                     'difficulty': 'beginner'}]
        skill.extract.side_effect = fake_extract

        extract_knowledge_points_task.delay(self.course.id)
        status = kp_extract_status(self.course.id)
        self.assertEqual(status['sections_processed'], 4)  # 3 节 + 1 章节兜底
        called_titles = sorted(call.args[0] for call in skill.extract.call_args_list)
        self.assertEqual(called_titles,
                         ['1.1 变量', '1.2 循环', '1.3 函数', '第2章 空章'])
        # 每个小节的知识点都绑定到它所在的章节
        chapter_points = self.course.knowledge_points.filter(
            chapter__title='第1章').count()
        self.assertEqual(chapter_points, 3)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.KnowledgeSkill')
    def test_thin_chapter_grounds_in_classlib(self, skill_cls, find_mock):
        from .tasks import extract_knowledge_points_task
        find_mock.return_value = '【素材：第一课 · 1.1】\n数字常量……'
        self._add_chapter('第1章 数字', 1, markdown='', lesson_title='1.1 数字')
        skill = skill_cls.return_value
        skill.extract.return_value = [{'title': '数字常量', 'description': 'x',
                                       'difficulty': 'beginner'}]
        extract_knowledge_points_task.delay(self.course.id)
        # grounded call: find_related_sections was asked, and its result
        # reached the skill as source material
        self.assertTrue(find_mock.called)
        _title, _text, source_material = skill.extract.call_args[0]
        self.assertIn('数字常量', source_material)
        self.assertEqual(self.course.knowledge_points.count(), 1)

    @mock.patch('apps.ai_agents.skills.KnowledgeSkill')
    def test_missing_course_noop(self, skill_cls):
        from django.core.cache import cache
        from .tasks import extract_knowledge_points_task, kp_extract_status
        cache.clear()
        result = extract_knowledge_points_task.delay(9999)
        self.assertIsNone(result.result)
        self.assertEqual(kp_extract_status(9999), {'status': 'none'})
        self.assertFalse(skill_cls.return_value.extract.called)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.KnowledgeSkill')
    def test_chapter_failure_skips_chapter_not_task(self, skill_cls, _find):
        """One broken chapter must not abort the whole extraction."""
        from .tasks import extract_knowledge_points_task, kp_extract_status
        self._add_chapter('第1章 列表', 1, '内容' * 100)
        skill_cls.return_value.extract.side_effect = RuntimeError('boom')
        extract_knowledge_points_task.delay(self.course.id)
        status = kp_extract_status(self.course.id)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['chapters_processed'], 0)
        self.assertEqual(status['points_created'], 0)
        self.assertEqual(self.course.knowledge_points.count(), 0)


class CourseDesignChapterCountTests(TestCase):
    """The instructor picks the outline knobs (chapter count, lessons per
    chapter) on the create form — the task must forward both (the chapter
    count was hardcoded to 3)."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='章节数课程', slug='cc-course', instructor=self.instructor,
            difficulty_level='beginner')

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_task_forwards_chapter_count(self, skill_cls, _find):
        skill_cls.return_value.run.return_value = {'chapters': []}
        design_course_outline_task.delay(self.course.id, chapter_count=7)
        self.assertEqual(
            skill_cls.return_value.run.call_args.kwargs['chapter_count'], 7)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_task_clamps_out_of_range(self, skill_cls, _find):
        skill_cls.return_value.run.return_value = {'chapters': []}
        design_course_outline_task.delay(self.course.id, chapter_count=99)
        self.assertEqual(
            skill_cls.return_value.run.call_args.kwargs['chapter_count'], 10)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_task_forwards_lessons_per_chapter(self, skill_cls, _find):
        skill_cls.return_value.run.return_value = {'chapters': []}
        design_course_outline_task.delay(
            self.course.id, chapter_count=3, lessons_per_chapter=5)
        self.assertEqual(
            skill_cls.return_value.run.call_args.kwargs['lessons_per_chapter'], 5)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_lessons_per_chapter_defaults_to_auto(self, skill_cls, _find):
        skill_cls.return_value.run.return_value = {'chapters': []}
        design_course_outline_task.delay(self.course.id)
        self.assertEqual(
            skill_cls.return_value.run.call_args.kwargs['lessons_per_chapter'], 0)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_lessons_per_chapter_clamped(self, skill_cls, _find):
        """Junk/out-of-range form input must not reach the skill raw."""
        skill_cls.return_value.run.return_value = {'chapters': []}
        for posted, expected in (('99', 6), ('-1', 0), ('abc', 0), (None, 0)):
            with self.subTest(posted=posted):
                design_course_outline_task.delay(
                    self.course.id, lessons_per_chapter=posted)
                self.assertEqual(
                    skill_cls.return_value.run.call_args.kwargs[
                        'lessons_per_chapter'], expected)


class GroundingSourceTests(TestCase):
    """The course's chosen ClassLib notebook pins every grounding call;
    '' (the default) means auto-match across the whole library."""

    NOTEBOOK = 'Python基础程序设计/第一课_基本数据结构.ipynb'

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')

    def _course(self, source=''):
        return Course.objects.create(
            title='接地课程', slug=f'ground-{source[:4] or "auto"}',
            instructor=self.instructor, difficulty_level='beginner',
            classlib_source=source)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_outline_grounds_in_the_course_notebook(self, skill_cls, find_mock):
        course = self._course(self.NOTEBOOK)
        skill_cls.return_value.run.return_value = {'chapters': []}
        design_course_outline_task.delay(course.id)
        self.assertEqual(find_mock.call_args.kwargs['source_notebook'],
                         self.NOTEBOOK)

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.CourseSkill')
    def test_outline_auto_matches_without_a_source(self, skill_cls, find_mock):
        course = self._course()
        skill_cls.return_value.run.return_value = {'chapters': []}
        design_course_outline_task.delay(course.id)
        self.assertIsNone(find_mock.call_args.kwargs['source_notebook'])

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.learning_agent.LearningAgent')
    def test_lesson_generation_grounds_in_the_course_notebook(self, agent_cls, find_mock):
        course = self._course(self.NOTEBOOK)
        chapter = Chapter.objects.create(course=course, title='第1章', order=1)
        lesson = Lesson.objects.create(chapter=chapter, title='单元1', order=1)
        agent_cls.return_value.generate_lesson_content.return_value = {'cells': []}
        generate_lesson_cells_task.delay(lesson.id)
        # the source travels course → chapter → lesson
        self.assertEqual(find_mock.call_args.kwargs['source_notebook'],
                         self.NOTEBOOK)
        self.assertIn(course.title, find_mock.call_args[0][0])

    @mock.patch('apps.chat.notebook_tools.find_related_sections', return_value='')
    @mock.patch('apps.ai_agents.skills.KnowledgeSkill')
    def test_kp_extraction_grounds_in_the_course_notebook(self, skill_cls, find_mock):
        from .tasks import extract_knowledge_points_task
        course = self._course(self.NOTEBOOK)
        # a chapter with no text cells → thin → falls back to ClassLib
        Chapter.objects.create(course=course, title='第1章 空', order=1)
        skill_cls.return_value.extract.return_value = []
        extract_knowledge_points_task.delay(course.id)
        self.assertEqual(find_mock.call_args.kwargs['source_notebook'],
                         self.NOTEBOOK)
