"""CourseSkill — AI course generation pipeline (outline → per-lesson content).

Roles: planner (outline, chapter plans, cell structures) / worker (cell
content). Grounds in ClassLib material when ``source_material`` is provided
(callers obtain it via ``notebook_tools.find_related_sections``).

The outline is requested in **batches** (``outline_batch_size`` chapters per
planner call, merged in order). A single request for a long outline gets cut
off by the model's output budget; the harness JSON salvage then returns the
first *chapter* object instead of the ``{"chapters": [...]}`` wrapper, which
used to make the whole pipeline report success on an EMPTY outline (silent
failure, user-reported 2026-09-18). Batches keep every response short, and
:func:`_normalize_outline` turns any salvageable shape into a chapter list.
Each batch is told which chapters the previous batches already designed, so a
10-chapter course is one coherent syllabus instead of two overlapping halves
(live run 2026-09-18: chapters 6-7 duplicated 3-4). A batch that still comes
back truncated (the planner's thinking spends part of the output budget) is
topped up: the missing chapters are requested again until the count is met or
a round adds nothing new.

Lessons per chapter is a first-class knob: ``min/max_lessons_per_chapter``
give the auto range, and ``run(lessons_per_chapter=N)`` pins an exact count
for one course (create-form choice). Chapters outside that range are dropped
and the batch is re-asked (``outline_repair_attempts``).

``max_lessons`` caps how many lessons get AI-written cells in one run; it
never removes chapters or lessons from the returned structure.
"""

import logging

from ..harness import HarnessCore
from ..skill_config import skill_params
from .base import Skill

logger = logging.getLogger(__name__)

#: Hard cap on lessons generated in one run (cost control).
_OUTLINE_SYSTEM = (
    'You are an expert curriculum designer for a Python teaching platform. '
    'Return JSON only.')

_OUTLINE_CONTRACT = """
Return JSON ONLY:
{"chapters": [{"title": "第1章 ...", "description": "one-line summary",
               "lessons": [{"title": "1.1 ...", "description": "one-line goal"}]}]}

Rules: lessons use X.Y numbering matching their chapter; __LESSON_RULE__;
progressive difficulty; Chinese titles; keep every description to one short
line (the JSON must stay complete — never run past your output budget).
"""

#: Hard bounds for lessons per chapter (mirrors the create-form select).
_MIN_LESSON_FLOOR = 1
_MAX_LESSON_CEILING = 6


def _outline_contract(lessons_min: int, lessons_max: int) -> str:
    """Outline contract with the requested lessons-per-chapter rule filled in.

    ``.replace`` instead of an f-string: the contract embeds literal JSON
    braces, which an f-string would require doubling.
    """
    rule = (f'exactly {lessons_min} lessons per chapter'
            if lessons_min == lessons_max
            else f'{lessons_min}-{lessons_max} lessons per chapter')
    return _OUTLINE_CONTRACT.replace('__LESSON_RULE__', rule)


def _lesson_rule(lessons_min: int, lessons_max: int) -> str:
    """The rule as stated inside the repair prompt."""
    return (f'exactly {lessons_min}' if lessons_min == lessons_max
            else f'{lessons_min}-{lessons_max}')


def _normalize_outline(parsed) -> list:
    """Coerce a planner answer into a list of chapter dicts.

    Accepts ``{"chapters": [...]}``, a bare list of chapters, or a single
    chapter object (what the harness JSON salvage returns when a response is
    truncated mid-array) — the shape that used to be dropped silently.
    """
    if isinstance(parsed, dict):
        chapters = parsed.get('chapters')
        if isinstance(chapters, list):
            return [c for c in chapters if isinstance(c, dict)]
        if parsed.get('lessons') or parsed.get('title'):
            return [parsed]  # salvaged single chapter
        return []
    if isinstance(parsed, list):
        return [c for c in parsed if isinstance(c, dict)]
    return []


def _has_lessons(chapter: dict) -> bool:
    lessons = chapter.get('lessons')
    return isinstance(lessons, list) and any(
        isinstance(lesson, dict) and (lesson.get('title') or lesson.get('description'))
        for lesson in lessons)


def _lesson_count(chapter: dict) -> int:
    lessons = chapter.get('lessons')
    if not isinstance(lessons, list):
        return 0
    return len([lesson for lesson in lessons if isinstance(lesson, dict)])


def _lesson_range(params: dict, lessons_per_chapter) -> tuple:
    """Effective (min, max) lessons per chapter.

    ``lessons_per_chapter`` > 0 pins an exact count (per-course choice from
    the create form); 0 keeps the configured auto range.
    """
    try:
        fixed = int(lessons_per_chapter or 0)
    except (TypeError, ValueError):
        fixed = 0
    if fixed:
        fixed = max(_MIN_LESSON_FLOOR, min(fixed, _MAX_LESSON_CEILING))
        return fixed, fixed
    lo = max(_MIN_LESSON_FLOOR, int(params.get('min_lessons_per_chapter', 2)))
    hi = max(lo, min(int(params.get('max_lessons_per_chapter', 4)),
                     _MAX_LESSON_CEILING))
    return lo, hi

_STRUCTURE_PROMPT = """Plan a Jupyter lesson as 6-10 cells. Return JSON ONLY:
{"cells": [{"type": "text"|"code", "title": "short Chinese title"}]}
Order: intro → concepts → code examples interleaved → summary."""


class CourseSkill(Skill):
    name = 'course_generation'
    description = 'AI 生成完整课程：大纲 → 章节规划 → 逐单元两阶段内容'

    def __init__(self):
        # NOTE: the skill's config key is 'course_design' (skill_config
        # DEFAULTS) — deliberately different from self.name; keep them in
        # sync with the module docstring of skill_config.py.
        self.params = skill_params('course_design')

    def run(self, topic, difficulty='beginner', chapter_count=3,
            source_material='', with_content=True,
            lessons_per_chapter=0) -> dict:
        """Generate a full course structure with optional lesson content.

        Args:
            lessons_per_chapter: 0 = auto range from the skill knobs
                (``min/max_lessons_per_chapter``), N = every chapter gets
                exactly N lessons.

        Returns:
            {'chapters': [{'title', 'description',
                           'lessons': [{'title', 'description', 'cells': [...]}]}]}

        Raises:
            RuntimeError: the planner produced no usable chapter structure —
            callers must surface this instead of saving an empty course.
        """
        lessons_min, lessons_max = _lesson_range(self.params,
                                                 lessons_per_chapter)
        chapters = self._outline(topic, difficulty, chapter_count,
                                 source_material, lessons_min, lessons_max)

        # ``max_lessons`` is a CONTENT budget (cell generation is the costly
        # part), not a structural one: chapters past the budget keep their
        # lessons and simply come back without cells. Dropping the chapter
        # instead made an asked-for 10-chapter course quietly arrive with 8
        # (live run 2026-09-18: 10 chapters × 4 lessons vs max_lessons=30).
        content_budget = max(1, int(self.params['max_lessons']))
        result_chapters = []
        total_lessons = 0
        content_lessons = 0
        for chapter_index, chapter in enumerate(chapters):
            lessons = chapter.get('lessons', [])
            result_lessons = []
            for lesson_index, lesson in enumerate(lessons):
                title = (lesson.get('title')
                         or f'{chapter_index + 1}.{lesson_index + 1}')
                cells = []
                if with_content and content_lessons < content_budget:
                    cells = self._lesson_cells(title, difficulty, source_material)
                    content_lessons += 1
                result_lessons.append({
                    'title': title,
                    'description': lesson.get('description', ''),
                    'cells': cells,
                })
                total_lessons += 1
            if result_lessons:
                result_chapters.append({
                    'title': chapter.get('title') or f'第{chapter_index + 1}章',
                    'description': chapter.get('description', ''),
                    'lessons': result_lessons,
                })
        if not result_chapters:
            raise RuntimeError('AI 未能生成可用的章节结构（大纲为空）')
        if with_content and content_lessons < total_lessons:
            logger.warning(
                'content budget (%d lessons) reached — %d of %d lessons kept '
                'without cells', content_budget, total_lessons - content_lessons,
                total_lessons)
        return {'chapters': result_chapters, 'lesson_count': total_lessons,
                'content_lesson_count': content_lessons}

    # -- outline: batched planner calls, each one short enough to complete --

    def describe(self, title, difficulty='beginner', structure='',
                 grounding='', instruction='') -> dict:
        """Generate a course description (课程简介) from the course's REAL
        structure — the course settings editor's AI 生成简介 backend.

        The description is grounded in the chapter/lesson structure (never
        inventing topics the course does not have) plus optional ClassLib/
        uploaded material and an optional instructor instruction.
        """
        params = self.params
        prompt = (
            f'Write a course description (课程简介) for a course named '
            f'"{title}" ({difficulty} level). 2-4 sentences, Chinese, plain '
            f'text — no markdown headings, lists or line breaks. Highlight '
            f'what students will learn and who the course is for.\n\n'
            f'课程结构（章节与单元——简介必须只反映这些内容，不得虚构）:\n'
            f'{structure or "（暂无章节）"}\n\n')
        if grounding:
            prompt += f'课程素材（接地）:\n{grounding[:1200]}\n\n'
        if instruction:
            prompt += f'教师补充要求:\n{instruction}\n\n'
        try:
            result = HarnessCore.call(
                prompt, role='worker',
                system_prompt='You are a curriculum designer writing course '
                              'catalogue descriptions. Plain text only.',
                temperature=params['outline_temperature'],
                max_tokens=600)
        except Exception as e:
            logger.warning('course description generation failed: %s', e)
            return {'content': '', 'error': str(e)[:200]}
        return {'content': (result or '').strip()}

    def _outline(self, topic, difficulty, chapter_count, source_material,
                 lessons_min, lessons_max) -> list:
        """Chapters 1..chapter_count, requested in batches and merged in order.

        A batch can still come back truncated (the planner is a reasoning
        model, so its thinking spends part of the output budget): the salvage
        then yields fewer chapters than asked. Rather than accept a 6-of-10
        outline, keep asking for the missing chapters — each round is told
        what the syllabus already covers — until the count is met or a round
        returns nothing at all (bounded: every round adds ≥1 chapter).
        """
        params = self.params
        batch_size = max(1, int(params.get('outline_batch_size', 5)))
        outline = []
        seen = set()
        while len(outline) < chapter_count:
            start = len(outline)
            count = min(batch_size, chapter_count - start)
            batch = self._outline_batch(
                topic, difficulty, start, count, chapter_count,
                source_material, params, lessons_min, lessons_max,
                # Later batches must know what earlier ones already covered,
                # or they re-invent the same topics (live run 2026-09-18:
                # chapters 6-7 duplicated 3-4 verbatim).
                designed=[c.get('title') for c in outline if c.get('title')])
            # A model that ignores the syllabus and repeats itself must not
            # be allowed to pad the course with duplicate chapters.
            fresh = [c for c in batch
                     if (c.get('title') or '').strip() not in seen]
            if not fresh:
                break   # no progress — stop instead of looping forever
            outline.extend(fresh)
            seen.update((c.get('title') or '').strip() for c in fresh)
        if not outline:
            raise RuntimeError(
                'AI 未能生成课程大纲（模型未返回可用的章节结构），请重试或减少章节数')
        if len(outline) < chapter_count:
            logger.warning('outline short: %d of %d chapters returned',
                           len(outline), chapter_count)
        return outline[:chapter_count]

    def _outline_batch(self, topic, difficulty, start, count, total,
                       source_material, params,
                       lessons_min, lessons_max, designed=()) -> list:
        """One planner call for chapters ``start+1 .. start+count``."""
        base = (
            f"Design chapters {start + 1}-{start + count} of a {total}-chapter "
            f"{difficulty} level course on '{topic}'. Focus on practical Python.\n"
            f"Number these chapters 第{start + 1}章 … 第{start + count}章 and "
            f"their lessons {start + 1}.1, {start + 1}.2 …\n"
            f"{_outline_contract(lessons_min, lessons_max)}")
        if designed:
            base += ('\nThese chapters are already designed for this course — '
                     'continue the syllabus, do NOT repeat or overlap their '
                     'topics:\n' + '; '.join(designed) + '\n')
        if source_material:
            base += (
                "\n\nGround the outline in this teaching material (cover its "
                f"key points):\n{source_material[:3000]}")

        attempts = max(0, int(params.get('outline_repair_attempts', 1)))
        for attempt in range(attempts + 1):
            prompt = base
            if attempt:
                prompt = (
                    f'Your previous answer was unusable (truncated, or chapters '
                    f'without enough lessons). Return the JSON again: at most '
                    f'{count} chapters, EVERY chapter with '
                    f'{_lesson_rule(lessons_min, lessons_max)} lessons, short '
                    f'descriptions, no prose.\n\n{base}')
            try:
                parsed = HarnessCore.call(
                    prompt, role='planner', system_prompt=_OUTLINE_SYSTEM,
                    temperature=params['outline_temperature'],
                    max_tokens=params.get('outline_batch_max_tokens', 3000),
                    json_mode=True)
            except Exception as e:
                logger.warning('outline batch %d-%d failed: %s',
                               start + 1, start + count, e)
                continue
            chapters = [c for c in _normalize_outline(parsed)
                        if _has_lessons(c)
                        and lessons_min <= _lesson_count(c) <= lessons_max]
            # Drop already-designed chapters BEFORE honouring ``count``: a
            # model that re-lists the whole syllabus together with its
            # continuation would otherwise fill the slice with repeats and
            # the fresh chapters at the tail would be thrown away.
            if designed:
                known = {d.strip() for d in designed if d}
                chapters = [c for c in chapters
                            if (c.get('title') or '').strip() not in known]
            if chapters:
                return chapters[:count]
            logger.warning(
                'outline batch %d-%d unusable (attempt %d) — repairing',
                start + 1, start + count, attempt + 1)
        return []

    # -- lesson content: two-phase (structure → per-cell short requests) ----

    def _lesson_cells(self, lesson_title, difficulty, source_material) -> list:
        prompt = f"Lesson topic: {lesson_title}（{difficulty}）\n\n{_STRUCTURE_PROMPT}"
        try:
            structure = HarnessCore.call(
                prompt, role='worker',
                system_prompt=_OUTLINE_SYSTEM,
                temperature=self.params['content_temperature'],
                max_tokens=self.params['outline_max_tokens'], json_mode=True)
        except Exception as e:
            logger.warning('cell structure request failed: %s — using markdown fallback', e)
            return self._fallback_cells(lesson_title, difficulty, source_material)

        if isinstance(structure, dict):
            structure = structure.get('cells', [])
        structure = [
            c for c in structure
            if isinstance(c, dict) and c.get('type') in ('text', 'code') and c.get('title')
        ][:self.params['max_cells_per_lesson']]
        if not structure:
            return self._fallback_cells(lesson_title, difficulty, source_material)

        cells = []
        for cell in structure:
            content = self._cell_content(lesson_title, cell, source_material)
            if content:
                cells.append({'type': cell['type'], 'content': content})
        return cells

    def _cell_content(self, lesson_title, cell, source_material) -> str:
        if cell['type'] == 'code':
            instruction = ('Write ONLY the runnable Python code for this cell '
                           '(no fences, no explanation).')
        else:
            instruction = ('Write ONLY the markdown content (no fences): '
                           'headings, lists, inline code; LaTeX $...$ allowed.')
        prompt = (f'Lesson: {lesson_title} | Cell: {cell["title"]} ({cell["type"]})\n'
                  f'{instruction}')
        if source_material:
            prompt += f'\n\nGround it in:\n{source_material[:2000]}'
        try:
            content = HarnessCore.call(
                prompt, role='worker',
                system_prompt='You are a Python instructor writing notebook '
                              'cells. Output the cell content only.',
                temperature=self.params['content_temperature'],
                max_tokens=self.params['content_max_tokens'])
        except Exception as e:
            logger.warning('cell %r failed: %s', cell.get('title'), e)
            return ''
        if cell['type'] == 'code':
            content = content.replace('```python', '').replace('```', '').strip()
        return content.strip()

    def _fallback_cells(self, lesson_title, difficulty, source_material) -> list:
        """One plain-markdown request split into cells (last resort)."""
        prompt = (
            f'Write a complete Chinese Markdown lesson on {lesson_title}'
            f'（{difficulty}）: ## 学习目标, ## 讲解, ## 代码示例 (```python '
            f'fences), ## 小结.')
        if source_material:
            prompt += f'\n\nGround it in:\n{source_material[:2500]}'
        try:
            text = HarnessCore.call(
                prompt, role='worker',
                system_prompt='You are a Python instructor. Markdown only.',
                temperature=self.params['deep_content_temperature'],
                max_tokens=self.params['deep_content_max_tokens'])
        except Exception:
            return []
        return _markdown_to_cells(text)


def _markdown_to_cells(text: str) -> list:
    """Split markdown into cells on ``` fences (code vs text)."""
    cells, buf, mode = [], [], 'text'

    def flush():
        content = '\n'.join(buf).strip()
        if content:
            cells.append({'type': mode, 'content': content})
        buf.clear()

    for line in (text or '').split('\n'):
        if line.strip().startswith('```'):
            flush()
            mode = 'code' if mode == 'text' else 'text'
            continue
        buf.append(line)
    flush()
    return cells
