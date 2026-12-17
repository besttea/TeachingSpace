from django.shortcuts import get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib import messages
from django.urls import reverse
from django.views.generic import ListView, DetailView
from django.http import Http404, HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods
from django.db import transaction
from django.db.models import F, Q, Count, Prefetch
from django.conf import settings
import json
import logging
from pathlib import Path

from .models import (
    Cell, CellVersion, Chapter, Course, EngineeringCase, Enrollment,
    KnowledgePoint, Lesson, LessonProgress,
)
from .cell_handlers import get_handler
from apps.core.rate_limit import rate_limit
from apps.core.cache_utils import bump_content_version
from apps.core.ai_errors import AI_UNCONFIGURED_MESSAGE, ai_unconfigured_error

logger = logging.getLogger(__name__)


def _can_edit_lesson(user, lesson):
    """Instructor of the owning course, or staff."""
    return user == lesson.chapter.course.instructor or user.is_staff


def _error_response(e):
    """Uniform API error handling: no internal details to clients (except DEBUG)."""
    logger.exception('Learning API error')
    if getattr(settings, 'DEBUG', False):
        return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'error': '操作失败，请重试'}, status=400)


def _lessons_per_chapter(request):
    """Lessons-per-chapter choice from the AI-design forms (0 = auto).

    The create form and the outline retry panel both send it; anything
    unparseable falls back to auto, out-of-range values are clamped to the
    range the UI offers (0-6).
    """
    try:
        value = int(request.POST.get('lessons_per_chapter', 0) or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(value, 6))


class CourseListView(ListView):
    """Display all published courses (content-version cached)"""
    model = Course
    template_name = 'learning/course_list.html'
    context_object_name = 'courses'
    paginate_by = 12

    def get_queryset(self):
        queryset = Course.objects.filter(is_published=True)

        # Filter by difficulty if provided
        difficulty = self.request.GET.get('difficulty')
        if difficulty:
            queryset = queryset.filter(difficulty_level=difficulty)

        # Search by title
        search = self.request.GET.get('search')
        if search:
            queryset = queryset.filter(title__icontains=search)

        return queryset.order_by('-created_at')

    def get(self, request, *args, **kwargs):
        from apps.core.cache_utils import get_cached_page, page_key, set_cached_page

        # search/filters bypass the cache
        if request.GET:
            return super().get(request, *args, **kwargs)
        key = page_key('course_list', request.GET.get('page', 1))
        cached = get_cached_page(key)
        if cached is not None:
            return HttpResponse(cached)
        response = super().get(request, *args, **kwargs)
        if response.status_code == 200:
            set_cached_page(key, response.rendered_content)
        return response


class CourseDetailView(DetailView):
    """Display course details with chapters and lessons"""
    model = Course
    template_name = 'learning/course_detail.html'
    context_object_name = 'course'

    def get_queryset(self):
        """Unpublished courses are only visible to their instructor/staff."""
        qs = Course.objects.all()
        user = self.request.user
        if not (user.is_authenticated and user.is_staff):
            qs = qs.filter(is_published=True)
            if user.is_authenticated:
                qs = qs | Course.objects.filter(instructor=user)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user

        if user.is_authenticated:
            context['can_edit'] = (user == self.object.instructor or user.is_staff)
            context['difficulty_choices'] = Course.DIFFICULTY_CHOICES
            context['is_enrolled'] = Enrollment.objects.filter(
                student=user,
                course=self.object,
                is_active=True
            ).exists()

            if context['can_edit']:
                kps = list(self.object.knowledge_points
                           .select_related('chapter')
                           .prefetch_related('prerequisites'))
                context['knowledge_points'] = kps
                coverage = _kp_coverage_matrix(kps)
                context['kp_coverage'] = coverage
                context['kp_rows'] = [
                    {'kp': kp, 'coverage': coverage.get(kp.id, {})}
                    for kp in kps
                ]
                # 班级学情（申报书 P0·B2）：学生×知识点掌握度矩阵 + 预警
                from apps.training.classroom import class_mastery
                context['class_mastery'] = class_mastery(self.object)
                # 工程案例库（申报书批次③·D1）
                context['engineering_cases'] = list(
                    self.object.engineering_cases
                    .prefetch_related('knowledge_points')
                    .order_by('order', 'id'))

            if context.get('is_enrolled'):
                # T35: knowledge-point learning path — each KP with its
                # mastery state and unmet prerequisites (which to learn first).
                from apps.training.mastery import kp_mastery
                mastery = {row['kp'].id: row
                           for row in kp_mastery(user, self.object)}
                path_rows = []
                path_qs = (self.object.knowledge_points
                           .select_related('chapter')
                           .prefetch_related('prerequisites')
                           .order_by('order', 'id'))
                for kp in path_qs:
                    prereqs = list(kp.prerequisites.all())
                    unmet = [p for p in prereqs
                             if mastery.get(p.id, {}).get('state') != '已掌握']
                    path_rows.append({
                        'kp': kp,
                        'state': mastery.get(kp.id, {}).get('state', '未开始'),
                        'prereqs': prereqs,
                        'unmet': unmet,
                        'blocked': bool(unmet),
                    })
                context['kp_path'] = path_rows
                context['kp_path_has_blocked'] = any(
                    r['blocked'] for r in path_rows)
                # A2：路径图布局（默认按章节建树，方法注册表可扩展：
                # 分类树/随机森林等）+ kp 节点跳转目标（章节首个已发布单元）
                from apps.training.path_layout import layout_path
                graph = layout_path(path_rows, method='chapter_tree')
                lesson_by_chapter = {}
                for lesson in Lesson.objects.filter(
                        chapter__course=self.object, status='published'
                ).order_by('chapter_id', 'order'):
                    lesson_by_chapter.setdefault(lesson.chapter_id, lesson)
                for node in graph['nodes']:
                    if node.get('kind') != 'kp':
                        continue
                    lesson = lesson_by_chapter.get(node['kp'].chapter_id)
                    node['url'] = (reverse('learning:lesson-detail',
                                           args=[lesson.id])
                                   if lesson else None)
                # 知识点行为统计（打开次数/学习时长/训练次数/训练成果）
                from apps.training.kp_stats import stats_map
                stats = stats_map(user, [r['kp'].id for r in path_rows])
                for node in graph['nodes']:
                    if node.get('kind') == 'kp':
                        node['stats'] = stats.get(node['kp'].id)
                context['path_graph'] = graph

            # 工程案例库（申报书批次③·D1，已发布课程对所有人可见）
            context['public_cases'] = list(
                self.object.engineering_cases
                .prefetch_related('knowledge_points').order_by('order', 'id'))

            enrollment = None
            try:
                enrollment = Enrollment.objects.get(
                    student=user,
                    course=self.object
                )
                context['enrollment'] = enrollment
                context['progress_percentage'] = enrollment.progress_percentage
                context['completed_lessons_count'] = enrollment.lesson_progress.filter(is_completed=True).count()
            except Enrollment.DoesNotExist:
                pass

            # Precomputed chapter → lesson structure with per-lesson progress,
            # so the template runs in O(chapters + lessons) queries instead of
            # re-loading all progress rows for every lesson (O(L²)).
            progress_map = {}
            if enrollment:
                progress_map = {
                    lp.lesson_id: lp for lp in enrollment.lesson_progress.all()
                }
            chapters_data = []
            chapters_qs = self.object.chapters.all().prefetch_related(
                Prefetch(
                    'lessons',
                    queryset=Lesson.objects.annotate(cell_count=Count('cells')),
                )
            )
            for chapter in chapters_qs:
                lessons_data = []
                for lesson in chapter.lessons.all():
                    lp = progress_map.get(lesson.id)
                    lessons_data.append({
                        'lesson': lesson,
                        'progress': lp,
                        'is_completed': lp.is_completed if lp else False,
                        'cell_count': getattr(lesson, 'cell_count', 0),
                    })
                chapters_data.append({'chapter': chapter, 'lessons': lessons_data})
            context['chapters_data'] = chapters_data

        return context


@login_required
@require_http_methods(["POST"])
def enroll_course(request, slug):
    """Enroll user in a course"""
    course = get_object_or_404(Course, slug=slug, is_published=True)

    enrollment, created = Enrollment.objects.get_or_create(
        student=request.user,
        course=course,
        defaults={'is_active': True}
    )

    if not created:
        enrollment.is_active = True
        enrollment.save()

    return redirect('learning:course-detail', slug=course.slug)


class LessonDetailView(LoginRequiredMixin, DetailView):
    """Display lesson in notebook interface (read-only for students)"""
    model = Lesson
    template_name = 'learning/lesson_detail.html'
    context_object_name = 'lesson'

    def get_queryset(self):
        """Draft/archived lessons are only visible to the instructor/staff."""
        qs = Lesson.objects.all()
        user = self.request.user
        if not user.is_staff:
            qs = qs.filter(
                Q(status='published') | Q(chapter__course__instructor=user)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # 知识点「点开次数」统计（用户需求，落库）：已选课学生打开单元时
        # 其章节下每个知识点 +1；教师/未选课不计。
        user = self.request.user
        if (user.is_authenticated and user.user_type == 'student'
                and Enrollment.objects.filter(
                    student=user, course=self.object.chapter.course,
                    is_active=True).exists()):
            from apps.training.kp_stats import record_open
            kp_ids = list(self.object.chapter.knowledge_points
                          .values_list('id', flat=True))
            if kp_ids:
                record_open(user, kp_ids)

        # Get all cells for this lesson
        context['cells'] = self.object.cells.all().order_by('order')

        # Check if user is enrolled
        enrollment = Enrollment.objects.filter(
            student=self.request.user,
            course=self.object.chapter.course,
            is_active=True
        ).first()

        if enrollment:
            context['enrollment'] = enrollment

            # Get or create lesson progress
            progress, created = LessonProgress.objects.get_or_create(
                enrollment=enrollment,
                lesson=self.object
            )
            context['progress'] = progress

        # Check if user can edit (instructor or admin)
        context['can_edit'] = (
            self.request.user == self.object.chapter.course.instructor or
            self.request.user.is_staff
        )

        return context


class LessonEditView(LoginRequiredMixin, UserPassesTestMixin, DetailView):
    """Editable notebook interface for instructors"""
    model = Lesson
    template_name = 'learning/lesson_edit.html'
    context_object_name = 'lesson'

    def test_func(self):
        lesson = self.get_object()
        return _can_edit_lesson(self.request.user, lesson)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cells = self.object.cells.all().order_by('order')
        context['cells'] = cells
        context['is_editing'] = True

        # Serialize cells for JS
        cells_data = []
        for cell in cells:
            cells_data.append({
                'id': cell.id,
                'cell_type': cell.cell_type,
                'order': cell.order,
                'data': cell.data
            })
        # Pass the LIST — the json_script template filter does the
        # JSON-encoding with safe script escaping. Passing json.dumps()
        # here double-encodes into a string and breaks the frontend
        # (cellsData.find is not a function).
        context['cells_json'] = cells_data

        return context


# ---------------------------------------------------------------------------
# Instructor console (course / chapter / lesson management + student roster)
# ---------------------------------------------------------------------------


@login_required
def instructor_search(request):
    """Aggregated workspace search (plan v3 3.2): the instructor's own
    courses / chapters / lessons / exercises / exams / knowledge points by
    title. Scoped to the requesting instructor only — never leaks other
    instructors' content."""
    user = request.user
    if not (user.is_staff or user.user_type == 'instructor'):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    q = (request.GET.get('q') or '').strip()[:100]
    if not q:
        return JsonResponse({'query': '', 'groups': []})

    from apps.training.models import Exercise
    from apps.examination.models import Exam

    groups = []

    def add(name, queryset, label_fn, url_fn, limit=5):
        rows = list(queryset[:limit])
        if rows:
            groups.append({'name': name, 'items': [
                {'label': label_fn(row), 'url': url_fn(row)} for row in rows]})

    add('课程', Course.objects.filter(instructor=user, title__icontains=q),
        lambda c: c.title,
        lambda c: reverse('learning:instructor-course-manage', args=[c.slug]))
    add('章节', Chapter.objects.filter(
        course__instructor=user, title__icontains=q).select_related('course'),
        lambda ch: f'{ch.course.title} / {ch.title}',
        lambda ch: reverse('learning:instructor-course-manage',
                           args=[ch.course.slug]))
    add('课程单元', Lesson.objects.filter(
        chapter__course__instructor=user, title__icontains=q
    ).select_related('chapter__course'),
        lambda lesson: f'{lesson.chapter.course.title} / {lesson.title}',
        lambda lesson: reverse('learning:lesson-edit', args=[lesson.id]))
    add('练习', Exercise.objects.filter(created_by=user, title__icontains=q),
        lambda e: e.title,
        lambda e: reverse('training:exercise-detail', args=[e.slug]))
    add('考试', Exam.objects.filter(created_by=user, title__icontains=q),
        lambda x: x.title,
        lambda x: reverse('examination:exam-review', args=[x.id]))
    add('知识点', KnowledgePoint.objects.filter(
        course__instructor=user, title__icontains=q).select_related('course'),
        lambda kp: f'{kp.course.title} / {kp.title}',
        lambda kp: reverse('learning:instructor-course-manage',
                           args=[kp.course.slug]))

    return JsonResponse({'query': q, 'groups': groups})


class InstructorDashboardView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    """Instructor console: own courses + create form."""
    model = Course
    template_name = 'learning/instructor/dashboard.html'
    context_object_name = 'courses'
    paginate_by = 20

    def test_func(self):
        return self.request.user.is_staff or self.request.user.user_type == 'instructor'

    def get_queryset(self):
        qs = Course.objects.filter(instructor=self.request.user)
        return qs.prefetch_related('chapters__lessons').order_by('-created_at')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user

        # 4.7: instructor stats cards (single grouped queries each)
        from apps.training.models import Exercise
        from apps.examination.models import StudentExam

        courses = context['object_list']
        context['stats'] = {
            'total_courses': courses.count(),
            'total_students': Enrollment.objects.filter(
                course__instructor=user, is_active=True
            ).values('student').distinct().count(),
            'total_exercises': Exercise.objects.filter(created_by=user).count(),
            'total_exam_attempts': StudentExam.objects.filter(
                exam__created_by=user, is_submitted=True).count(),
        }

        # ClassLib material choices for the AI-design form (deterministic
        # grounding source; empty → auto-match across the library).
        from apps.chat.notebook_tools import list_notebooks
        context['classlib_notebooks'] = list_notebooks().get('notebooks', [])
        return context


@login_required
@require_http_methods(["POST"])
def instructor_course_create(request):
    """Create a course (instructor; starts unpublished).

    Two flows:
    1. Manual: title/description only → empty draft course.
    2. AI-assisted: ``ai_design=on`` + topic → the CourseDesignAgent generates
       chapters + lesson outline (optionally grounded in ClassLib material);
       the instructor then generates cell content per lesson on the outline page.
    """
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    try:
        title = (request.POST.get('title') or '').strip()
        description = (request.POST.get('description') or '').strip()
        difficulty = request.POST.get('difficulty', 'beginner')
        if difficulty not in dict(Course.DIFFICULTY_CHOICES):
            difficulty = 'beginner'

        # ---- material upload flow (大纲 .docx / 讲义 .ipynb / 课件 .ppt) ----
        # 按上传文件类型自动选择建课流程（outline-reader / notebook-reader /
        # slides 解析），素材建课优先于 AI 大纲设计。
        material_file = request.FILES.get('material_file')
        material_kind = None
        material_doc = None
        uploaded_path = ''
        if material_file:
            from .material_import import detect_kind, parse_uploaded, save_upload

            material_kind = detect_kind(material_file.name)
            if material_kind is None:
                messages.error(
                    request, '不支持的素材类型：请上传 .docx 教学大纲、'
                             '.ipynb 讲义或 .ppt/.pptx 课件')
                return redirect('learning:instructor-dashboard')
            try:
                uploaded_path = save_upload(material_file)
                material_doc = parse_uploaded(uploaded_path, material_kind)
            except Exception as e:
                logger.warning('course create: material parse failed: %s', e)
                messages.error(request, f'素材解析失败：{e}')
                return redirect('learning:instructor-dashboard')

        # Title/description fall back to the material itself when blank.
        if not title and material_doc is not None:
            if material_kind == 'outline':
                title = (material_doc.meta.get('课程名称') or '').strip('「」"\' ')
            else:
                title = (material_doc.title or '').strip('「」"\' ')
            title = title or Path(getattr(material_file, 'name', '')).stem
        if not title:
            messages.error(request, '课程标题不能为空')
            return redirect('learning:instructor-dashboard')
        if not description and material_doc is not None:
            if material_kind == 'outline':
                description = (material_doc.goals or ['（暂无描述）'])[0][:300]
            else:
                description = '由上传素材自动导入（草稿，待教师审核）'

        # Pinned ClassLib material source (optional): must be a real notebook,
        # otherwise the course falls back to auto-match.
        classlib_source = (request.POST.get('classlib_source') or '').strip()
        if classlib_source:
            from apps.chat.notebook_tools import list_notebooks
            known = {nb['filename'] for nb in list_notebooks().get('notebooks', [])}
            if classlib_source not in known:
                logger.warning('course create: ignoring unknown classlib_source %r',
                               classlib_source)
                classlib_source = ''

        course = Course.objects.create(
            title=title,
            description=description or '（暂无描述）',
            difficulty_level=difficulty,
            instructor=request.user,
            is_published=False,  # publish explicitly when ready
            classlib_source=classlib_source,
            uploaded_material=uploaded_path,
        )

        # ---- build structure from the uploaded material ----
        if material_file:
            from .material_import import KIND_LABELS, build_course_from_material

            try:
                summary = build_course_from_material(
                    course, material_doc, material_kind, request.user)
            except Exception as e:
                logger.warning('course create: material build failed: %s', e)
                messages.error(
                    request, f'素材解析成功但建课失败：{e}（课程已创建为空草稿）')
                return redirect('learning:instructor-course-manage',
                                slug=course.slug)
            bump_content_version()
            messages.success(
                request,
                f'课程《{course.title}》已按{KIND_LABELS[material_kind]}创建：'
                f'{summary["chapters"]} 章 / {summary["lessons"]} 单元 / '
                f'{summary["cells"]} 单元格（草稿状态，学生不可见）')
            return redirect('learning:instructor-course-manage',
                            slug=course.slug)

        # ---- AI-assisted design flow (async task + outline-page polling) ----
        if request.POST.get('ai_design') == 'on':
            from apps.ai_agents.ai_config import is_configured
            if not is_configured():
                messages.warning(
                    request, AI_UNCONFIGURED_MESSAGE + '，已按手动流程创建空课程；'
                             '配置后可在课程详情页添加章节/课程单元')
                return redirect('learning:instructor-course-manage', slug=course.slug)

            try:
                chapter_count = int(request.POST.get('chapter_count', 3))
            except (TypeError, ValueError):
                chapter_count = 3
            chapter_count = max(1, min(chapter_count, 10))

            from celery import current_app
            from .tasks import design_course_outline_task

            design_course_outline_task.delay(
                course.id, chapter_count=chapter_count,
                lessons_per_chapter=_lessons_per_chapter(request))
            if current_app.conf.task_always_eager:
                messages.success(
                    request, 'AI 已生成课程大纲。请在下方为每个单元生成内容。')
            else:
                messages.info(
                    request, 'AI 正在生成课程大纲…页面会自动刷新显示结果。')
            return redirect('learning:instructor-course-outline', slug=course.slug)

        bump_content_version()
        messages.success(request, f'课程《{course.title}》已创建（草稿状态，学生不可见）')
        return redirect('learning:instructor-course-manage', slug=course.slug)
    except Exception as e:
        return _error_response(e)


@login_required
def instructor_course_edit(request, slug):
    """Edit course metadata (title/description/difficulty/duration) and the
    cover image — the in-platform course editor (简介与封面), displayed on
    the course browsing page and the course detail page.

    POST-only form; a bare GET (hand-typed or bookmarked URL) redirects to
    the manage page instead of a raw 405 (评审 P2-12).
    """
    if request.method == 'GET':
        return redirect('learning:instructor-course-manage', slug=slug)
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    try:
        title = (request.POST.get('title') or '').strip()
        if not title:
            messages.error(request, '课程标题不能为空')
            return redirect('learning:instructor-course-manage', slug=slug)
        course.title = title[:200]
        course.description = (
            (request.POST.get('description') or '').strip() or '（暂无描述）')
        difficulty = request.POST.get('difficulty')
        if difficulty in dict(Course.DIFFICULTY_CHOICES):
            course.difficulty_level = difficulty
        try:
            hours = int(request.POST.get('estimated_duration_hours') or 0)
            course.estimated_duration_hours = max(0, min(hours, 1000))
        except (TypeError, ValueError):
            pass
        uploaded = request.FILES.get('thumbnail')
        if uploaded:
            if uploaded.size > 5 * 1024 * 1024:
                messages.error(request, '封面图片超过 5MB 上限')
                return redirect('learning:instructor-course-manage', slug=slug)
            course.thumbnail = uploaded
        if request.POST.get('remove_thumbnail') == 'on' and course.thumbnail:
            course.thumbnail.delete(save=False)
            course.thumbnail = None
        course.save()
        bump_content_version()
        messages.success(
            request, '课程设置已保存——简介与封面会显示在课程浏览页和课程详情页')
    except Exception as e:
        return _error_response(e)
    return redirect('learning:instructor-course-manage', slug=slug)


def _course_meta_context(course) -> str:
    """章节/单元结构摘要——课程简介与封面 AI 的上下文（只反映真实结构）。"""
    lines = []
    for chapter in course.chapters.prefetch_related('lessons').order_by('order'):
        lessons = [lesson.title for lesson in chapter.lessons.all()]
        if lessons:
            lines.append(f'- {chapter.title}（{"、".join(lessons[:6])}'
                         + ('…' if len(lessons) > 6 else '') + '）')
        else:
            lines.append(f'- {chapter.title}')
    return '\n'.join(lines) if lines else '（暂无章节）'


@login_required
@require_http_methods(["POST"])
@rate_limit('course_ai_description')
def instructor_course_ai_description(request, slug):
    """AI 生成课程简介：基于课程真实结构（章节/单元）+ 素材接地 + 可选指令。"""
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)
    try:
        data = json.loads(request.body or '{}')
        instruction = (data.get('instruction') or '').strip()
        grounding = ''
        try:
            from apps.chat.notebook_tools import (
                course_source, find_related_sections)
            grounding = find_related_sections(
                course.title, source_notebook=course_source(course) or None)
        except Exception as e:
            logger.warning('course description grounding skipped: %s', e)
        from apps.ai_agents.skills import CourseSkill
        result = CourseSkill().describe(
            course.title, difficulty=course.difficulty_level,
            structure=_course_meta_context(course),
            grounding=grounding, instruction=instruction)
        if not result.get('content'):
            return JsonResponse({'error': 'AI 返回内容为空，请重试'}, status=400)
        return JsonResponse({'success': True, 'content': result['content']})
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
@rate_limit('course_ai_cover')
def instructor_course_ai_cover(request, slug):
    """AI 生成课程封面：ImageSkill（Seedream 直出 / Manim 静帧回退）——
    生成的图片复制进 ``course_thumbnails/`` 并设为 course.thumbnail。"""
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from apps.ai_agents.ai_config import image_token, is_configured
    if not is_configured() and not image_token():
        return ai_unconfigured_error(status=400)
    try:
        data = json.loads(request.body or '{}')
        instruction = (data.get('instruction') or '').strip()
        description = (course.description or '').strip()
        if instruction:
            prompt = f'课程《{course.title}》封面插画：{instruction[:120]}'
        elif description and description != '（暂无描述）':
            prompt = f'课程《{course.title}》封面插画：{description[:120]}'
        else:
            prompt = (f'课程《{course.title}》封面插画：现代、简洁的编程与'
                      f'工程软件教学主题，适合课程卡片')
        from apps.ai_agents.skills import ImageSkill
        from apps.ai_agents.skill_config import skill_params
        result = ImageSkill().run(prompt)
        if result.get('backend') == 'doubao_seedream':
            if not result.get('success'):
                return JsonResponse(
                    {'error': result.get('error', 'AI 生图失败，请重试')},
                    status=500)
            img_path = result['path']  # media-relative
        else:
            script = result.get('script', '')
            if not script or not result.get('validated', True):
                return JsonResponse(
                    {'error': result.get('error') or 'AI 未能生成封面脚本，请重试'},
                    status=400)
            from apps.video_generator.manim_engine import render_script
            params = skill_params('image_generation')
            rendered = render_script(
                script, still=True, timeout=params['render_timeout'])
            if not rendered.get('success'):
                return JsonResponse(
                    {'error': rendered.get('error', '渲染失败')}, status=500)
            img_path = rendered['image_path']  # absolute

        import os
        import shutil
        import time
        from django.conf import settings

        abs_img = (
            img_path if os.path.isabs(img_path)
            else os.path.join(settings.MEDIA_ROOT, img_path.replace('/', os.sep)))
        ext = os.path.splitext(abs_img)[1] or '.png'
        target_name = (f'course_thumbnails/{course.slug}_'
                       f'{int(time.time())}{ext}')
        target_abs = os.path.join(
            settings.MEDIA_ROOT, target_name.replace('/', os.sep))
        os.makedirs(os.path.dirname(target_abs), exist_ok=True)
        shutil.copyfile(abs_img, target_abs)
        course.thumbnail.name = target_name
        course.save(update_fields=['thumbnail', 'updated_at'])
        bump_content_version()
        return JsonResponse({
            'success': True,
            'url': f'{settings.MEDIA_URL}{target_name}',
        })
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["GET"])
def course_design_status_view(request, pk):
    """Poll the AI course-outline design task (async mode)."""
    course = get_object_or_404(Course, pk=pk)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from .tasks import course_design_status
    status = course_design_status(course.id)
    if status.get('status') == 'done':
        status['chapter_count'] = course.chapters.count()
    return JsonResponse({'success': True, 'status': status})


@login_required
@require_http_methods(["POST"])
def course_design_retry(request, pk):
    """Re-run the AI outline design for a course that has none.

    Recovery path for a failed/empty outline — previously the only way out
    was deleting the course and creating it again (which is how the user
    ended up with duplicate untitled-6/untitled-7 courses). Courses that
    already have chapters are refused: re-designing would collide with the
    (course, order) uniqueness of existing rows.
    """
    course = get_object_or_404(Course, pk=pk)
    if not _can_manage_course(request.user, course):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    if course.chapters.exists():
        return JsonResponse(
            {'error': '该课程已有章节，无法重新设计大纲'}, status=400)

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)

    try:
        chapter_count = int(request.POST.get('chapter_count', 3))
    except (TypeError, ValueError):
        chapter_count = 3
    chapter_count = max(1, min(chapter_count, 10))

    from celery import current_app
    from .tasks import course_design_status, design_course_outline_task

    design_course_outline_task.delay(course.id, chapter_count=chapter_count,
                                     lessons_per_chapter=_lessons_per_chapter(request))
    if current_app.conf.task_always_eager:
        return JsonResponse({
            'success': True,
            'queued': False,
            'status': course_design_status(course.id),
        })
    return JsonResponse({
        'success': True,
        'queued': True,
        'message': '大纲生成任务已提交，前端将轮询进度',
    })


class CourseOutlineView(LoginRequiredMixin, UserPassesTestMixin, DetailView):
    """AI-assisted course outline review: generate content per lesson."""
    model = Course
    template_name = 'learning/instructor/outline.html'
    context_object_name = 'course'
    slug_url_kwarg = 'slug'

    def test_func(self):
        course = self.get_object()
        return self.request.user == course.instructor or self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        chapters = []
        for chapter in self.object.chapters.all().prefetch_related('lessons'):
            lessons = []
            for lesson in chapter.lessons.all():
                lessons.append({
                    'lesson': lesson,
                    'cell_count': lesson.cells.count(),
                })
            chapters.append({'chapter': chapter, 'lessons': lessons})
        context['chapters'] = chapters
        context['total_empty'] = sum(
            1 for c in chapters for lesson in c['lessons'] if lesson['cell_count'] == 0)
        return context


@login_required
@require_http_methods(["POST"])
@rate_limit('lesson_ai_generate')
def instructor_lesson_generate(request, pk):
    """AI-generate the cell content of one lesson, grounded in ClassLib
    material when a match exists. Instructor-only."""
    try:
        lesson = get_object_or_404(Lesson, pk=pk)
        if not _can_edit_lesson(request.user, lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        from apps.ai_agents.ai_config import is_configured
        if not is_configured():
            return ai_unconfigured_error(status=400)

        # Async via Celery when a broker is configured; inline otherwise
        # (dev eager mode). The frontend polls lesson-gen-status while queued.
        from celery import current_app
        from .tasks import generate_lesson_cells_task

        generate_lesson_cells_task.delay(lesson.id)
        if current_app.conf.task_always_eager:
            return JsonResponse({
                'success': True, 'queued': False,
                'cell_count': lesson.cells.count(),
                'message': '已生成',
            })
        return JsonResponse({
            'success': True, 'queued': True,
            'message': '生成任务已提交，前端将轮询进度',
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["GET"])
def lesson_generate_status(request, pk):
    """Poll the AI generation task status (async mode)."""
    lesson = get_object_or_404(Lesson, pk=pk)
    if not _can_edit_lesson(request.user, lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from .tasks import lesson_gen_status
    status = lesson_gen_status(lesson.id)
    if status.get('status') == 'done':
        status['cell_count'] = lesson.cells.count()
    return JsonResponse({'success': True, 'status': status})


@login_required
@require_http_methods(["POST"])
@rate_limit('chapter_ai_plan')
def instructor_chapter_ai_plan(request, pk):
    """AI plans the lessons of one chapter (titles + descriptions), grounded
    in ClassLib material when available. Creates empty draft lessons."""
    try:
        chapter = get_object_or_404(Chapter, pk=pk)
        if not (request.user == chapter.course.instructor or request.user.is_staff):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        from apps.ai_agents.ai_config import is_configured
        if not is_configured():
            return ai_unconfigured_error(status=400)

        from apps.ai_agents.course_design_agent import CourseDesignAgent
        from apps.chat.notebook_tools import course_source, find_related_sections

        course = chapter.course
        source_material = find_related_sections(
            f'{course.title} {chapter.title}',
            source_notebook=course_source(course) or None)
        planned = CourseDesignAgent().design_chapter_lessons(
            chapter_title=chapter.title,
            course_topic=course.title,
            difficulty=course.difficulty_level,
            source_material=source_material,
        )

        lessons = planned.get('lessons', [])
        if not lessons:
            return JsonResponse({'error': 'AI 未返回课程单元规划'}, status=400)

        created = []
        base_order = Lesson.objects.filter(chapter=chapter).count()
        for index, lesson_data in enumerate(lessons):
            lesson = Lesson.objects.create(
                chapter=chapter,
                title=lesson_data.get('title') or f'课程单元 {index + 1}',
                description=lesson_data.get('description', ''),
                status='draft',
                order=base_order + index,
                created_by=request.user,
            )
            created.append({'id': lesson.id, 'title': lesson.title})

        return JsonResponse({
            'success': True,
            'lessons': created,
            'grounded': bool(source_material),
            'message': f'AI 已为本章规划 {len(created)} 个课程单元'
                       + ('（素材接地）' if source_material else ''),
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def instructor_chapter_create(request, slug):
    """Add a chapter to one of the instructor's courses."""
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    try:
        title = (request.POST.get('title') or '').strip()
        if not title:
            messages.error(request, '章节标题不能为空')
            return redirect('learning:instructor-course-manage', slug=slug)
        order = Chapter.objects.filter(course=course).count()
        Chapter.objects.create(
            course=course, title=title,
            description=(request.POST.get('description') or '').strip(),
            order=order)
        bump_content_version()
        messages.success(request, f'章节《{title}》已添加')
    except Exception as e:
        return _error_response(e)
    return redirect('learning:instructor-course-manage', slug=slug)


@login_required
@require_http_methods(["POST"])
def instructor_lesson_create(request, slug):
    """Create a lesson (draft) in a chapter; then open the notebook editor."""
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    try:
        title = (request.POST.get('title') or '').strip()
        chapter_id = request.POST.get('chapter_id')
        chapter = get_object_or_404(Chapter, pk=chapter_id, course=course)
        if not title:
            messages.error(request, '课程单元标题不能为空')
            return redirect('learning:instructor-course-manage', slug=slug)

        order = Lesson.objects.filter(chapter=chapter).count()
        lesson = Lesson.objects.create(
            chapter=chapter, title=title,
            description=(request.POST.get('description') or '').strip(),
            status='draft', order=order, created_by=request.user)
        bump_content_version()
        messages.success(request, f'课程单元《{title}》已创建（草稿），开始编辑内容')
        return redirect('learning:lesson-edit', pk=lesson.pk)
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def instructor_lesson_publish(request, pk):
    """Publish/unpublish a lesson of the instructor's course."""
    lesson = get_object_or_404(Lesson, pk=pk)
    if not _can_edit_lesson(request.user, lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    try:
        action = (_post_field(request, 'action', 'publish') or 'publish').strip()
        lesson.status = 'published' if action == 'publish' else 'draft'
        lesson.save()
        bump_content_version()
        return JsonResponse({
            'success': True,
            'status': lesson.status,
            'message': '已发布' if lesson.status == 'published' else '已转为草稿',
        })
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def instructor_course_publish_all(request, slug):
    """Publish every lesson of an instructor's course at once."""
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    updated = Lesson.objects.filter(chapter__course=course).update(status='published')
    bump_content_version()
    return JsonResponse({
        'success': True,
        'message': f'已发布 {updated} 个课程单元',
    })


def _post_field(request, key, default=''):
    """Read one field from either a JSON or form-encoded POST body.

    The frontend publish toggles use fetch() with a JSON body — for those
    requests ``request.POST`` stays EMPTY and reading it silently yields
    the default (user-reported: 点发布课程却没有结果)."""
    if request.content_type == 'application/json':
        try:
            data = json.loads(request.body or '{}')
            if isinstance(data, dict):
                return data.get(key, default)
        except ValueError:
            pass
    return request.POST.get(key, default)


@login_required
def instructor_class_mastery_csv(request, slug):
    """班级学情 CSV 导出（申报书批次②：数据支撑报告与文章）——每个
    学员一行：掌握率、练习提交/通过、考试次数/通过、各知识点状态。"""
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    from apps.training.classroom import class_mastery
    from apps.training.models import Submission
    from apps.examination.models import StudentExam

    data = class_mastery(course)
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['用户名', '姓名', '掌握率%', '已掌握', '总知识点']
                    + [kp.title for kp in data['kps']]
                    + ['练习提交', '练习通过', '考试次数', '考试通过'])
    for row in data['rows']:
        student = row['student']
        subs = Submission.objects.filter(student=student,
                                         exercise__course=course)
        attempts = StudentExam.objects.filter(student=student,
                                              exam__course=course,
                                              is_submitted=True)
        writer.writerow(
            [student.username, student.get_full_name(), row['ratio'],
             row['mastered'], row['total']]
            + [row['states'][kp.id] for kp in data['kps']]
            + [subs.count(), subs.filter(status='passed').count(),
               attempts.count(), sum(1 for a in attempts if a.is_passing())])
    response = HttpResponse(
        '﻿' + buf.getvalue(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = (
        f'attachment; filename="class_mastery_{course.slug}.csv"')
    return response


@login_required
@require_http_methods(["POST"])
def instructor_course_publish(request, slug):
    """Publish/unpublish an instructor's course."""
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    try:
        action = (_post_field(request, 'action', 'publish') or 'publish').strip()
        course.is_published = (action == 'publish')
        course.save()
        bump_content_version()
        return JsonResponse({
            'success': True,
            'is_published': course.is_published,
            'message': '课程已发布' if course.is_published else '课程已下线为草稿',
        })
    except Exception as e:
        return _error_response(e)


class StudentRosterView(LoginRequiredMixin, UserPassesTestMixin, DetailView):
    """Students enrolled in one of the instructor's courses, with progress."""
    model = Course
    template_name = 'learning/instructor/student_roster.html'
    context_object_name = 'course'
    slug_url_kwarg = 'slug'

    def test_func(self):
        course = self.get_object()
        return self.request.user == course.instructor or self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        course = self.object
        enrollments = Enrollment.objects.filter(
            course=course
        ).select_related('student').prefetch_related('lesson_progress__lesson')

        roster = []
        for enrollment in enrollments:
            progress_rows = {lp.lesson_id: lp for lp in enrollment.lesson_progress.all()}
            total_published = course.chapters.filter(
                lessons__status='published').count()
            completed = sum(1 for lp in progress_rows.values() if lp.is_completed)
            roster.append({
                'student': enrollment.student,
                'enrolled_at': enrollment.enrolled_at,
                'progress_percentage': enrollment.progress_percentage,
                'completed_lessons': completed,
                'total_lessons': total_published,
            })
        context['roster'] = roster
        return context

    def render_to_response(self, context, **kwargs):
        """CSV export (?export=csv) — Excel-friendly UTF-8 BOM encoding."""
        if self.request.GET.get('export') == 'csv':
            import csv
            import io

            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(['用户名', '姓名', '邮箱', '选课时间',
                             '已完成单元', '总单元', '进度%'])
            for row in context['roster']:
                writer.writerow([
                    row['student'].username,
                    row['student'].get_full_name(),
                    row['student'].email,
                    row['enrolled_at'].strftime('%Y-%m-%d'),
                    row['completed_lessons'],
                    row['total_lessons'],
                    f"{row['progress_percentage']:.0f}",
                ])
            response = HttpResponse(
                '﻿' + buf.getvalue(), content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = (
                f'attachment; filename="roster_{self.object.slug}.csv"')
            return response
        return super().render_to_response(context, **kwargs)


# ---------------------------------------------------------------------------
# Cell CRUD API
# ---------------------------------------------------------------------------


@login_required
@require_http_methods(["POST"])
def create_cell(request):
    """Create a new cell in a lesson"""
    try:
        data = json.loads(request.body)
        lesson_id = data.get('lesson_id')
        cell_type = data.get('cell_type')
        order = data.get('order', 0)

        lesson = get_object_or_404(Lesson, pk=lesson_id)

        # Check permission (instructor or admin)
        if not _can_edit_lesson(request.user, lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        # Validate cell type against the model's choices
        if cell_type not in dict(Cell.CELL_TYPES):
            return JsonResponse({'error': f'Invalid cell type: {cell_type}'}, status=400)

        # Shift existing cells down if inserting in the middle. Update rows
        # one by one, highest first, so the (lesson, order) unique constraint
        # never collides mid-operation.
        with transaction.atomic():
            for cell_id in Cell.objects.filter(
                lesson=lesson, order__gte=order
            ).order_by('-order').values_list('id', flat=True):
                Cell.objects.filter(id=cell_id).update(order=F('order') + 1)

        # Create default cell data based on type
        default_data = {
            'text': {'markdown': '# New Text Cell\n\nEdit this cell...', 'rendered_html': ''},
            'code': {'source': '# Write your Python code here\n', 'output': '', 'execution_count': 0},
            'image': {'url': '', 'caption': '', 'alt_text': ''},
            'video': {'url': '', 'source_type': 'youtube', 'caption': ''},
            'manim': {'script': 'from manim import *\n\n\nclass MyScene(Scene):\n'
                                  '    def construct(self):\n        pass\n',
                      'prompt': '', 'url': '', 'caption': ''},
        }

        cell_data = default_data.get(cell_type, {})

        # Validate and process using handler
        handler = get_handler(cell_type)
        if handler:
            handler.validate(cell_data)
            cell_data = handler.process(cell_data)

        cell = Cell.objects.create(
            lesson=lesson,
            cell_type=cell_type,
            order=order,
            data=cell_data,
            created_by=request.user
        )

        return JsonResponse({
            'success': True,
            'cell': {
                'id': cell.id,
                'type': cell.cell_type,
                'order': cell.order,
                'data': cell.data
            }
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def update_cell(request, pk):
    """Update cell content"""
    try:
        cell = get_object_or_404(Cell, pk=pk)

        # Check permission
        if not _can_edit_lesson(request.user, cell.lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        data = json.loads(request.body)
        new_data = data.get('data', {})

        # Cell type conversion (Jupyter-style: 转换单元格类型). On change the
        # type-specific data is replaced with the new type's defaults.
        old_type = cell.cell_type
        new_type = data.get('cell_type')
        if new_type and new_type != old_type:
            if new_type not in dict(Cell.CELL_TYPES):
                return JsonResponse({'error': f'Invalid cell type: {new_type}'},
                                    status=400)
            cell.cell_type = new_type
            defaults = {
                'text': {'markdown': '', 'rendered_html': ''},
                'code': {'source': '', 'output': '', 'execution_count': 0},
                'image': {'url': '', 'caption': '', 'alt_text': ''},
                'video': {'url': '', 'source_type': 'youtube', 'caption': ''},
                'manim': {'script': '', 'prompt': '', 'url': '', 'caption': ''},
            }
            new_data = defaults[new_type]

        # Validate and process using handler
        handler = get_handler(cell.cell_type)
        if handler:
            # Merge with existing data to ensure required fields exist if partial update
            # But here we expect full data replacement usually
            handler.validate(new_data)
            new_data = handler.process(new_data)

        # Save version before updating (snapshot carries the OLD type so
        # type conversions remain restorable)
        CellVersion.objects.create(
            cell=cell,
            snapshot={
                'cell_type': old_type,
                'data': cell.data,
                'order': cell.order
            },
            editor=request.user,
            change_description=data.get('change_description', 'Cell updated')
        )

        # Update cell
        cell.data = new_data
        cell.last_edited_by = request.user
        cell.save()

        return JsonResponse({
            'success': True,
            'cell': {
                'id': cell.id,
                'data': cell.data,
                'updated_at': cell.updated_at.isoformat()
            }
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def delete_cell(request, pk):
    """Delete a cell"""
    try:
        cell = get_object_or_404(Cell, pk=pk)

        # Check permission
        if not _can_edit_lesson(request.user, cell.lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        lesson = cell.lesson
        order = cell.order

        # Delete the cell, then renumber the rest one by one (lowest first)
        # so the (lesson, order) unique constraint never collides.
        with transaction.atomic():
            cell.delete()
            for cell_id in Cell.objects.filter(
                lesson=lesson, order__gt=order
            ).order_by('order').values_list('id', flat=True):
                Cell.objects.filter(id=cell_id).update(order=F('order') - 1)

        return JsonResponse({'success': True})

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def merge_cells(request):
    """Merge adjacent cells into one (拆分合并功能).

    Policy: text+text → markdown 拼接；code+code → 源码拼接（输出重置，重新
    运行即可）；mixed（text+code）→ 合并为文本单元格，代码段包入
    ```python 围栏；image/video 不支持合并。首个单元格保留（其余删除，
    全部操作先存档版本快照），顺序重新编号。
    """
    try:
        data = json.loads(request.body)
        cell_ids = data.get('cell_ids') or []
        if not isinstance(cell_ids, list) or len(cell_ids) < 2:
            return JsonResponse({'error': '至少选择两个单元格'}, status=400)
        cells = list(Cell.objects.filter(
            id__in=cell_ids).select_related('lesson').order_by('order'))
        if len(cells) != len(set(cell_ids)):
            return JsonResponse({'error': '部分单元格不存在'}, status=400)
        lesson = cells[0].lesson
        if any(c.lesson_id != lesson.id for c in cells):
            return JsonResponse({'error': '只能合并同一单元的单元格'}, status=400)
        if not _can_edit_lesson(request.user, lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)
        orders = [c.order for c in cells]
        if orders != list(range(orders[0], orders[0] + len(orders))):
            return JsonResponse({'error': '只能合并相邻的单元格（中间不能隔着其它单元格）'},
                                status=400)
        if any(c.cell_type in ('image', 'video') for c in cells):
            return JsonResponse({'error': '图片/视频单元格不支持合并'}, status=400)

        first = cells[0]
        has_text = any(c.cell_type == 'text' for c in cells)
        merged_type = 'text' if has_text else 'code'
        parts = []
        for c in cells:
            if c.cell_type == 'text':
                md = (c.data.get('markdown') or '').strip()
                if md:
                    parts.append(md)
            else:
                src = (c.data.get('source') or '').strip()
                if not src:
                    continue
                parts.append(f'```python\n{src}\n```' if has_text else src)
        if not parts:
            return JsonResponse({'error': '所选单元格没有可合并的内容'}, status=400)

        if merged_type == 'text':
            new_data = {'markdown': '\n\n'.join(parts), 'rendered_html': ''}
        else:
            new_data = {'source': '\n\n'.join(parts), 'output': '',
                        'execution_count': 0}
        handler = get_handler(merged_type)
        if handler:
            handler.validate(new_data)
            new_data = handler.process(new_data)

        gap = len(cells) - 1
        with transaction.atomic():
            CellVersion.objects.create(
                cell=first,
                snapshot={'cell_type': first.cell_type, 'data': first.data,
                          'order': first.order},
                editor=request.user,
                change_description=f'合并 {len(cells)} 个单元格')
            first.cell_type = merged_type
            first.data = new_data
            first.last_edited_by = request.user
            first.save()
            for c in cells[1:]:
                c.delete()
            # renumber the cells after the merge point (lowest first so the
            # (lesson, order) unique constraint never collides)
            for cell_id in Cell.objects.filter(
                lesson=lesson, order__gt=first.order + gap
            ).order_by('order').values_list('id', flat=True):
                Cell.objects.filter(id=cell_id).update(order=F('order') - gap)

        return JsonResponse({
            'success': True,
            'cell': {'id': first.id, 'cell_type': first.cell_type,
                     'order': first.order},
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def split_cell(request, pk):
    """Split a text/code cell at the given character position (拆分合并功能).

    The position snaps back to a line boundary; the left part stays in the
    original cell, the right part becomes a new cell right after it (order
    renumbered). Both sides must be non-empty. The original content is kept
    as a version snapshot before the split; code outputs reset (stale after
    a split — run the cells again).
    """
    try:
        cell = get_object_or_404(Cell, pk=pk)
        if not _can_edit_lesson(request.user, cell.lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)
        if cell.cell_type not in ('text', 'code'):
            return JsonResponse({'error': '只有文本和代码单元格支持拆分'}, status=400)
        data = json.loads(request.body)
        try:
            position = int(data.get('position', -1))
        except (TypeError, ValueError):
            position = -1
        source_key = 'markdown' if cell.cell_type == 'text' else 'source'
        source = cell.data.get(source_key, '') or ''
        if position < 0 or position > len(source):
            return JsonResponse({'error': '拆分位置无效'}, status=400)
        # snap to a line boundary at or before the position
        while position > 0 and source[position - 1] != '\n':
            position -= 1
        left, right = source[:position], source[position:]
        if not left.strip() or not right.strip():
            return JsonResponse({'error': '拆分位置必须在内容中间（两侧都要有内容）'},
                                status=400)

        left_data = dict(cell.data)
        left_data[source_key] = left
        right_data = dict(cell.data)
        right_data[source_key] = right
        if cell.cell_type == 'code':
            left_data['output'] = ''
            left_data['execution_count'] = 0
            right_data['output'] = ''
            right_data['execution_count'] = 0
        handler = get_handler(cell.cell_type)
        if handler:
            handler.validate(left_data)
            left_data = handler.process(left_data)
            handler.validate(right_data)
            right_data = handler.process(right_data)

        new_cell = None
        with transaction.atomic():
            # shift successors up by one (insert room for the right half)
            for cell_id in Cell.objects.filter(
                lesson=cell.lesson, order__gt=cell.order
            ).order_by('-order').values_list('id', flat=True):
                Cell.objects.filter(id=cell_id).update(order=F('order') + 1)
            CellVersion.objects.create(
                cell=cell,
                snapshot={'cell_type': cell.cell_type, 'data': cell.data,
                          'order': cell.order},
                editor=request.user,
                change_description='拆分单元格')
            cell.data = left_data
            cell.last_edited_by = request.user
            cell.save()
            new_cell = Cell.objects.create(
                lesson=cell.lesson, cell_type=cell.cell_type,
                order=cell.order + 1, data=right_data, created_by=request.user)

        return JsonResponse({
            'success': True,
            'cell': {'id': new_cell.id, 'order': new_cell.order},
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def execute_cell(request, pk):
    """Execute a code cell (students must be enrolled in the course)"""
    try:
        cell = get_object_or_404(Cell, pk=pk)

        if cell.cell_type != 'code':
            return JsonResponse({'error': 'Only code cells can be executed'}, status=400)

        lesson = cell.lesson

        # Only the course instructor/staff or enrolled students may run code
        is_instructor = _can_edit_lesson(request.user, lesson)
        enrolled = Enrollment.objects.filter(
            student=request.user,
            course=lesson.chapter.course,
            is_active=True
        ).exists()
        if not (is_instructor or enrolled):
            return JsonResponse({
                'error': 'You must be enrolled in this course to execute code cells'
            }, status=403)

        # Execute WITHOUT persisting the student's output into the shared
        # lesson cell (students must not overwrite each other's results).
        from apps.code_runner.executor import CodeExecutor
        code = cell.data.get('source', '')
        result = CodeExecutor().execute_code(code)

        # Track execution in progress
        if enrolled:
            enrollment = Enrollment.objects.get(
                student=request.user,
                course=lesson.chapter.course,
                is_active=True
            )
            progress, _ = LessonProgress.objects.get_or_create(
                enrollment=enrollment,
                lesson=lesson
            )
            progress.track_cell_execution(cell.id)

        return JsonResponse({
            'success': True,
            'output': result.get('output', ''),
            'status': result.get('status', 'error'),
            'execution_time_ms': result.get('execution_time', 0),
            'execution_count': cell.data.get('execution_count', 0)
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def reorder_cells(request):
    """Reorder cells in a lesson"""
    try:
        data = json.loads(request.body)
        lesson_id = data.get('lesson_id')
        cell_orders = data.get('cell_orders', [])  # List of {id: cell_id, order: new_order}

        lesson = get_object_or_404(Lesson, pk=lesson_id)

        # Check permission
        if not _can_edit_lesson(request.user, lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        # Update cell orders (two-phase: jump to a safe range first so
        # swaps like A:0→1, B:1→0 never collide on the unique constraint)
        with transaction.atomic():
            existing_ids = set(
                lesson.cells.values_list('id', flat=True)
            )
            submitted = {int(item.get('id')) for item in cell_orders}
            submitted_orders = [int(item.get('order')) for item in cell_orders]

            if submitted != existing_ids:
                raise ValueError('提交的顺序列表与本课程单元的单元格不一致')
            if sorted(submitted_orders) != list(range(len(cell_orders))):
                raise ValueError('顺序必须是 0..n-1 的完整排列')

            Cell.objects.filter(lesson=lesson, id__in=submitted).update(
                order=F('order') + 1_000_000
            )
            for item in cell_orders:
                Cell.objects.filter(
                    id=int(item['id']), lesson=lesson
                ).update(order=int(item['order']))

        return JsonResponse({'success': True})

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["GET"])
def cell_versions(request, pk):
    """List a cell's version snapshots (instructor-only)."""
    cell = get_object_or_404(Cell, pk=pk)
    if not _can_edit_lesson(request.user, cell.lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    versions = cell.versions.order_by('-created_at')[:20]
    return JsonResponse({
        'success': True,
        'versions': [
            {
                'id': v.id,
                'change_description': v.change_description,
                'editor': v.editor.username if v.editor else '—',
                'created_at': v.created_at.strftime('%Y-%m-%d %H:%M'),
            }
            for v in versions
        ],
    })


@login_required
@require_http_methods(["POST"])
def restore_cell_version(request, pk, version_id):
    """Restore a cell to a previous CellVersion snapshot (undo).

    Restores cell_type + data; the cell keeps its current order (restoring
    an old order could collide with the unique constraint). The current
    state is snapshotted first, so the restore itself is undoable.
    """
    try:
        cell = get_object_or_404(Cell, pk=pk)

        if not _can_edit_lesson(request.user, cell.lesson):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        version = get_object_or_404(CellVersion, pk=version_id, cell=cell)
        snapshot = version.snapshot or {}

        with transaction.atomic():
            # Snapshot the current state so the restore can be reverted
            CellVersion.objects.create(
                cell=cell,
                snapshot={
                    'cell_type': cell.cell_type,
                    'data': cell.data,
                    'order': cell.order,
                },
                editor=request.user,
                change_description=f'Restore of version #{version.id}'
            )

            cell.cell_type = snapshot.get('cell_type', cell.cell_type)
            cell.data = snapshot.get('data', cell.data)
            cell.last_edited_by = request.user
            cell.save()

        return JsonResponse({
            'success': True,
            'cell': {'id': cell.id, 'cell_type': cell.cell_type, 'data': cell.data}
        })

    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
@rate_limit('kernel_execute')
def kernel_execute(request, pk):
    """Execute code in the lesson's real Jupyter kernel (persistent state,
    rich outputs). Students must be enrolled; instructors/staff always may."""
    try:
        lesson = get_object_or_404(Lesson, pk=pk)

        is_instructor = _can_edit_lesson(request.user, lesson)
        enrolled = Enrollment.objects.filter(
            student=request.user,
            course=lesson.chapter.course,
            is_active=True
        ).exists()
        if not (is_instructor or enrolled):
            return JsonResponse({
                'error': 'You must be enrolled in this course to execute code'
            }, status=403)

        data = json.loads(request.body)
        code = data.get('code', '')
        if not code.strip():
            return JsonResponse({'error': 'No code provided'}, status=400)

        from .jupyter_kernel import manager as kernel_manager
        result = kernel_manager.execute(request.user.id, lesson.id, code)

        return JsonResponse({
            'success': True,
            'outputs': result['outputs'],
            'execution_count': result['execution_count'],
        })

    except Http404:
        raise
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def kernel_restart(request, pk):
    """Restart the lesson's Jupyter kernel (clears all variables)."""
    try:
        lesson = get_object_or_404(Lesson, pk=pk)

        if not (_can_edit_lesson(request.user, lesson) or Enrollment.objects.filter(
                student=request.user, course=lesson.chapter.course,
                is_active=True).exists()):
            return JsonResponse({'error': 'Permission denied'}, status=403)

        from .jupyter_kernel import manager as kernel_manager
        kernel_manager.restart(request.user.id, lesson.id)

        return JsonResponse({
            'success': True,
            'message': '内核已重启，所有变量已清空'
        })

    except Http404:
        raise
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
def lesson_heartbeat(request, pk):
    """Accumulate study time (T10). Body: {seconds} — atomic F() update."""
    lesson = get_object_or_404(Lesson, pk=pk)
    enrollment = Enrollment.objects.filter(
        student=request.user, course=lesson.chapter.course, is_active=True).first()
    if enrollment is None:
        return JsonResponse({'error': '未选课'}, status=403)

    try:
        data = json.loads(request.body or '{}')
        seconds = int(data.get('seconds', 0))
    except (ValueError, TypeError):
        seconds = 0
    seconds = min(max(seconds, 0), 300)  # clamp 0-300s per beat

    progress, _ = LessonProgress.objects.get_or_create(
        enrollment=enrollment, lesson=lesson)
    progress.add_time(seconds)
    progress.refresh_from_db()  # add_time uses F() — instance value is stale

    # 知识点学习时长（用户需求：知识点标注学习时长，落库）——
    # 时长按章节知识点数均摊
    from apps.training.kp_stats import record_study_time
    kp_ids = list(lesson.chapter.knowledge_points.values_list('id', flat=True))
    if kp_ids:
        record_study_time(request.user, kp_ids, seconds)

    return JsonResponse({'success': True, 'time_spent_seconds': progress.time_spent_seconds})


@login_required
@require_http_methods(["POST"])
def mark_lesson_complete(request, pk):
    """Mark a lesson as completed"""
    try:
        lesson = get_object_or_404(Lesson, pk=pk)

        enrollment = get_object_or_404(
            Enrollment,
            student=request.user,
            course=lesson.chapter.course,
            is_active=True
        )

        progress, _ = LessonProgress.objects.get_or_create(
            enrollment=enrollment,
            lesson=lesson
        )

        progress.mark_complete()
        # mark_complete() 更新的是 progress.enrollment 那份实例，本视图里的
        # enrollment 仍是旧值（原来会返回 0.00 的假进度）——刷一下再读。
        enrollment.refresh_from_db()

        return JsonResponse({
            'success': True,
            # float() 保持旧契约（此前新进度对象同一个实例时返回的就是 float 100.0，
            # 直接给 Decimal 会被 DjangoJSONEncoder 序列化成字符串 "100.00"）
            'course_progress': float(enrollment.progress_percentage)
        })

    except Http404:
        raise
    except Exception as e:
        return _error_response(e)


# ---------------------------------------------------------------------------
# Knowledge points (course-scoped; instructor-triggered AI extraction + CRUD)
# ---------------------------------------------------------------------------


def _can_manage_course(user, course):
    return user == course.instructor or user.is_staff


def _kp_coverage_matrix(kps) -> dict:
    """Per-KP coverage stats for the instructor dashboard (plan v3 1.1):
    bound exercises / questions, submission count and exercise pass rate.

    All aggregates run as grouped queries (O(1) per metric), never per-KP.
    """
    if not kps:
        return {}
    kp_ids = [kp.id for kp in kps]

    from apps.training.models import Exercise, Submission
    from apps.examination.models import Question

    exercise_counts = dict(
        Exercise.objects.filter(knowledge_points__in=kp_ids)
        .values('knowledge_points')
        .annotate(c=Count('id'))
        .values_list('knowledge_points', 'c'))
    question_counts = dict(
        Question.objects.filter(knowledge_points__in=kp_ids)
        .values('knowledge_points')
        .annotate(c=Count('id'))
        .values_list('knowledge_points', 'c'))
    submission_rows = (
        Submission.objects.filter(exercise__knowledge_points__in=kp_ids)
        .values('exercise__knowledge_points')
        .annotate(total=Count('id'),
                  passed=Count('id', filter=Q(status='passed'))))

    coverage = {}
    for kp in kps:
        row = next((r for r in submission_rows
                    if r['exercise__knowledge_points'] == kp.id), None)
        total = row['total'] if row else 0
        passed = row['passed'] if row else 0
        coverage[kp.id] = {
            'exercises': exercise_counts.get(kp.id, 0),
            'questions': question_counts.get(kp.id, 0),
            'submissions': total,
            'pass_rate': round(passed * 100 / total) if total else None,
        }
    return coverage


def _kp_response_ok(data, status=200):
    return JsonResponse({'success': True, **data}, status=status)


@login_required
@require_http_methods(["POST"])
@rate_limit('kp_extract')
def course_kp_extract(request, pk):
    """AI-extract knowledge points for one course (async Celery + polling)."""
    course = get_object_or_404(Course, pk=pk)
    if not _can_manage_course(request.user, course):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)

    from celery import current_app
    from .tasks import extract_knowledge_points_task

    extract_knowledge_points_task.delay(course.id)
    if current_app.conf.task_always_eager:
        from .tasks import kp_extract_status
        return _kp_response_ok({
            'queued': False,
            'status': kp_extract_status(course.id),
        })
    return _kp_response_ok({
        'queued': True,
        'message': '提炼任务已提交，前端将轮询进度',
    })


@login_required
@require_http_methods(["GET"])
def course_kp_status(request, pk):
    """Poll AI knowledge-point extraction progress."""
    course = get_object_or_404(Course, pk=pk)
    if not _can_manage_course(request.user, course):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from .tasks import kp_extract_status
    status = kp_extract_status(course.id)
    if status.get('status') == 'done':
        status['kp_count'] = course.knowledge_points.count()
    return _kp_response_ok({'status': status})


@login_required
@require_http_methods(["POST"])
def course_kp_add(request, pk):
    """Manually add a knowledge point to a course (instructor review)."""
    course = get_object_or_404(Course, pk=pk)
    if not _can_manage_course(request.user, course):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body or '{}')
    except ValueError:
        data = {}
    title = (data.get('title') or '').strip()
    description = (data.get('description') or '').strip()
    difficulty = data.get('difficulty', 'beginner')
    chapter_id = data.get('chapter_id')

    if not title:
        return JsonResponse({'error': '知识点名称不能为空'}, status=400)
    if difficulty not in ('beginner', 'intermediate', 'advanced'):
        difficulty = 'beginner'
    chapter = Chapter.objects.filter(pk=chapter_id, course=course).first()

    from django.db import IntegrityError
    try:
        kp = KnowledgePoint.objects.create(
            course=course, chapter=chapter, title=title[:200],
            description=description, difficulty=difficulty,
            order=course.knowledge_points.count() + 1,
            created_by=request.user)
    except IntegrityError:
        return JsonResponse({'error': '该知识点已存在'}, status=400)
    return _kp_response_ok({
        'kp': {'id': kp.id, 'title': kp.title, 'description': kp.description,
               'difficulty': kp.difficulty},
        'message': f'已添加知识点《{kp.title}》',
    })


@login_required
@require_http_methods(["POST"])
def kp_update(request, pk):
    """Edit a knowledge point (title/description/difficulty/chapter)."""
    kp = get_object_or_404(KnowledgePoint, pk=pk)
    if not _can_manage_course(request.user, kp.course):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body or '{}')
    except ValueError:
        data = {}
    title = (data.get('title') or '').strip()
    if not title:
        return JsonResponse({'error': '知识点名称不能为空'}, status=400)

    kp.title = title[:200]
    kp.description = (data.get('description') or '').strip()
    if data.get('difficulty') in ('beginner', 'intermediate', 'advanced'):
        kp.difficulty = data['difficulty']
    chapter = Chapter.objects.filter(pk=data.get('chapter_id'),
                                     course=kp.course).first()
    kp.chapter = chapter or kp.chapter

    # T35: manual prerequisite editing — same-course KPs only; self and
    # cycle-forming edges are silently dropped (server never stores cycles).
    if 'prerequisite_ids' in data:
        from .models import prereq_would_cycle
        ids = set()
        for raw in data.get('prerequisite_ids') or []:
            try:
                ids.add(int(raw))
            except (TypeError, ValueError):
                continue
        valid = set(KnowledgePoint.objects.filter(
            pk__in=ids, course=kp.course).values_list('pk', flat=True))
        valid.discard(kp.id)
        valid = {p for p in valid if not prereq_would_cycle(kp.id, p)}
        kp.prerequisites.set(valid)

    from django.db import IntegrityError
    try:
        kp.save()
    except IntegrityError:
        return JsonResponse({'error': '该知识点已存在'}, status=400)
    return _kp_response_ok({
        'kp': {'id': kp.id, 'title': kp.title, 'description': kp.description,
               'difficulty': kp.difficulty},
        'message': f'知识点已更新：{kp.title}',
    })


@login_required
@require_http_methods(["POST"])
def kp_delete(request, pk):
    """Delete a knowledge point (M2M links to exercises/questions clear
    automatically)."""
    kp = get_object_or_404(KnowledgePoint, pk=pk)
    if not _can_manage_course(request.user, kp.course):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    title = kp.title
    kp.delete()
    return _kp_response_ok({'message': f'已删除知识点《{title}》'})


# ---------------------------------------------------------------------------
# Knowledge-point prerequisites (plan v3 1.3 — AI suggest + confirm)
# ---------------------------------------------------------------------------


@login_required
@require_http_methods(["POST"])
def course_prereq_suggest(request, pk):
    """Queue AI prerequisite-pair suggestions for a course (async + polling)."""
    course = get_object_or_404(Course, pk=pk)
    if not _can_manage_course(request.user, course):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)

    from celery import current_app
    from .tasks import prereq_status, suggest_prereqs_task

    suggest_prereqs_task.delay(course.id)
    if current_app.conf.task_always_eager:
        return JsonResponse({'queued': False, 'status': prereq_status(course.id)})
    return JsonResponse({'queued': True})


@login_required
def course_prereq_status(request, pk):
    course = get_object_or_404(Course, pk=pk)
    if not _can_manage_course(request.user, course):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from .tasks import prereq_status
    return JsonResponse(prereq_status(course.id))


@login_required
@require_http_methods(["POST"])
def course_prereq_apply(request, pk):
    """Apply ONE suggested (or manual) prerequisite pair — the confirmed
    write path; cycle-forming edges are rejected (never stored)."""
    course = get_object_or_404(Course, pk=pk)
    if not _can_manage_course(request.user, course):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body or '{}')
        kp_id = int(data.get('kp_id'))
        prereq_id = int(data.get('prereq_id'))
    except (TypeError, ValueError):
        return JsonResponse({'error': '参数错误'}, status=400)

    kp = KnowledgePoint.objects.filter(pk=kp_id, course=course).first()
    prereq = KnowledgePoint.objects.filter(pk=prereq_id, course=course).first()
    if kp is None or prereq is None:
        return JsonResponse({'error': '知识点不存在或不属于本课程'}, status=400)

    from .models import prereq_would_cycle
    if prereq_would_cycle(kp_id, prereq_id):
        return JsonResponse({'error': '该前置关系会形成循环依赖，已拒绝'}, status=400)
    kp.prerequisites.add(prereq)
    return _kp_response_ok({
        'message': f'已设置前置：{prereq.title} → {kp.title}',
    })


# ---------------------------------------------------------------------------
# Cell-level AI generation (lesson editor AI toolbar — four skills)
# ---------------------------------------------------------------------------


def _cell_ai_guard(request, cell):
    """Shared permission/config guard for cell AI endpoints."""
    if not _can_edit_lesson(request.user, cell.lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)
    return None


def _cell_image_ai_guard(request, cell):
    """Permission guard + image-specific config gate.

    Image generation can run without a text-model key: a text-model key OR
    the Doubao token (doubao_pic) satisfies the AI gate.
    """
    if not _can_edit_lesson(request.user, cell.lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from apps.ai_agents.ai_config import image_token, is_configured
    if not is_configured() and not image_token():
        return ai_unconfigured_error(status=400)
    return None


def _cell_video_ai_guard(request, cell):
    """Permission guard + video-specific config gate.

    Like images, video generation can run without a text-model key: a
    text-model key OR the Doubao token (doubao_pic, shared by the Seedream
    and Seedance backends) satisfies the AI gate.
    """
    if not _can_edit_lesson(request.user, cell.lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from apps.ai_agents.ai_config import is_configured, video_token
    if not is_configured() and not video_token():
        return ai_unconfigured_error(status=400)
    return None


def _cell_ai_context(cell, max_neighbor_chars=1500, max_grounding_chars=1200):
    """小节上下文：课程/章节/小节标题 + 前面单元格内容 + 素材接地。

    供单元格 AI 处理（指令式）保持与本小节一致——不偏离小节主题、不重复
    前面单元格已讲过的内容。
    """
    lesson = cell.lesson
    chapter = lesson.chapter
    course = chapter.course
    parts = [
        f'[课程/章节/小节] 课程《{course.title}》 / 章节「{chapter.title}」'
        f' / 小节「{lesson.title}」'
    ]
    prev_cells = list(Cell.objects.filter(
        lesson=lesson, order__lt=cell.order).order_by('-order')[:4])
    if prev_cells:
        excerpts = []
        used = 0
        for c in reversed(prev_cells):
            if c.cell_type == 'text':
                text = (c.data.get('markdown') or '').strip()
                kind = '文本'
            elif c.cell_type == 'code':
                text = (c.data.get('source') or '').strip()
                kind = '代码'
            else:
                continue
            if not text:
                continue
            if used + len(text) > max_neighbor_chars:
                excerpts.append(f'（前文节选，{kind}）…\n'
                                + text[:max_neighbor_chars - used])
                used = max_neighbor_chars
                break
            excerpts.append(text)
            used += len(text)
        if excerpts:
            parts.append(
                '[前面单元格的内容——保持连贯、不要重复它们已讲的内容]\n'
                + '\n\n'.join(excerpts))
    try:
        from apps.chat.notebook_tools import course_source, find_related_sections
        query = f'{course.title} {chapter.title} {lesson.title}'
        grounding = find_related_sections(
            query, source_notebook=course_source(course) or None)
        if grounding:
            parts.append('[课程素材（接地）]\n' + grounding[:max_grounding_chars])
    except Exception as e:
        logger.warning('cell AI grounding skipped: %s', e)
    return '\n\n'.join(parts)


@login_required
@require_http_methods(["POST"])
@rate_limit('cell_ai_text')
def cell_ai_text(request, pk):
    """TextSkill: fill/revise a text cell with AI-generated markdown.

    指令式处理：输入框内容作为**指令**（如「补充示例」「改成表格」），
    结合小节上下文（课程/章节/小节 + 前面单元格 + 素材接地）与当前单元格
    内容执行；单元格为空时按指令围绕小节主题新写。
    """
    cell = get_object_or_404(Cell, pk=pk)
    guard = _cell_ai_guard(request, cell)
    if guard:
        return guard
    try:
        data = json.loads(request.body or '{}')
        instruction = (data.get('instruction') or data.get('topic') or '').strip()
        if not instruction:
            return JsonResponse({
                'error': '请输入处理指令（如「补充示例」「改成表格」）'}, status=400)
        current = (data.get('current') or '').strip()
        existing = current if current else (cell.data.get('markdown') or '').strip()
        context = _cell_ai_context(cell)
        from apps.ai_agents.skills import TextSkill
        skill = TextSkill()
        result = (skill.revise(instruction, existing=existing, context=context)
                  if existing else skill.run(instruction, context=context))
        if not result.get('content'):
            return JsonResponse({'error': 'AI 返回内容为空，请重试'}, status=400)
        return JsonResponse({'success': True, 'content': result['content']})
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
@rate_limit('cell_ai_code')
def cell_ai_code(request, pk):
    """CodeSkill: fill/revise a code cell with AI-generated Python.

    与文本单元格一致：输入框为**指令**，结合小节上下文与当前代码执行。
    """
    cell = get_object_or_404(Cell, pk=pk)
    guard = _cell_ai_guard(request, cell)
    if guard:
        return guard
    try:
        data = json.loads(request.body or '{}')
        instruction = (data.get('instruction') or data.get('topic') or '').strip()
        if not instruction:
            return JsonResponse({
                'error': '请输入处理指令（如「改成函数形式」「补充注释」）'}, status=400)
        current = (data.get('current') or '').strip()
        existing = current if current else (cell.data.get('source') or '').strip()
        context = _cell_ai_context(cell)
        from apps.ai_agents.skills import CodeSkill
        skill = CodeSkill()
        result = (skill.revise(instruction, existing=existing, context=context)
                  if existing else skill.run(instruction, context=context))
        if not result.get('content'):
            return JsonResponse({'error': 'AI 返回内容为空，请重试'}, status=400)
        return JsonResponse({'success': True, 'content': result['content']})
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
@rate_limit('cell_ai_manim')
def cell_ai_manim(request, pk):
    """Manim 动画单元格：AI 生成/修改 Manim 程序（指令式，兼容已有脚本）。"""
    cell = get_object_or_404(Cell, pk=pk)
    guard = _cell_ai_guard(request, cell)
    if guard:
        return guard
    try:
        data = json.loads(request.body or '{}')
        instruction = (data.get('instruction') or data.get('topic') or '').strip()
        if not instruction:
            return JsonResponse({
                'error': '请输入动画描述（如「函数 f(x)=x² 的切线动画」）'},
                status=400)
        current = (data.get('current') or '').strip()
        existing = current if current else (cell.data.get('script') or '').strip()
        from apps.ai_agents.skills import VideoSkill
        from apps.ai_agents.skill_config import skill_params
        result = VideoSkill().generate_script(
            instruction, existing=existing,
            difficulty=cell.lesson.chapter.course.difficulty_level,
            duration=skill_params('video_generation')['default_duration'])
        if not result.get('script'):
            return JsonResponse(
                {'error': result.get('error') or 'AI 未能生成动画程序，请重试'},
                status=400)
        return JsonResponse({'success': True, 'script': result['script']})
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
@rate_limit('cell_manim_render')
def cell_manim_render(request, pk):
    """Manim 动画单元格：渲染当前程序（手写/粘贴或 AI 生成）为视频。

    纯本地渲染（脚本校验 + Manim + FFmpeg），不依赖 AI 密钥；异步任务
    执行，前端轮询 cell-manim-status。
    """
    cell = get_object_or_404(Cell, pk=pk)
    if not _can_edit_lesson(request.user, cell.lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    try:
        data = json.loads(request.body or '{}')
        script = (data.get('script') or '').strip()
        if not script:
            return JsonResponse({'error': '程序为空——请先编写或 AI 生成动画程序'},
                                status=400)
        from apps.video_generator.script_validator import validate_script
        problems = validate_script(script)
        if problems:
            return JsonResponse(
                {'error': '脚本校验失败: ' + '; '.join(problems[:3])}, status=400)
        from celery import current_app
        from .tasks import cell_manim_status, render_cell_manim_task

        render_cell_manim_task.delay(cell.id, script)
        if current_app.conf.task_always_eager:
            return JsonResponse({
                'success': True, 'queued': False,
                'status': cell_manim_status(cell.id),
            })
        return JsonResponse({
            'success': True, 'queued': True,
            'message': '渲染任务已提交，前端将轮询进度',
        })
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["GET"])
def cell_manim_status_view(request, pk):
    """Manim 渲染进度（轮询端点）。"""
    cell = get_object_or_404(Cell, pk=pk)
    if not _can_edit_lesson(request.user, cell.lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from .tasks import cell_manim_status
    return JsonResponse({'success': True, 'status': cell_manim_status(cell.id)})


@login_required
@require_http_methods(["POST"])
@rate_limit('cell_ai_image')
def cell_ai_image(request, pk):
    """ImageSkill: text-to-image via Doubao Seedream (default) or a Manim
    still frame — the skill falls back automatically (synchronous)."""
    cell = get_object_or_404(Cell, pk=pk)
    guard = _cell_image_ai_guard(request, cell)
    if guard:
        return guard
    try:
        data = json.loads(request.body or '{}')
        description = (data.get('description') or '').strip()
        if not description:
            return JsonResponse({'error': '请填写画面描述'}, status=400)

        from apps.ai_agents.skills import ImageSkill
        from apps.ai_agents.skill_config import skill_params
        result = ImageSkill().run(description)
        if result.get('backend') == 'doubao_seedream':
            # Both backends failed (Seedream AND its automatic Manim
            # fallback) — that is the only way to land here unsuccessfully.
            if not result.get('success'):
                return JsonResponse(
                    {'error': result.get('error', 'AI 生图失败，请重试')}, status=500)
            return JsonResponse({
                'success': True,
                'url': result['url'],
                'caption': description[:200],
                'duration_ms': result.get('duration_ms'),
                'backend': 'doubao_seedream',
            })
        script = result.get('script', '')
        if not script:
            return JsonResponse({
                'error': result.get('error') or 'AI 未能生成配图脚本，请重试'
            }, status=400)
        if not result.get('validated', True):
            return JsonResponse({'error': result.get('error', '脚本校验失败')},
                                status=400)

        from apps.video_generator.manim_engine import render_script
        params = skill_params('image_generation')
        rendered = render_script(script, still=True,
                                 timeout=params['render_timeout'])
        if not rendered.get('success'):
            return JsonResponse(
                {'error': rendered.get('error', '渲染失败')}, status=500)

        import os
        from django.conf import settings
        rel = os.path.relpath(rendered['image_path'],
                              settings.MEDIA_ROOT).replace(os.sep, '/')
        url = f'{settings.MEDIA_URL}{rel}'
        return JsonResponse({
            'success': True,
            'url': url,
            'caption': description[:200],
            'duration_ms': rendered.get('duration_ms'),
        })
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["POST"])
@rate_limit('cell_ai_video')
def cell_ai_video(request, pk):
    """VideoSkill: text-to-video — Doubao Seedance direct or a Manim
    animation, both run by the Celery task (frontend polls the status)."""
    cell = get_object_or_404(Cell, pk=pk)
    guard = _cell_video_ai_guard(request, cell)
    if guard:
        return guard
    try:
        data = json.loads(request.body or '{}')
        topic = (data.get('topic') or '').strip()
        if not topic:
            return JsonResponse({'error': '请填写动画主题'}, status=400)

        from celery import current_app
        from .tasks import generate_cell_video_task

        generate_cell_video_task.delay(cell.id, topic)
        if current_app.conf.task_always_eager:
            from .tasks import cell_video_status
            return JsonResponse({
                'success': True, 'queued': False,
                'status': cell_video_status(cell.id),
            })
        return JsonResponse({
            'success': True, 'queued': True,
            'message': '动画渲染任务已提交，前端将轮询进度',
        })
    except Exception as e:
        return _error_response(e)


@login_required
@require_http_methods(["GET"])
def cell_video_status_view(request, pk):
    """Poll the text-to-animation task for one video cell."""
    cell = get_object_or_404(Cell, pk=pk)
    if not _can_edit_lesson(request.user, cell.lesson):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from .tasks import cell_video_status
    return JsonResponse({'success': True, 'status': cell_video_status(cell.id)})


# ---------------------------------------------------------------------------
# 工程案例库（申报书批次③·D1）
# ---------------------------------------------------------------------------


def _parse_case_steps(request) -> list:
    try:
        steps = json.loads(request.POST.get('steps', '[]') or '[]')
        if not isinstance(steps, list):
            return []
        return [s for s in steps if isinstance(s, dict)
                and str(s.get('title', '')).strip()][:30]
    except ValueError:
        return []


def _parse_case_images(request) -> list:
    try:
        images = json.loads(request.POST.get('images', '[]') or '[]')
        if not isinstance(images, list):
            return []
        return [i for i in images if isinstance(i, dict)
                and str(i.get('url', '')).strip()][:20]
    except ValueError:
        return []


def _parse_case_kps(request, course) -> list:
    ids = []
    for raw in request.POST.getlist('knowledge_points'):
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    return list(course.knowledge_points.filter(id__in=ids))


@login_required
@require_http_methods(["POST"])
def instructor_case_create(request, slug):
    """Create an engineering case for a course (instructor/staff)."""
    from .models import EngineeringCase
    course = get_object_or_404(Course, slug=slug)
    if not (request.user == course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    title = (request.POST.get('title') or '').strip()
    if not title:
        messages.error(request, '案例名称不能为空')
        return redirect('learning:instructor-course-manage', slug=slug)

    case = EngineeringCase.objects.create(
        course=course,
        title=title[:200],
        description=(request.POST.get('description') or '').strip(),
        background=(request.POST.get('background') or '').strip(),
        steps=_parse_case_steps(request),
        images=_parse_case_images(request),
        ai_animation_url=(request.POST.get('ai_animation_url') or '').strip(),
        order=course.engineering_cases.count(),
        created_by=request.user,
    )
    case.knowledge_points.set(_parse_case_kps(request, course))
    messages.success(request, f'工程案例《{title}》已添加')
    return redirect('learning:instructor-course-manage', slug=slug)


@login_required
@require_http_methods(["POST"])
def instructor_case_edit(request, pk):
    """Edit an engineering case (course manager only)."""
    from .models import EngineeringCase
    case = get_object_or_404(EngineeringCase, pk=pk)
    if not (request.user == case.course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    title = (request.POST.get('title') or '').strip()
    if not title:
        messages.error(request, '案例名称不能为空')
        return redirect('learning:instructor-course-manage',
                        slug=case.course.slug)
    case.title = title[:200]
    case.description = (request.POST.get('description') or '').strip()
    case.background = (request.POST.get('background') or '').strip()
    case.steps = _parse_case_steps(request)
    case.images = _parse_case_images(request)
    case.ai_animation_url = (request.POST.get('ai_animation_url') or '').strip()
    case.save()
    case.knowledge_points.set(_parse_case_kps(request, case.course))
    messages.success(request, f'工程案例《{title}》已更新')
    return redirect('learning:instructor-course-manage', slug=case.course.slug)


@login_required
@require_http_methods(["POST"])
def instructor_case_delete(request, pk):
    """Delete an engineering case (course manager only)."""
    from .models import EngineeringCase
    case = get_object_or_404(EngineeringCase, pk=pk)
    if not (request.user == case.course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    title = case.title
    case.delete()
    messages.success(request, f'工程案例《{title}》已删除')
    return redirect('learning:instructor-course-manage', slug=case.course.slug)


class EngineeringCaseDetailView(LoginRequiredMixin, DetailView):
    """Engineering case detail (students read background/steps/images)."""
    model = EngineeringCase
    template_name = 'learning/engineering_case_detail.html'
    context_object_name = 'case'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().select_related('course').prefetch_related(
            'knowledge_points')
        if user.is_staff:
            return qs
        return qs.filter(course__is_published=True)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context['can_manage'] = (
            user.is_authenticated and
            (user == self.object.course.instructor or user.is_staff))
        return context


@login_required
@require_http_methods(["POST"])
def case_ai_animation(request, pk):
    """AI 生成工程案例演示动画（申报书 D1 二期）：异步任务 + 轮询。"""
    case = get_object_or_404(EngineeringCase, pk=pk)
    if not (request.user == case.course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    from apps.ai_agents.ai_config import is_configured, video_token
    if not is_configured() and not video_token():
        return ai_unconfigured_error(status=400)

    try:
        topic = (json.loads(request.body or '{}').get('topic') or '').strip()
    except ValueError:
        topic = ''
    if not topic:
        topic = f'{case.title}：{case.description}'[:100]

    from celery import current_app
    from .tasks import case_anim_status, generate_case_animation_task

    generate_case_animation_task.delay(case.id, topic)
    if current_app.conf.task_always_eager:
        return JsonResponse({'success': True, 'queued': False,
                             'status': case_anim_status(case.id)})
    return JsonResponse({'success': True, 'queued': True})


@login_required
def case_anim_status_view(request, pk):
    case = get_object_or_404(EngineeringCase, pk=pk)
    if not (request.user == case.course.instructor or request.user.is_staff):
        return JsonResponse({'error': 'Permission denied'}, status=403)
    from .tasks import case_anim_status
    return JsonResponse(case_anim_status(case.id))
