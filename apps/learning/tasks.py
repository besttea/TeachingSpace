"""Celery tasks for the learning app — AI lesson generation off the request thread."""

import logging

from django.core.cache import cache
from django.urls import reverse

from celery import shared_task

from apps.core.notifications import notify_task

logger = logging.getLogger(__name__)

_STATUS_TTL = 3600
_MAX_RETRIES = 2  # OPTIMIZATION_PLAN 2.3: retry + exponential backoff


def _retry_countdown(retries: int) -> int:
    """Exponential backoff: 5s, 10s (capped at 120s)."""
    return min(120, 5 * 2 ** retries)


def _status_key(lesson_id):
    return f'lesson_gen_status:{lesson_id}'


def lesson_gen_status(lesson_id) -> dict:
    return cache.get(_status_key(lesson_id)) or {'status': 'none'}


def _design_status_key(course_id):
    return f'course_design_status:{course_id}'


def course_design_status(course_id) -> dict:
    return cache.get(_design_status_key(course_id)) or {'status': 'none'}


def _kp_status_key(course_id):
    return f'kp_extract_status:{course_id}'


def kp_extract_status(course_id) -> dict:
    return cache.get(_kp_status_key(course_id)) or {'status': 'none'}


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def design_course_outline_task(self, course_id: int, chapter_count: int = 3,
                               lessons_per_chapter: int = 0):
    """AI-design a course outline (planner role) and create chapters+lessons.

    Runs after the course row exists; the create flow redirects to the
    outline page which polls course_design_status. The instructor picks
    the chapter count on the create form (1-10) and, optionally, an exact
    lessons-per-chapter count (0 = let the skill's auto range decide).
    Retried with exponential backoff on transient failures
    (OPTIMIZATION_PLAN 2.3).
    """
    from apps.learning.models import Chapter, Course, Lesson

    course = Course.objects.filter(pk=course_id).first()
    if course is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(course.instructor)

    try:
        lessons_per_chapter = max(0, min(int(lessons_per_chapter or 0), 6))
    except (TypeError, ValueError):
        lessons_per_chapter = 0

    cache.set(_design_status_key(course_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from apps.ai_agents.skills import CourseSkill
        from apps.chat.notebook_tools import course_source, find_related_sections

        # Grounding is pinned to the course's chosen notebook when it has one
        # (deterministic source), else auto-matched across ClassLib.
        source_material = find_related_sections(
            course.title, source_notebook=course_source(course) or None)
        outline = CourseSkill().run(
            topic=course.title,
            difficulty=course.difficulty_level,
            chapter_count=max(1, min(chapter_count, 10)),
            source_material=source_material,
            with_content=False,
            lessons_per_chapter=lessons_per_chapter,
        )

        # Atomic so a failed attempt cannot leave partial chapters behind
        # (retries would otherwise duplicate rows).
        from django.db import transaction
        with transaction.atomic():
            for chapter_index, chapter_data in enumerate(outline.get('chapters', [])):
                chapter = Chapter.objects.create(
                    course=course,
                    title=chapter_data.get('title') or f'第{chapter_index + 1}章',
                    description=chapter_data.get('description', ''),
                    order=chapter_index,
                )
                for lesson_index, lesson_data in enumerate(chapter_data.get('lessons', [])):
                    Lesson.objects.create(
                        chapter=chapter,
                        title=lesson_data.get('title') or f'课程单元 {lesson_index + 1}',
                        description=lesson_data.get('description', ''),
                        status='draft',
                        order=lesson_index,
                    )

        # Publish what the DATABASE holds, never what we think we wrote: a
        # rolled-back write once produced "done" on an empty outline, and the
        # instructor saw a silent failure (user-reported 2026-09-18).
        chapters_created = course.chapters.count()
        lessons_created = Lesson.objects.filter(chapter__course=course).count()
        if not chapters_created:
            raise RuntimeError('AI 未能生成可用的章节结构（大纲为空），请重试或将章节数调小')

        cache.set(_design_status_key(course_id), {
            'status': 'done',
            'chapters': chapters_created,
            'lessons': lessons_created,
            'grounded': bool(source_material),
        }, _STATUS_TTL)
        notify_task(course.instructor,
                    f'课程「{course.title}」AI 大纲生成完成'
                    f'（{chapters_created} 章 / {lessons_created} 单元）',
                    link=reverse('learning:instructor-course-outline',
                                 args=[course.slug]))
    except Exception as e:
        logger.warning('course design attempt %s failed: %s', self.request.retries + 1, e)
        # Eager mode has no broker: a retry would just propagate the Retry
        # exception into the calling view. Retries only exist with a broker.
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_design_status_key(course_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('course design failed for course %s after retries', course_id)
        cache.set(_design_status_key(course_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(course.instructor,
                    f'课程「{course.title}」AI 大纲生成失败：{str(e)[:120]}',
                    link=reverse('learning:instructor-course-outline',
                                 args=[course.slug]))


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def generate_lesson_cells_task(self, lesson_id: int):
    """Generate a lesson's cells (two-phase harness pipeline) and save them.

    Progress is published to the cache for frontend polling; eager mode
    (dev default) runs this inline. Retried with exponential backoff on
    transient failures (OPTIMIZATION_PLAN 2.3).
    """
    from apps.learning.models import Cell, Lesson

    lesson = Lesson.objects.filter(pk=lesson_id).first()
    if lesson is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(lesson.chapter.course.instructor)

    cache.set(_status_key(lesson_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from apps.ai_agents.learning_agent import LearningAgent
        from apps.chat.notebook_tools import course_source, find_related_sections

        query = f'{lesson.chapter.course.title} {lesson.title}'
        source_material = find_related_sections(
            query,
            source_notebook=course_source(lesson.chapter.course) or None)
        generated = LearningAgent().generate_lesson_content(
            topic=lesson.title,
            difficulty=lesson.chapter.course.difficulty_level,
            include_code=True,
            source_material=source_material,
        )
        cells = generated.get('cells', [])

        from django.db import transaction
        with transaction.atomic():
            lesson.cells.all().delete()
            for order, cell in enumerate(cells):
                cell_type = cell.get('type')
                content = cell.get('content', '')
                if cell_type == 'code':
                    Cell.objects.create(
                        lesson=lesson, cell_type='code', order=order,
                        data={'source': content, 'output': '',
                              'execution_count': 0})
                else:
                    Cell.objects.create(
                        lesson=lesson, cell_type='text', order=order,
                        data={'markdown': content})

        from apps.core.cache_utils import bump_content_version
        bump_content_version()

        cache.set(_status_key(lesson_id), {
            'status': 'done',
            'cell_count': len(cells),
            'grounded': bool(source_material),
        }, _STATUS_TTL)
        notify_task(lesson.chapter.course.instructor,
                    f'课程单元「{lesson.title}」AI 生成完成（{len(cells)} 个单元格）',
                    link=reverse('learning:lesson-edit', args=[lesson.id]))
    except Exception as e:
        logger.warning('lesson generation attempt %s failed: %s', self.request.retries + 1, e)
        # Eager mode has no broker: a retry would just propagate the Retry
        # exception into the calling view. Retries only exist with a broker.
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_status_key(lesson_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('lesson generation failed for lesson %s after retries', lesson_id)
        cache.set(_status_key(lesson_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(lesson.chapter.course.instructor,
                    f'课程单元「{lesson.title}」AI 生成失败：{str(e)[:120]}',
                    link=reverse('learning:lesson-edit', args=[lesson.id]))


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def extract_knowledge_points_task(self, course_id: int):
    """AI-extract knowledge points from a course — one worker request per
    SECTION (小节/课程单元), not per chapter (user feedback 2026-12-03:
    每章每个小节都要总结; chapter-level extraction missed finer points).

    Grounding chain per section: the section's text cells → ClassLib
    related sections (find_related_sections) → autonomous model knowledge
    when neither exists. A chapter with NO sections falls back to one
    chapter-level call (autonomous by chapter title) so every 章/小节 is
    covered. Near-duplicates of existing points are skipped. Progress is
    published to the cache (kp_extract_status:<course_id>).
    """
    from apps.learning.models import Course, KnowledgePoint

    course = Course.objects.filter(pk=course_id).first()
    if course is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(course.instructor)

    cache.set(_kp_status_key(course_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from django.db import IntegrityError, transaction

        from apps.ai_agents.skills import KnowledgeSkill
        from apps.ai_agents.skill_config import skill_params
        from apps.ai_agents.skills.text_similarity import is_near_duplicate
        from apps.chat.notebook_tools import course_source, find_related_sections

        params = skill_params('knowledge_extraction')
        skill = KnowledgeSkill()
        chapters = list(course.chapters.all().prefetch_related('lessons__cells')
                        .order_by('order'))

        existing_titles = list(course.knowledge_points.values_list(
            'title', flat=True))
        created = 0
        duplicates = 0
        sections_processed = 0
        chapters_processed = 0

        def _lesson_text(lesson) -> str:
            parts = []
            for cell in lesson.cells.all().order_by('order'):
                if cell.cell_type == 'text':
                    markdown = (cell.data or {}).get('markdown', '')
                    if markdown:
                        parts.append(markdown)
            return '\n\n'.join(parts).strip()

        for chapter in chapters:
            lessons = list(chapter.lessons.all().order_by('order'))
            # (section title, text, owning chapter)
            if not lessons:
                sections = [(chapter.title, '', chapter)]
            else:
                sections = [(lesson.title, _lesson_text(lesson), chapter)
                            for lesson in lessons]
            chapter_ok = False

            for section_title, section_text, chapter_obj in sections:
                source_material = ''
                if len(section_text) < 200:
                    # thin or empty section content — ground in ClassLib first
                    source_material = find_related_sections(
                        f'{course.title} {chapter.title} {section_title}',
                        source_notebook=course_source(course) or None)

                try:
                    points = skill.extract(
                        section_title, section_text, source_material)
                except Exception as e:
                    logger.warning('section %r extraction failed: %s',
                                   section_title, e)
                    continue
                sections_processed += 1
                chapter_ok = True

                for point in points:
                    title = point['title']
                    if params['dedup_enabled'] and is_near_duplicate(
                            title, existing_titles, params['dedup_threshold']):
                        duplicates += 1
                        continue
                    try:
                        with transaction.atomic():
                            KnowledgePoint.objects.create(
                                course=course,
                                chapter=chapter_obj,
                                title=title,
                                description=point['description'],
                                difficulty=point['difficulty'],
                                order=(course.knowledge_points.count()
                                       + created + duplicates + 1),
                                created_by=course.instructor,
                            )
                        created += 1
                        existing_titles.append(title)
                    except IntegrityError:
                        duplicates += 1

            if chapter_ok:
                chapters_processed += 1

        cache.set(_kp_status_key(course_id), {
            'status': 'done',
            'points_created': created,
            'chapters_processed': chapters_processed,
            'sections_processed': sections_processed,
            'duplicates_skipped': duplicates,
        }, _STATUS_TTL)
        notify_task(course.instructor,
                    f'课程「{course.title}」知识点提炼完成'
                    f'（新增 {created}，跳过重复 {duplicates}）',
                    link=reverse('learning:instructor-course-manage',
                                 args=[course.slug]))
    except Exception as e:
        logger.warning('kp extraction attempt %s failed: %s',
                       self.request.retries + 1, e)
        # Eager mode has no broker: a retry would just propagate the Retry
        # exception into the calling view. Retries only exist with a broker.
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_kp_status_key(course_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('kp extraction failed for course %s after retries',
                         course_id)
        cache.set(_kp_status_key(course_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(course.instructor,
                    f'课程「{course.title}」知识点提炼失败：{str(e)[:120]}',
                    link=reverse('learning:instructor-course-manage',
                                 args=[course.slug]))


def _prereq_status_key(course_id):
    return f'prereq_status:{course_id}'


def prereq_status(course_id) -> dict:
    return cache.get(_prereq_status_key(course_id)) or {'status': 'none'}


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def suggest_prereqs_task(self, course_id: int):
    """AI-suggest prerequisite pairs among a course's knowledge points.

    SUGGESTS ONLY (plan v3 1.3, 人工确认制): pairs are published to the
    cache for instructor review; each pair is applied by a separate
    confirmed POST (course_prereq_apply), which also rejects cycles.
    """
    from apps.learning.models import Course

    course = Course.objects.filter(pk=course_id).first()
    if course is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(course.instructor)

    cache.set(_prereq_status_key(course_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from apps.ai_agents.skills import PrereqSkill

        kps = list(course.knowledge_points.select_related('chapter')
                   .order_by('order', 'id'))
        titles = {kp.id: kp.title for kp in kps}
        pairs = PrereqSkill().run([
            {'id': kp.id, 'title': kp.title, 'description': kp.description,
             'chapter_title': kp.chapter.title if kp.chapter else ''}
            for kp in kps])['pairs']

        cache.set(_prereq_status_key(course_id), {
            'status': 'done',
            'pairs': [
                {'after': a, 'after_title': titles.get(a, ''),
                 'before': b, 'before_title': titles.get(b, '')}
                for a, b in pairs
            ],
        }, _STATUS_TTL)
        notify_task(course.instructor,
                    f'课程「{course.title}」前置关系建议完成'
                    f'（{len(pairs)} 对，待你确认）',
                    link=reverse('learning:instructor-course-manage',
                                 args=[course.slug]))
    except Exception as e:
        logger.warning('prereq suggestion attempt %s failed: %s',
                       self.request.retries + 1, e)
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_prereq_status_key(course_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('prereq suggestion failed for course %s after retries',
                         course_id)
        cache.set(_prereq_status_key(course_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(course.instructor,
                    f'课程「{course.title}」前置关系建议失败：{str(e)[:120]}',
                    link=reverse('learning:instructor-course-manage',
                                 args=[course.slug]))


def _cell_video_status_key(cell_id):
    return f'cell_video_status:{cell_id}'


def cell_video_status(cell_id) -> dict:
    return cache.get(_cell_video_status_key(cell_id)) or {'status': 'none'}


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def generate_cell_video_task(self, cell_id: int, topic: str):
    """Text-to-animation for a video cell: VideoSkill (Doubao Seedance
    direct, or a Manim script rendered locally) -> fill the cell's url +
    create a Video record."""
    from apps.learning.models import Cell, Video

    cell = Cell.objects.filter(pk=cell_id).first()
    if cell is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(cell.lesson.chapter.course.instructor)

    cache.set(_cell_video_status_key(cell_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from apps.ai_agents.skills import VideoSkill
        from apps.ai_agents.skill_config import skill_params
        from apps.video_generator.manim_engine import render_script

        params = skill_params('video_generation')
        result = VideoSkill().run(
            topic,
            difficulty=cell.lesson.chapter.course.difficulty_level,
            duration=params['default_duration'])

        if result.get('backend') == 'doubao_seedance':
            # Seedance already produced (and saved) the video file itself —
            # no Manim render involved. VideoSkill falls back to the Manim
            # path internally, so an unsuccessful result here means the
            # skill was mocked or its contract changed; fail loudly.
            if not result.get('success'):
                raise ValueError(result.get('error', '豆包 Seedance 视频生成失败'))
            cell.data['url'] = result['url']
            cell.data['source_type'] = 'doubao_seedance'
            cell.data['caption'] = topic[:200]
            cell.save()

            Video.objects.create(
                lesson=cell.lesson, cell=cell, title=topic[:200],
                source_type='doubao_seedance', video_file=result['path'],
                generation_status='completed')

            cache.set(_cell_video_status_key(cell_id), {
                'status': 'done',
                'url': result['url'],
                'duration_ms': result.get('duration_ms'),
                'source_type': 'doubao_seedance',
            }, _STATUS_TTL)
            notify_task(cell.lesson.chapter.course.instructor,
                        f'视频「{topic[:40]}」生成完成（豆包 Seedance）',
                        link=reverse('learning:lesson-edit',
                                     args=[cell.lesson.id]))
            return

        script = result.get('script', '')
        if not script:
            raise ValueError('AI 未能生成有效的 Manim 脚本')

        rendered = render_script(
            script, quality=params['render_quality'],
            timeout=params['render_timeout'])
        if not rendered.get('success'):
            raise ValueError(rendered.get('error', '渲染失败'))

        video_path = rendered['video_path']
        from django.conf import settings
        import os
        rel = os.path.relpath(video_path, settings.MEDIA_ROOT).replace(os.sep, '/')
        url = f'{settings.MEDIA_URL}{rel}'

        cell.data['url'] = url
        cell.data['source_type'] = 'manim_generated'
        cell.data['caption'] = topic[:200]
        cell.save()

        Video.objects.create(
            lesson=cell.lesson, cell=cell, title=topic[:200],
            source_type='manim_generated', manim_script=script,
            generation_status='completed')
        Video.objects.filter(lesson=cell.lesson, cell=cell).update(
            video_file=rel)

        cache.set(_cell_video_status_key(cell_id), {
            'status': 'done',
            'url': url,
            'duration_ms': rendered.get('duration_ms'),
            'source_type': 'manim_generated',
        }, _STATUS_TTL)
        notify_task(cell.lesson.chapter.course.instructor,
                    f'视频「{topic[:40]}」生成完成（Manim 动画）',
                    link=reverse('learning:lesson-edit', args=[cell.lesson.id]))
    except Exception as e:
        logger.warning('cell video attempt %s failed: %s',
                       self.request.retries + 1, e)
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_cell_video_status_key(cell_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('cell video failed for cell %s after retries', cell_id)
        cache.set(_cell_video_status_key(cell_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(cell.lesson.chapter.course.instructor,
                    f'视频「{topic[:40]}」生成失败：{str(e)[:120]}',
                    link=reverse('learning:lesson-edit', args=[cell.lesson.id]))


def _cell_manim_status_key(cell_id):
    return f'cell_manim_status:{cell_id}'


def cell_manim_status(cell_id) -> dict:
    return cache.get(_cell_manim_status_key(cell_id)) or {'status': 'none'}


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def render_cell_manim_task(self, cell_id: int, script: str):
    """Manim 动画单元格：渲染用户编写/粘贴（或 AI 生成）的 Manim 程序为
    视频并回填 cell.data['url']——纯本地渲染，无 AI 调用。"""
    from apps.learning.models import Cell, Video

    cell = Cell.objects.filter(pk=cell_id).first()
    if cell is None:
        return

    cache.set(_cell_manim_status_key(cell_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from apps.video_generator.script_validator import validate_script
        from apps.video_generator.manim_engine import render_script
        from apps.ai_agents.skill_config import skill_params

        problems = validate_script(script or '')
        if problems:
            raise ValueError('脚本校验失败: ' + '; '.join(problems[:3]))

        params = skill_params('video_generation')
        rendered = render_script(
            script, quality=params['render_quality'],
            timeout=params['render_timeout'])
        if not rendered.get('success'):
            raise ValueError(rendered.get('error', '渲染失败'))

        import os
        from django.conf import settings
        video_path = rendered['video_path']
        rel = os.path.relpath(video_path, settings.MEDIA_ROOT).replace(os.sep, '/')
        url = f'{settings.MEDIA_URL}{rel}'

        data = dict(cell.data)
        data['url'] = url
        cell.data = data
        cell.save()

        Video.objects.create(
            lesson=cell.lesson, cell=cell, title=cell.lesson.title[:200],
            source_type='manim_generated', manim_script=script,
            generation_status='completed')
        Video.objects.filter(lesson=cell.lesson, cell=cell).update(video_file=rel)

        cache.set(_cell_manim_status_key(cell_id), {
            'status': 'done',
            'url': url,
            'duration_ms': rendered.get('duration_ms'),
        }, _STATUS_TTL)
        notify_task(cell.lesson.chapter.course.instructor,
                    'Manim 动画渲染完成',
                    link=reverse('learning:lesson-edit', args=[cell.lesson.id]))
    except Exception as e:
        logger.warning('cell manim render attempt %s failed: %s',
                       self.request.retries + 1, e)
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_cell_manim_status_key(cell_id), {
                'status': 'retrying',
                'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('cell manim render failed for cell %s after retries',
                         cell_id)
        cache.set(_cell_manim_status_key(cell_id), {
            'status': 'error',
            'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(cell.lesson.chapter.course.instructor,
                    f'Manim 动画渲染失败：{str(e)[:120]}',
                    link=reverse('learning:lesson-edit', args=[cell.lesson.id]))


def _case_anim_status_key(case_id):
    return f'case_anim_status:{case_id}'


def case_anim_status(case_id) -> dict:
    return cache.get(_case_anim_status_key(case_id)) or {'status': 'none'}


@shared_task(bind=True, max_retries=_MAX_RETRIES)
def generate_case_animation_task(self, case_id: int, topic: str):
    """工程案例 AI 演示动画（申报书 D1 二期）：VideoSkill（豆包 Seedance
    直出 或 Manim 本地渲染）→ 写入 case.ai_animation_url。失败自动回退
    Manim（skill 内部），任务仅重试一次。"""
    from apps.learning.models import EngineeringCase

    case = EngineeringCase.objects.filter(pk=case_id).first()
    if case is None:
        return

    from apps.core.credentials_db import set_ai_user
    set_ai_user(case.created_by or case.course.instructor)

    cache.set(_case_anim_status_key(case_id), {'status': 'running'}, _STATUS_TTL)
    try:
        from apps.ai_agents.skills import VideoSkill
        from apps.ai_agents.skill_config import skill_params
        from apps.video_generator.manim_engine import render_script

        params = skill_params('video_generation')
        result = VideoSkill().run(topic, duration=params['default_duration'])

        if result.get('backend') == 'doubao_seedance':
            if not result.get('success'):
                raise ValueError(result.get('error', '豆包 Seedance 视频生成失败'))
            url = result['url']
        else:
            script = result.get('script', '')
            if not script:
                raise ValueError('AI 未能生成有效的 Manim 脚本')
            rendered = render_script(script, quality=params['render_quality'],
                                     timeout=params['render_timeout'])
            if not rendered.get('success'):
                raise ValueError(rendered.get('error', '渲染失败'))
            from django.conf import settings
            import os
            rel = os.path.relpath(rendered['video_path'],
                                  settings.MEDIA_ROOT).replace(os.sep, '/')
            url = f'{settings.MEDIA_URL}{rel}'

        case.ai_animation_url = url
        case.save(update_fields=['ai_animation_url', 'updated_at'])
        cache.set(_case_anim_status_key(case_id), {
            'status': 'done', 'url': url,
        }, _STATUS_TTL)
        notify_task(case.course.instructor,
                    f'工程案例「{case.title}」演示动画已生成',
                    link=reverse('learning:case-detail', args=[case.id]))
    except Exception as e:
        logger.warning('case animation attempt %s failed: %s',
                       self.request.retries + 1, e)
        if self.request.retries < self.max_retries and not self.request.is_eager:
            cache.set(_case_anim_status_key(case_id), {
                'status': 'retrying', 'error': str(e)[:200],
            }, _STATUS_TTL)
            raise self.retry(exc=e, countdown=_retry_countdown(self.request.retries))
        logger.exception('case animation failed for case %s', case_id)
        cache.set(_case_anim_status_key(case_id), {
            'status': 'error', 'error': str(e)[:200],
        }, _STATUS_TTL)
        notify_task(case.course.instructor,
                    f'工程案例「{case.title}」演示动画生成失败：{str(e)[:120]}',
                    link=reverse('learning:case-detail', args=[case.id]))
