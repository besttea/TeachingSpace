"""CourseSkill outline tests: JSON-shape salvage, batched planner calls,
the repair retry, and the loud failure that replaced a silent empty outline
(user-reported 2026-09-18: a truncated 10-chapter response was salvaged down
to one chapter object, ``outline.get('chapters')`` returned ``[]``, and the
whole pipeline reported success while creating nothing)."""

import re
from unittest import mock

from django.test import SimpleTestCase

from .skills.course_skill import CourseSkill, _has_lessons, _normalize_outline


def _chapters(count, start=1, lessons=2):
    return {'chapters': [
        {'title': f'第{i}章', 'description': f'd{i}',
         'lessons': [{'title': f'{i}.{j}', 'description': 'l'}
                     for j in range(1, lessons + 1)]}
        for i in range(start, start + count)]}


def _answer(prompt, lessons=2):
    """Answer like the planner: honour the 'chapters A-B' range in the prompt."""
    match = re.search(r'chapters (\d+)-(\d+)', prompt)
    start, end = int(match.group(1)), int(match.group(2))
    return _chapters(end - start + 1, start=start, lessons=lessons)


def _prompt_ranges(mock_call):
    return [tuple(map(int, re.search(r'chapters (\d+)-(\d+)', c[0][0]).groups()))
            for c in mock_call.call_args_list]


class NormalizeOutlineTests(SimpleTestCase):
    """Every planner answer shape must land as a list of chapter dicts."""

    def test_wrapper_object(self):
        self.assertEqual(len(_normalize_outline(_chapters(3))), 3)

    def test_bare_list_of_chapters(self):
        self.assertEqual(
            len(_normalize_outline([{'title': '第1章'}, {'title': '第2章'}])), 2)

    def test_salvaged_single_chapter_is_kept(self):
        """What the harness returns when a batched response is truncated
        mid-array — dropping it is what caused the silent failure."""
        salvaged = {'title': '第3章 元组', 'lessons': [{'title': '3.1'}]}
        self.assertEqual(_normalize_outline(salvaged), [salvaged])

    def test_garbage_shapes_yield_nothing(self):
        for garbage in ('not json', 42, None, {}, {'chapters': 'nope'},
                        {'chapters': [1, 'two', None]}, {'foo': 'bar'}):
            self.assertEqual(_normalize_outline(garbage), [], garbage)

    def test_has_lessons_requires_usable_lesson_entries(self):
        self.assertTrue(_has_lessons({'lessons': [{'title': '1.1'}]}))
        self.assertTrue(_has_lessons({'lessons': [{'description': '目标'}]}))
        self.assertFalse(_has_lessons({'lessons': []}))
        self.assertFalse(_has_lessons({'lessons': [{}, None, 'x']}))
        self.assertFalse(_has_lessons({'title': '第1章'}))
        self.assertFalse(_has_lessons({'lessons': 'nope'}))


class OutlineBatchTests(SimpleTestCase):
    """Batching keeps each response short enough for the model to finish."""

    def setUp(self):
        self.patch = mock.patch(
            'apps.ai_agents.skills.course_skill.HarnessCore.call',
            side_effect=lambda prompt, **kwargs: _answer(prompt))
        self.mock_call = self.patch.start()
        self.addCleanup(self.patch.stop)

    def _prompts(self):
        return [c[0][0] for c in self.mock_call.call_args_list]

    def test_ten_chapters_requested_in_batches_of_three(self):
        result = CourseSkill().run('Python 入门', chapter_count=10,
                                   with_content=False)
        self.assertEqual(len(result['chapters']), 10)
        self.assertEqual(
            [c['title'] for c in result['chapters']],
            [f'第{i}章' for i in range(1, 11)])
        # every round asked for a contiguous range, and they tile 1..10
        self.assertEqual(_prompt_ranges(self.mock_call),
                         [(1, 3), (4, 6), (7, 9), (10, 10)])

    def test_truncated_batch_is_topped_up(self):
        """A batch that returns fewer chapters than asked (the planner's
        thinking ate the output budget) must not shorten the course — the
        live 10-chapter request came back with 6/10."""
        first = [_chapters(2, start=1)]   # asked for 1-3, gave 1-2

        def respond(prompt, **kwargs):
            return first.pop(0) if first else _answer(prompt)

        self.mock_call.side_effect = respond
        result = CourseSkill().run('Python 入门', chapter_count=5,
                                   with_content=False)
        self.assertEqual(
            [c['title'] for c in result['chapters']],
            [f'第{i}章' for i in range(1, 6)])
        # the top-up asked for the chapters that were still missing
        self.assertEqual(_prompt_ranges(self.mock_call), [(1, 3), (3, 5)])

    def test_no_progress_stops_the_loop(self):
        """A model that answers nothing usable must not spin forever."""
        first = [_chapters(2, start=1)]

        def respond(prompt, **kwargs):
            return first.pop(0) if first else {'chapters': []}

        self.mock_call.side_effect = respond
        with self.assertLogs('apps.ai_agents.skills.course_skill',
                             level='WARNING') as logs:
            result = CourseSkill().run('Python 入门', chapter_count=10,
                                       with_content=False)
        self.assertEqual(len(result['chapters']), 2)
        self.assertIn('outline short: 2 of 10', '\n'.join(logs.output))
        # round 2 (the 3-10 chapters) gave nothing, even on its repair retry
        self.assertEqual(self.mock_call.call_count, 3)

    def test_repeated_chapters_are_not_used_to_pad_the_course(self):
        """If the model ignores the syllabus and repeats a chapter, the
        outline stays short (and warns) instead of gaining duplicates."""
        self.mock_call.side_effect = lambda prompt, **kwargs: _chapters(1)
        with self.assertLogs('apps.ai_agents.skills.course_skill',
                             level='WARNING'):
            result = CourseSkill().run('Python 入门', chapter_count=5,
                                       with_content=False)
        self.assertEqual([c['title'] for c in result['chapters']], ['第1章'])
        # round 2 (chapters 2-5) answered with the same repeat, plus its
        # repair retry — after that the loop gives up instead of spinning
        self.assertEqual(self.mock_call.call_count, 3)

    def test_superset_answer_is_used_for_its_fresh_tail(self):
        """A model that re-lists the whole syllabus *plus* its continuation
        must contribute the new chapters, not have them sliced away."""
        self.mock_call.side_effect = None
        self.mock_call.return_value = _chapters(6)   # re-lists 1-6 every time
        result = CourseSkill().run('Python 入门', chapter_count=6,
                                   with_content=False)
        self.assertEqual([c['title'] for c in result['chapters']],
                         [f'第{i}章' for i in range(1, 7)])
        self.assertEqual(self.mock_call.call_count, 2)

    def test_later_batches_are_told_what_came_before(self):
        """Without the running syllabus a later batch re-invents earlier
        chapters (live run 2026-09-18: chapters 6-7 duplicated 3-4)."""
        CourseSkill().run('Python 入门', chapter_count=10, with_content=False)
        first, second = self._prompts()[:2]
        self.assertNotIn('already designed', first)
        self.assertIn('already designed', second)
        self.assertIn('第1章', second)   # a chapter the first batch designed
        self.assertIn('第3章', second)

    def test_batch_size_knob_controls_call_count(self):
        skill = CourseSkill()
        skill.params['outline_batch_size'] = 2
        skill.run('Python 入门', chapter_count=6, with_content=False)
        self.assertEqual(self.mock_call.call_count, 3)

    def test_planner_role_and_json_mode(self):
        CourseSkill().run('Python 入门', chapter_count=3, with_content=False)
        kwargs = self.mock_call.call_args.kwargs
        self.assertEqual(kwargs['role'], 'planner')
        self.assertTrue(kwargs['json_mode'])
        self.assertEqual(kwargs['max_tokens'],
                         CourseSkill().params['outline_batch_max_tokens'])

    def test_no_worker_calls_without_content(self):
        CourseSkill().run('Python 入门', chapter_count=5, with_content=False)
        roles = [c.kwargs['role'] for c in self.mock_call.call_args_list]
        self.assertEqual(set(roles), {'planner'})

    def test_max_lessons_bounds_content_not_structure(self):
        """``max_lessons`` is a cell-generation budget: chapters past it keep
        their lessons (they just come back without cells). Dropping them made
        an asked-for 10-chapter course arrive with 8 (live run 2026-09-18)."""
        skill = CourseSkill()
        skill.params['max_lessons'] = 3
        self.mock_call.side_effect = None   # this test answers one fixed shape
        self.mock_call.return_value = _chapters(2, lessons=4)
        with mock.patch.object(CourseSkill, '_lesson_cells',
                               return_value=[]) as cells_mock:
            result = skill.run('Python 入门', chapter_count=2, with_content=True)
            # content generation stopped at the budget…
            self.assertEqual(cells_mock.call_count, 3)
            self.assertEqual([c[0][0] for c in cells_mock.call_args_list],
                             ['1.1', '1.2', '1.3'])
        # …but the structure is complete
        self.assertEqual(len(result['chapters']), 2)
        self.assertEqual(result['lesson_count'], 8)
        self.assertEqual(result['content_lesson_count'], 3)
        self.assertEqual(
            [lesson['title'] for c in result['chapters'] for lesson in c['lessons']],
            [f'{i}.{j}' for i in (1, 2) for j in range(1, 5)])

    def test_outline_keeps_every_chapter_without_content(self):
        """The outline path (with_content=False) is not budgeted at all — the
        create form's 10 chapters must produce 10 chapters."""
        skill = CourseSkill()
        skill.params['max_lessons'] = 1
        self.mock_call.side_effect = None   # this test answers one fixed shape
        self.mock_call.return_value = _chapters(5, lessons=4)
        result = skill.run('Python 入门', chapter_count=5, with_content=False)
        self.assertEqual(len(result['chapters']), 5)
        self.assertEqual(result['lesson_count'], 20)


class LessonCountRangeTests(SimpleTestCase):
    """每章单元数：自动范围（旋钮）或按课程固定 N —— 提示词与校验都要跟着走。

    A chapter whose lesson count falls outside the requested range is dropped
    (and the batch re-asked), so a "give me 3 lessons per chapter" request
    cannot silently produce 1-lesson chapters.
    """

    def setUp(self):
        self.patch = mock.patch(
            'apps.ai_agents.skills.course_skill.HarnessCore.call',
            return_value=_chapters(2))
        self.mock_call = self.patch.start()
        self.addCleanup(self.patch.stop)

    def _prompt(self):
        return self.mock_call.call_args_list[0][0][0]

    def test_auto_range_prompt_states_default_range(self):
        CourseSkill().run('Python 入门', chapter_count=2, with_content=False)
        self.assertIn('2-4 lessons per chapter', self._prompt())

    def test_auto_range_keeps_only_in_range_chapters(self):
        self.mock_call.return_value = {'chapters': [
            {'title': '太少', 'lessons': [{'title': 'a'}]},
            {'title': '合适', 'lessons': [{'title': 'a'}, {'title': 'b'},
                                          {'title': 'c'}]},
            {'title': '太多', 'lessons': [{'title': str(i)} for i in range(5)]},
        ]}
        result = CourseSkill().run('Python 入门', chapter_count=3,
                                   with_content=False)
        self.assertEqual([c['title'] for c in result['chapters']], ['合适'])

    def test_auto_range_respects_knobs(self):
        skill = CourseSkill()
        skill.params['min_lessons_per_chapter'] = 3
        skill.params['max_lessons_per_chapter'] = 5
        self.mock_call.return_value = _chapters(2, lessons=3)
        skill.run('Python 入门', chapter_count=2, with_content=False)
        self.assertIn('3-5 lessons per chapter', self._prompt())

    def test_fixed_count_prompt_and_filter(self):
        self.mock_call.return_value = {'chapters': [
            {'title': '只有两节', 'lessons': [{'title': 'a'}, {'title': 'b'}]},
            {'title': '正好三节', 'lessons': [{'title': 'a'}, {'title': 'b'},
                                              {'title': 'c'}]},
        ]}
        result = CourseSkill().run('Python 入门', chapter_count=2,
                                   lessons_per_chapter=3, with_content=False)
        self.assertIn('exactly 3 lessons per chapter', self._prompt())
        self.assertEqual([c['title'] for c in result['chapters']], ['正好三节'])

    def test_fixed_count_repair_prompt_mentions_n(self):
        self.mock_call.side_effect = [
            {'title': '章', 'lessons': [{'title': 'a'}]},   # too few → repair
            _chapters(2, lessons=3),
        ]
        result = CourseSkill().run('Python 入门', chapter_count=2,
                                   lessons_per_chapter=3, with_content=False)
        self.assertEqual(len(result['chapters']), 2)
        repair = self.mock_call.call_args_list[1][0][0]
        self.assertIn('exactly 3', repair)

    def test_fixed_count_clamped_to_ceiling(self):
        self.mock_call.return_value = _chapters(2, lessons=6)
        result = CourseSkill().run('Python 入门', chapter_count=2,
                                   lessons_per_chapter=99, with_content=False)
        self.assertIn('exactly 6 lessons per chapter', self._prompt())
        self.assertEqual(len(result['chapters']), 2)

    def test_zero_means_auto(self):
        CourseSkill().run('Python 入门', chapter_count=2,
                          lessons_per_chapter=0, with_content=False)
        self.assertIn('2-4 lessons per chapter', self._prompt())

    def test_garbage_lessons_per_chapter_falls_back_to_auto(self):
        CourseSkill().run('Python 入门', chapter_count=2,
                          lessons_per_chapter='abc', with_content=False)
        self.assertIn('2-4 lessons per chapter', self._prompt())


class OutlineFailureTests(SimpleTestCase):
    """An unusable outline must raise — never return an empty course."""

    def setUp(self):
        self.patch = mock.patch(
            'apps.ai_agents.skills.course_skill.HarnessCore.call',
            return_value=_chapters(2))
        self.mock_call = self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_unusable_answer_triggers_repair_retry(self):
        """First answer truncated to a lessons-less chapter → re-ask once."""
        salvaged = {'title': '第1章 基础'}  # no lessons
        self.mock_call.side_effect = [salvaged, _chapters(2)]
        result = CourseSkill().run('Python 入门', chapter_count=2,
                                   with_content=False)
        self.assertEqual(len(result['chapters']), 2)
        prompts = [c[0][0] for c in self.mock_call.call_args_list]
        self.assertEqual(len(prompts), 2)
        self.assertIn('previous answer was unusable', prompts[1])

    def test_chapters_without_lessons_are_dropped(self):
        self.mock_call.return_value = {'chapters': [
            {'title': '第1章 空', 'lessons': []},
            {'title': '第2章 好', 'lessons': [{'title': '2.1'},
                                               {'title': '2.2'}]},
        ]}
        result = CourseSkill().run('Python 入门', chapter_count=2,
                                   with_content=False)
        self.assertEqual([c['title'] for c in result['chapters']], ['第2章 好'])

    def test_harness_exception_retried_then_raises(self):
        self.mock_call.side_effect = RuntimeError('boom')
        with self.assertRaises(RuntimeError) as ctx:
            CourseSkill().run('Python 入门', chapter_count=3,
                              with_content=False)
        self.assertIn('大纲', str(ctx.exception))
        # repair attempts are per batch: 1 initial + 1 repair
        self.assertEqual(self.mock_call.call_count, 2)

    def test_no_repair_attempts_when_knob_zero(self):
        skill = CourseSkill()
        skill.params['outline_repair_attempts'] = 0
        self.mock_call.return_value = {'garbage': True}
        with self.assertRaises(RuntimeError):
            skill.run('Python 入门', chapter_count=3, with_content=False)
        self.assertEqual(self.mock_call.call_count, 1)

    def test_partial_batch_failure_still_raises_when_nothing_useful(self):
        self.mock_call.return_value = {'chapters': 'nope'}
        with self.assertRaises(RuntimeError):
            CourseSkill().run('Python 入门', chapter_count=5,
                              with_content=False)
