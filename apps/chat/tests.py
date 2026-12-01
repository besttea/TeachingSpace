"""Tests for the chat AI service and its notebook tools.

Covers:
- notebook tool executors (listing, digest, section reading, path safety)
- the ChatAIService tool-use loop (with a mocked Anthropic client)
"""

import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User

from .ai_service import ChatAIService
from .notebook_tools import (
    execute_tool, find_related_sections, get_notebook_digest,
    get_notebook_section, list_notebooks, _resolve_notebook,
)


def _text_block(text):
    return SimpleNamespace(type='text', text=text)


def _tool_use_block(block_id, name, input_data):
    return SimpleNamespace(type='tool_use', id=block_id, name=name, input=input_data)


class _FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


class _FakeClient:
    def __init__(self, responses):
        self.messages = _FakeMessages(responses)


class NotebookToolsTests(SimpleTestCase):
    """Tool executors against the real ClassLib notebook."""

    def test_list_notebooks(self):
        result = list_notebooks()
        notebooks = result['notebooks']
        self.assertGreaterEqual(len(notebooks), 1)
        first = notebooks[0]
        # ClassLib is organized as <category>/<notebook>.ipynb — display
        # names carry the category
        self.assertEqual(first['filename'],
                         'Python基础程序设计/第一课_基本数据结构.ipynb')
        self.assertTrue(any(s.startswith('1.1') for s in first['sections']))

    def test_bare_basename_still_resolves(self):
        result = get_notebook_digest('第一课_基本数据结构.ipynb')
        self.assertIn('digest', result)
        self.assertIn('1.1 数字常量', result['digest'])

    def test_category_path_resolves(self):
        result = get_notebook_digest(
            'Python基础程序设计/第一课_基本数据结构.ipynb')
        self.assertIn('digest', result)

    def test_unknown_category_rejected(self):
        result = get_notebook_digest('不存在的分类/第一课_基本数据结构.ipynb')
        self.assertIn('error', result)

    def test_get_notebook_digest(self):
        result = get_notebook_digest('第一课_基本数据结构.ipynb')
        self.assertIn('digest', result)
        self.assertIn('1.1 数字常量', result['digest'])

    def test_get_notebook_section_by_number(self):
        result = get_notebook_section('第一课_基本数据结构.ipynb', '1.2')
        self.assertIn('section', result)
        self.assertIn('标准数据类型', result['section'])
        self.assertIn('代码', result['section'])

    def test_get_notebook_section_by_title(self):
        result = get_notebook_section('第一课_基本数据结构.ipynb', '数字常量')
        self.assertIn('1.1', result['section'])

    def test_get_notebook_section_missing(self):
        result = get_notebook_section('第一课_基本数据结构.ipynb', '不存在的节')
        self.assertIn('error', result)
        self.assertIn('available_sections', result)

    def test_filename_whitelist_blocks_traversal(self):
        result = get_notebook_section('../manage.py', '1.1')
        self.assertIn('error', result)
        result = get_notebook_digest('does_not_exist.ipynb')
        self.assertIn('error', result)
        # traversal dressed up as a category path must not escape either
        result = get_notebook_section('../../manage.py', '1.1')
        self.assertIn('error', result)

    def test_related_sections_found_across_categories(self):
        material = find_related_sections('标准数据类型')
        self.assertIn('素材', material)
        self.assertIn('Python基础程序设计', material)

    def test_related_sections_restricted_to_one_notebook(self):
        """A course's pinned notebook is the only material scanned — the
        source becomes deterministic instead of best-effort (user request
        2026-09-18: ClassLib 定位要更具体)."""
        broad = find_related_sections('数据类型', max_sections=8)
        self.assertIn('第三课', broad)  # auto-match spans the library

        pinned = find_related_sections(
            '数据类型', max_sections=8,
            source_notebook='第一课_基本数据结构.ipynb')
        self.assertIn('Python基础程序设计/第一课_基本数据结构.ipynb ·', pinned)
        self.assertNotIn('第三课', pinned)

    def test_related_sections_accepts_category_path(self):
        pinned = find_related_sections(
            '数据类型',
            source_notebook='Python基础程序设计/第一课_基本数据结构.ipynb')
        self.assertIn('Python基础程序设计/第一课_基本数据结构.ipynb ·', pinned)

    def test_unresolvable_source_warns_and_scans_everything(self):
        """A renamed/deleted notebook must degrade to the old behaviour,
        never raise (the grounding call sits inside course creation)."""
        with self.assertLogs('apps.chat.notebook_tools', level='WARNING') as logs:
            fallback = find_related_sections(
                '数据类型', max_sections=8, source_notebook='已删除的课.ipynb')
        self.assertIn('not resolvable', '\n'.join(logs.output))
        self.assertEqual(
            fallback,
            find_related_sections('数据类型', max_sections=8))

    def test_execute_tool_unknown(self):
        result = execute_tool('rm_rf', {})
        self.assertIn('error', result)


class SlidesMaterialToolsTests(SimpleTestCase):
    """PowerPoint-derived .slides.txt materials are first-class ClassLib
    citizens: listed, resolvable, readable and ground-able."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        cat = Path(self.tmp) / "钢结构"
        cat.mkdir()
        (cat / "01.ppt").write_bytes(b"dummy-ppt")
        (cat / "01.ppt.slides.txt").write_text(
            "幻灯片 1\n受弯构件概述\n梁的强度与刚度\n\n"
            "幻灯片 2\n轴心受力构件\n",
            encoding="utf-8",
        )
        # a ppt WITHOUT a converted companion must stay invisible
        (cat / "02.pptx").write_bytes(b"dummy-pptx")
        patcher = mock.patch(
            "apps.chat.notebook_tools._classlib_dir", return_value=self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_slides_listed_with_kind(self):
        result = list_notebooks()
        names = {nb["filename"]: nb for nb in result["notebooks"]}
        self.assertIn("钢结构/01.ppt", names)
        self.assertEqual(names["钢结构/01.ppt"]["kind"], "slides")
        self.assertEqual(len(names["钢结构/01.ppt"]["sections"]), 2)
        self.assertNotIn("钢结构/02.pptx", names)

    def test_slides_resolve_by_category_and_basename(self):
        expected = os.path.join(self.tmp, "钢结构", "01.ppt.slides.txt")
        self.assertEqual(_resolve_notebook("钢结构/01.ppt"), expected)
        self.assertEqual(_resolve_notebook("01.ppt"), expected)
        self.assertIsNone(_resolve_notebook("02.pptx"))
        self.assertIsNone(_resolve_notebook("../01.ppt"))

    def test_slides_section_and_grounding(self):
        section = get_notebook_section("钢结构/01.ppt", "1")
        self.assertIn("section", section)
        self.assertIn("受弯构件概述", section["section"])
        material = find_related_sections("受弯构件")
        self.assertIn("钢结构/01.ppt", material)


class PlatformCourseToolsTests(TestCase):
    """The assistant can see and read the in-app course library (published
    courses only) — user-reported: 离散微分几何 was invisible because the
    tool chain only scanned ClassLib files."""

    def setUp(self):
        from apps.accounts.models import User
        from apps.learning.models import Cell, Chapter, Course, Lesson

        instructor = User.objects.create_user(
            username='pt_teacher', email='pt@example.com',
            password='StrongPass123!', user_type='instructor')
        self.published = Course.objects.create(
            title='离散微分几何', slug='ddg', instructor=instructor,
            difficulty_level='advanced', is_published=True,
            description='离散曲面理论入门')
        chapter = Chapter.objects.create(
            course=self.published, title='第1章', order=1)
        self.lesson = Lesson.objects.create(
            chapter=chapter, title='曲面上的曲率', order=1,
            description='离散曲率算子', status='published')
        Cell.objects.create(lesson=self.lesson, cell_type='text', order=0,
                            data={'markdown': '## 平均曲率\n离散平均曲率是…'})
        Cell.objects.create(lesson=self.lesson, cell_type='code', order=1,
                            data={'source': 'import numpy as np'})
        self.draft = Course.objects.create(
            title='未发布的秘密课程', slug='secret', instructor=instructor,
            difficulty_level='beginner', is_published=False)

    def test_list_includes_published_courses_only(self):
        from .notebook_tools import list_notebooks
        result = list_notebooks()
        titles = {c['title'] for c in result['courses']}
        self.assertIn('离散微分几何', titles)
        self.assertNotIn('未发布的秘密课程', titles)
        ddg = [c for c in result['courses'] if c['title'] == '离散微分几何'][0]
        self.assertEqual(ddg['kind'], 'course')
        self.assertIn('曲面上的曲率', ddg['sections'][0])

    def test_course_digest(self):
        from .notebook_tools import get_course_digest
        result = get_course_digest('离散微分几何')
        self.assertIn('digest', result)
        self.assertIn('曲面上的曲率', result['digest'])
        self.assertIn('离散曲面理论入门', result['digest'])
        # draft courses are invisible — never readable via the assistant
        self.assertIn('error', get_course_digest('未发布的秘密课程'))
        self.assertIn('error', get_course_digest('不存在'))

    def test_course_section_reads_cells(self):
        from .notebook_tools import get_course_section
        result = get_course_section('离散微分几何', '曲面上的曲率')
        self.assertIn('section', result)
        self.assertIn('平均曲率', result['section'])
        self.assertIn('import numpy as np', result['section'])
        # by index too
        result = get_course_section('离散微分几何', '1')
        self.assertIn('平均曲率', result['section'])
        # unknown lesson → error + available list
        result = get_course_section('离散微分几何', '不存在的单元')
        self.assertIn('error', result)
        self.assertIn('曲面上的曲率', result['available_sections'][0])

    def test_tool_executor_dispatch(self):
        from .notebook_tools import execute_tool
        result = execute_tool('get_course_digest', {'course': '离散微分几何'})
        self.assertIn('digest', result)
        result = execute_tool('get_course_section', {'course': '离散微分几何'})
        self.assertIn('error', result)  # missing arg → TypeError → error


class ChatAIServiceToolLoopTests(TestCase):
    """Tool-use loop with a mocked Anthropic client."""

    def test_model_uses_tool_then_answers(self):
        fake = _FakeClient([
            # Round 1: model asks to list notebooks
            SimpleNamespace(content=[_tool_use_block('call_1', 'list_notebooks', {})]),
            # Round 2: model answers
            SimpleNamespace(content=[_text_block('根据资料，1.2 节讲的是标准数据类型。')]),
        ])
        service = ChatAIService(client=fake)
        result = service.generate_response('有哪些学习资料？')

        self.assertTrue(result['success'])
        self.assertTrue(result.get('tools_used'))
        self.assertIn('1.2 节', result['response'])

        # First API call must have advertised the tools
        first_call = fake.messages.calls[0]
        tool_names = {t['name'] for t in first_call['tools']}
        self.assertEqual(tool_names, {'list_notebooks', 'get_notebook_digest',
                                      'get_notebook_section',
                                      'get_course_digest', 'get_course_section'})
        # Second call must carry the tool result back
        second_messages = fake.messages.calls[1]['messages']
        self.assertTrue(any(
            m['role'] == 'user' and any(
                isinstance(c, dict) and c.get('type') == 'tool_result'
                for c in m['content']
            )
            for m in second_messages
        ))

    def test_section_tool_result_reaches_model(self):
        fake = _FakeClient([
            SimpleNamespace(content=[
                _tool_use_block('call_1', 'get_notebook_section',
                                {'filename': '第一课_基本数据结构.ipynb', 'section': '1.1'}),
            ]),
            SimpleNamespace(content=[_text_block('1.1 节介绍了数字常量。')]),
        ])
        service = ChatAIService(client=fake)
        result = service.generate_response('1.1 节讲了什么？')

        self.assertTrue(result['success'])
        second_call = fake.messages.calls[1]['messages']
        tool_result_content = next(
            c['content'] for m in second_call
            if m['role'] == 'user'
            for c in m['content']
            if isinstance(c, dict) and c.get('type') == 'tool_result'
        )
        self.assertIn('数字常量', tool_result_content)  # real notebook content

    def test_api_error_is_sanitized_in_production(self):
        class _Boom:
            def __init__(self):
                self.messages = _BoomMessages()

        class _BoomMessages:
            def create(self, **kwargs):
                raise RuntimeError('secret internal detail')

        with override_settings(DEBUG=False):
            service = ChatAIService(client=_Boom())
            result = service.generate_response('你好')
        self.assertFalse(result['success'])
        self.assertNotIn('secret internal detail', result['response'])

    def test_api_error_detail_shown_in_debug(self):
        class _Boom:
            def __init__(self):
                self.messages = _BoomMessages()

        class _BoomMessages:
            def create(self, **kwargs):
                raise RuntimeError('secret internal detail')

        with override_settings(DEBUG=True):
            service = ChatAIService(client=_Boom())
            result = service.generate_response('你好')
        self.assertFalse(result['success'])
        self.assertIn('secret internal detail', result['response'])


class InputLimitAndSuggestionsTests(TestCase):
    """T17/T18: message length cap and section-aware suggestions."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='chat_limiter', email='cl@example.com',
            password='StrongPass123!', user_type='student')

    def test_long_message_rejected(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('chat:send-message'),
            data=json.dumps({'message': 'x' * 5000}),
            content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('过长', response.json()['error'])

    def test_section_label_suggestion(self):
        from .ai_service import ChatAIService
        service = ChatAIService(client='sentinel')  # bypass client build
        response_text = '根据《第一课》的 1.2 标准数据类型 一节，列表是可变的……'
        suggestions = service._extract_suggestions(response_text, [])
        self.assertTrue(any('1.2' in s['title'] for s in suggestions))
        self.assertEqual(suggestions[0]['filename'],
                         'Python基础程序设计/第一课_基本数据结构.ipynb')


class ThinkingBlockCompatibilityTests(TestCase):
    """Reasoning models return ThinkingBlocks in the tool loop — they must
    be replayed safely, never treated as tool_use (regression for the
    'ThinkingBlock object has no attribute id' chat failure)."""

    def test_tool_loop_survives_thinking_blocks(self):
        def _thinking_block(text):
            return SimpleNamespace(type='thinking', thinking=text)  # no .id!

        fake = _FakeClient([
            # Round 1: thinking + tool_use together (deepseek-flash behaviour)
            SimpleNamespace(content=[
                _thinking_block('考虑查询资料…'),
                _tool_use_block('call_1', 'list_notebooks', {}),
            ]),
            # Round 2: thinking + final text
            SimpleNamespace(content=[
                _thinking_block('组织回答…'),
                _text_block('资料中有《第一课_基本数据结构.ipynb》。'),
            ]),
        ])
        service = ChatAIService(client=fake)
        result = service.generate_response('有哪些学习资料？')

        self.assertTrue(result['success'])
        self.assertIn('第一课', result['response'])
        # the assistant turn replay must include the thinking block correctly
        second_call = fake.messages.calls[1]
        assistant_turn = next(
            m for m in second_call['messages'] if m['role'] == 'assistant')
        types = {c.get('type') for c in assistant_turn['content']}
        self.assertEqual(types, {'thinking', 'tool_use'})
        self.assertNotIn('id', next(
            c for c in assistant_turn['content'] if c.get('type') == 'thinking'))


class HistorySummarizationTests(TestCase):
    """Long conversations summarize older turns instead of dropping context."""

    def test_older_turns_summarized_into_system_prompt(self):
        from unittest import mock as _mock

        history = [
            {'role': 'user', 'content': f'q{i}'} for i in range(25)
        ]
        fake = _FakeClient([
            SimpleNamespace(content=[_text_block('回答')]),
        ])
        with _mock.patch('apps.ai_agents.harness.HarnessCore.call',
                         return_value='要点：用户在学习列表与字典。') as summarize:
            service = ChatAIService(client=fake)
            result = service.generate_response('继续问', history)
            self.assertTrue(result['success'])
            # summarization requested once for the older 5 messages
            self.assertTrue(summarize.called)
            # only the recent 20 + current message were sent to the model
            sent = fake.messages.calls[0]['messages']
            self.assertEqual(len(sent), 21)
            # the summary landed in the system prompt
            self.assertIn('更早对话的摘要', fake.messages.calls[0]['system'])

    def test_short_conversation_not_summarized(self):
        from unittest import mock as _mock

        fake = _FakeClient([
            SimpleNamespace(content=[_text_block('回答')]),
        ])
        with _mock.patch('apps.ai_agents.harness.HarnessCore.call') as summarize:
            service = ChatAIService(client=fake)
            service.generate_response('hi', [{'role': 'user', 'content': 'x'}])
            self.assertFalse(summarize.called)
