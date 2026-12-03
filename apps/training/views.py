from django.shortcuts import render, get_object_or_404, redirect, reverse
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import ListView, DetailView
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods
from django.contrib import messages
import json

from .models import Exercise, Hint, Submission, HintUsage
from apps.accounts.models import StudentProfile
from apps.learning.models import Course, Enrollment
from apps.core.rate_limit import rate_limit


@login_required
def leaderboard(request):
    """Top students by total points (gamification)."""
    profiles = StudentProfile.objects.select_related('user').filter(
        user__user_type='student'
    ).order_by('-total_points', '-total_exercises_completed')[:20]
    return render(request, 'training/leaderboard.html', {
        'profiles': profiles,
    })


class ExerciseListView(LoginRequiredMixin, ListView):
    """Display all exercises with filtering"""
    model = Exercise
    template_name = 'training/exercise_list.html'
    context_object_name = 'exercises'
    paginate_by = 12

    def get_queryset(self):
        queryset = Exercise.objects.all().select_related('course').prefetch_related(
            'knowledge_points')

        # Filter by difficulty
        difficulty = self.request.GET.get('difficulty')
        if difficulty:
            queryset = queryset.filter(difficulty=difficulty)

        # Filter by course
        course_id = self.request.GET.get('course')
        if course_id:
            queryset = queryset.filter(course_id=course_id)

        # Filter by knowledge point (plan v3 2.2: weak-point practice)
        kp_id = self.request.GET.get('knowledge_point')
        if kp_id:
            queryset = queryset.filter(knowledge_points__id=kp_id).distinct()

        # Search by title
        search = self.request.GET.get('search')
        if search:
            queryset = queryset.filter(title__icontains=search)

        # C1 自适应推荐：学生的薄弱知识点集合（一次计算，筛选与徽标共用）
        self._weak_kp_ids = set()
        user = self.request.user
        if user.is_authenticated and user.user_type == 'student':
            from apps.learning.models import Enrollment
            from .mastery import kp_mastery
            for enrollment in Enrollment.objects.filter(
                    student=user, is_active=True).select_related('course'):
                for row in kp_mastery(user, enrollment.course):
                    if row['state'] != '已掌握':
                        self._weak_kp_ids.add(row['kp'].id)
            if self.request.GET.get('recommended') == '1' and \
                    self._weak_kp_ids:
                queryset = queryset.filter(
                    knowledge_points__in=self._weak_kp_ids).distinct()

        # Meaningful progression: beginner → intermediate → advanced
        # (plain order_by('difficulty') would sort alphabetically)
        from django.db.models import Case, F, IntegerField, Value, When
        difficulty_rank = Case(
            When(difficulty='beginner', then=Value(0)),
            When(difficulty='intermediate', then=Value(1)),
            When(difficulty='advanced', then=Value(2)),
            default=Value(9),
            output_field=IntegerField(),
        )
        queryset = queryset.annotate(difficulty_rank=difficulty_rank)
        if self.request.GET.get('group') == '1':
            # 按课程分组（用户反馈）：课程排前、未关联课程排最后，
            # 组内保持难度递进
            return queryset.order_by(
                F('course_id').asc(nulls_last=True),
                'difficulty_rank', '-created_at')
        return queryset.order_by('difficulty_rank', '-created_at')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['can_create'] = (
            self.request.user.is_staff or self.request.user.user_type == 'instructor'
        )
        context['group_by_course'] = self.request.GET.get('group') == '1'
        context['filter_course'] = (self.request.GET.get('course') or '').strip()

        # Course dropdown: courses that actually have exercises
        from apps.learning.models import Course
        context['filter_courses'] = (
            Course.objects.filter(exercises__isnull=False)
            .distinct().order_by('title'))

        # C1 自适应练习推荐（申报书 P2）：薄弱知识点匹配的练习打「推荐」
        # 徽标，?recommended=1 只看推荐（集合在 get_queryset 已计算）
        weak_kp_ids = getattr(self, '_weak_kp_ids', set())
        context['weak_kp_ids'] = weak_kp_ids
        recommended_ids = []
        for exercise in context['exercises']:
            if weak_kp_ids & set(
                    exercise.knowledge_points.values_list('id', flat=True)):
                recommended_ids.append(exercise.id)
        context['recommended_exercise_ids'] = recommended_ids
        context['recommended_only'] = self.request.GET.get('recommended') == '1'

        # Add user's completion status if authenticated
        if self.request.user.is_authenticated:
            completed_exercises = Submission.objects.filter(
                student=self.request.user,
                status='passed'
            ).values_list('exercise_id', flat=True)
            context['completed_exercises'] = list(completed_exercises)

        # Knowledge-point filter context (weak-point practice entry)
        kp_id = self.request.GET.get('knowledge_point')
        if kp_id:
            from apps.learning.models import KnowledgePoint
            kp = KnowledgePoint.objects.filter(pk=kp_id).select_related(
                'course').first()
            context['filter_kp'] = kp
            context['filter_kp_course'] = kp.course if kp else None
        return context


@login_required
def learning_report_view(request):
    """Student learning report (申报书 P0·B1): per-course 学情报告 —
    mastery distribution, wrong-question stats, submission/exam overview,
    weak-point diagnosis + correction suggestions."""
    from apps.learning.models import Enrollment
    from .learning_report import course_report

    enrollments = Enrollment.objects.filter(
        student=request.user, is_active=True).select_related('course')
    if not enrollments.exists():
        return render(request, 'training/learning_report.html', {
            'report': None, 'courses': []})

    course = None
    course_id = request.GET.get('course')
    if course_id:
        course = next((e.course for e in enrollments
                       if str(e.course.id) == str(course_id)), None)
    course = course or enrollments[0].course

    context = {
        'report': course_report(request.user, course),
        'courses': [e.course for e in enrollments],
        'selected_course': course,
    }
    return render(request, 'training/learning_report.html', context)


class ExerciseDetailView(LoginRequiredMixin, DetailView):
    """Display exercise details with code editor"""
    model = Exercise
    template_name = 'training/exercise_detail.html'
    context_object_name = 'exercise'
    slug_field = 'slug'
    slug_url_kwarg = 'slug'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Instructor tools (AI modification)
        context['can_modify'] = (
            self.request.user.is_staff or self.request.user.user_type == 'instructor'
        )

        # Get student's previous submissions
        all_submissions = Submission.objects.filter(
            exercise=self.object,
            student=self.request.user
        ).order_by('-submitted_at')

        context['submissions'] = all_submissions[:5]

        # Get best submission (most recent passed)
        best_submission = all_submissions.filter(status='passed').first()
        context['best_submission'] = best_submission

        # Get hints (don't reveal content yet)
        hints = self.object.hints.all().order_by('order')
        context['hints_count'] = hints.count()
        context['hints'] = hints

        # Get hints already viewed by user
        viewed_hints = HintUsage.objects.filter(
            student=self.request.user,
            hint__exercise=self.object
        ).values_list('hint_id', flat=True)
        context['viewed_hints'] = list(viewed_hints)

        # Calculate hints used count for this exercise
        context['hints_used_count'] = len(viewed_hints)

        return context


def _allowed_kps(user):
    """Knowledge points an instructor may bind exercises to (own courses;
    staff may bind any)."""
    from apps.learning.models import KnowledgePoint
    qs = KnowledgePoint.objects.select_related('course')
    if not user.is_staff:
        qs = qs.filter(course__instructor=user)
    return qs.order_by('course__title', 'order', 'id')


@login_required
@require_http_methods(["POST"])
@rate_limit('exercise_submit', limit=10, window_seconds=60)
def submit_solution(request, slug):
    """Submit code solution for grading"""
    exercise = get_object_or_404(Exercise, slug=slug)

    try:
        data = json.loads(request.body)
        code = data.get('code', '')

        if not code:
            return JsonResponse({'error': 'No code provided'}, status=400)

        # Reject oversized submissions early (the sandbox has the same cap)
        from apps.code_runner.executor import MAX_CODE_LENGTH
        if len(code) > MAX_CODE_LENGTH:
            return JsonResponse({
                'error': f'代码过长（最多 {MAX_CODE_LENGTH} 字符）'
            }, status=400)

        # Count hints used for this exercise
        hints_used = HintUsage.objects.filter(
            student=request.user,
            hint__exercise=exercise
        ).count()

        # Create submission
        submission = Submission.objects.create(
            exercise=exercise,
            student=request.user,
            code=code,
            hints_used=hints_used
        )

        # Grade the submission — via Celery when a broker is configured,
        # inline otherwise (dev default). Refresh if it graded inline.
        from .tasks import grade_submission_async
        graded_inline = grade_submission_async(submission.id)
        if graded_inline:
            submission.refresh_from_db()

        return JsonResponse({
            'success': True,
            'submission_id': submission.id,
            'status': submission.status,
            'tests_passed': submission.tests_passed,
            'tests_total': submission.tests_total,
            'points_awarded': submission.points_awarded,
            'execution_time_ms': submission.execution_time_ms,
            'output': submission.output,
            'error_message': submission.error_message
        })

    except Exception as e:
        # Don't leak internal details to students (except in DEBUG)
        import logging
        logger = logging.getLogger(__name__)
        logger.exception('submit_solution failed')
        from django.conf import settings
        if getattr(settings, 'DEBUG', False):
            return JsonResponse({'error': str(e)}, status=500)
        return JsonResponse({'error': '提交失败，请重试'}, status=500)


@login_required
@require_http_methods(["POST"])
def view_hint(request, hint_id):
    """View a hint (with point penalty)"""
    hint = get_object_or_404(Hint, pk=hint_id)

    # Check if already viewed
    hint_usage, created = HintUsage.objects.get_or_create(
        student=request.user,
        hint=hint
    )

    if created:
        # Deduct points from student profile (atomic F() update, floored at 0)
        if hasattr(request.user, 'student_profile'):
            from django.db.models import F
            from django.db.models.functions import Greatest
            StudentProfile.objects.filter(pk=request.user.student_profile.pk).update(
                total_points=Greatest(F('total_points') - hint.points_penalty, 0)
            )

        return JsonResponse({
            'success': True,
            'first_view': True,
            'content': hint.content,
            'points_penalty': hint.points_penalty
        })
    else:
        # Already viewed, no penalty
        return JsonResponse({
            'success': True,
            'first_view': False,
            'content': hint.content,
            'points_penalty': 0
        })


@login_required
def exercise_edit(request, pk):
    """Edit an existing exercise (instructor/staff) — reuses the create form."""
    exercise = get_object_or_404(Exercise, pk=pk)
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden('Only instructors can edit exercises')

    if request.method == 'POST':
        try:
            import json as _json

            title = (request.POST.get('title') or '').strip()
            description = (request.POST.get('description') or '').strip()
            if not title or not description:
                messages.error(request, '标题与题目描述不能为空')
                return redirect('training:exercise-edit', pk=exercise.pk)

            try:
                test_cases = _json.loads(request.POST.get('test_cases', '[]'))
                if not isinstance(test_cases, list) or not test_cases:
                    raise ValueError('test_cases 必须是非空 JSON 数组')
            except (ValueError, _json.JSONDecodeError) as e:
                messages.error(request, f'测试用例格式错误: {e}')
                return redirect('training:exercise-edit', pk=exercise.pk)

            exercise.title = title
            exercise.description = description
            exercise.difficulty = request.POST.get('difficulty', exercise.difficulty)
            exercise.points = int(request.POST.get('points', exercise.points))
            exercise.starter_code = request.POST.get('starter_code', '')
            exercise.solution_code = request.POST.get('solution_code', '')
            exercise.test_cases = test_cases
            exercise.save()

            exercise.hints.all().delete()
            for i in range(1, 4):
                hint_text = (request.POST.get(f'hint_{i}') or '').strip()
                penalty = int(request.POST.get(f'hint_penalty_{i}', 2))
                if hint_text:
                    Hint.objects.create(
                        exercise=exercise, content=hint_text, order=i,
                        points_penalty=penalty)

            exercise.knowledge_points.set(
                _allowed_kps(request.user).filter(
                    pk__in=request.POST.getlist('knowledge_points')))

            messages.success(request, f'练习《{exercise.title}》已更新')
            return redirect('training:exercise-detail', slug=exercise.slug)
        except Exception as e:
            messages.error(request, f'保存失败: {e}')
            return redirect('training:exercise-edit', pk=exercise.pk)

    hints = list(exercise.hints.all().order_by('order'))
    import json as _json
    context = {
        'courses': Course.objects.filter(is_published=True),
        'editing': True,
        'exercise': exercise,
        'hints_list': hints,
        'hint_contents': {str(i + 1): (hints[i].content if i < len(hints) else '')
                          for i in range(3)},
        'hint_penalties': {str(i + 1): (hints[i].points_penalty if i < len(hints) else i + 2)
                           for i in range(3)},
        'test_cases_json': _json.dumps(exercise.test_cases, ensure_ascii=False),
        'knowledge_points': _allowed_kps(request.user),
        'selected_kp_ids': list(
            exercise.knowledge_points.values_list('id', flat=True)),
    }
    return render(request, 'training/exercise_form.html', context)


@login_required
@require_http_methods(["POST"])
def exercise_delete(request, pk):
    """Delete an exercise. Refuses when submissions exist unless force=1."""
    exercise = get_object_or_404(Exercise, pk=pk)
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    data = json.loads(request.body or '{}')
    force = str(data.get('force', '')) == '1'
    submission_count = exercise.submissions.count()

    if submission_count and not force:
        return JsonResponse({
            'success': False,
            'error': f'该练习已有 {submission_count} 次提交记录。删除会连同学生提交历史一起移除——'
                     f'如确认删除请带上 force=1。'
        }, status=400)

    exercise.delete()
    return JsonResponse({'success': True, 'message': '练习已删除'})


@login_required
@require_http_methods(["POST"])
def exercises_bulk_delete(request):
    """Bulk-delete selected exercises (plan v3 3.5). Same protection as the
    single delete: exercises with submission history require force=1."""
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body or '{}')
        ids = list({int(i) for i in (data.get('ids') or [])})[:200]
    except (TypeError, ValueError):
        return JsonResponse({'error': '参数错误'}, status=400)
    if not ids:
        return JsonResponse({'error': '未选择练习'}, status=400)

    force = str(data.get('force', '')) == '1'
    exercises = Exercise.objects.filter(pk__in=ids)
    protected = exercises.filter(submissions__isnull=False).distinct()

    if protected.exists() and not force:
        titles = list(protected.values_list('title', flat=True)[:5])
        return JsonResponse({
            'success': False,
            'error': f'{protected.count()} 个练习已有提交历史，删除会连同学生提交记录一起移除',
            'protected_titles': titles,
        }, status=409)

    deleted = exercises.count()
    exercises.delete()  # cascades to submissions — report exercises only
    return JsonResponse({'success': True, 'deleted': deleted,
                         'message': f'已删除 {deleted} 个练习'})


@login_required
@require_http_methods(["POST"])
@rate_limit('exercise_ai_draft', limit=20, window_seconds=3600)
def exercise_ai_draft(request):
    """AI-generate an exercise draft for the create form (no DB save).

    The instructor reviews the returned fields (frontend fills the form),
    then submits the regular create flow. Skill mode: sandbox-validated
    before returning.
    """
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body)
        topic = (data.get('topic') or '').strip()
        difficulty = data.get('difficulty', 'beginner')

        # Knowledge-point-driven draft: when a KP id is given, the topic is
        # the knowledge point itself (grounded generation); permission is
        # checked against the KP's course instructor.
        knowledge_point_id = data.get('knowledge_point_id')
        if knowledge_point_id:
            from apps.learning.models import KnowledgePoint
            kp = KnowledgePoint.objects.filter(pk=knowledge_point_id).first()
            if kp is None:
                return JsonResponse({'error': '知识点不存在'}, status=404)
            if not (request.user == kp.course.instructor or request.user.is_staff):
                return JsonResponse({'error': 'Permission denied'}, status=403)
            topic = f'{kp.course.title}：{kp.title}'
            difficulty = kp.difficulty
        elif not topic:
            return JsonResponse({'error': '主题不能为空'}, status=400)

        from apps.ai_agents.ai_config import is_configured
        if not is_configured():
            return JsonResponse({'error': 'AI 服务未配置（缺少 API 密钥）'}, status=400)

        from apps.ai_agents.skills import ExerciseSkill
        result = ExerciseSkill().run(topic, difficulty)
        exercise = result['exercise']
        if not isinstance(exercise, dict) or not exercise.get('title'):
            return JsonResponse({'error': 'AI 返回结果无效，请重试'}, status=400)

        return JsonResponse({
            'success': True,
            'exercise': exercise,
            'validated': result['validated'],
            'validation_message': result['validation_message'],
            'attempts': result['attempts'],
            'knowledge_point_id': knowledge_point_id,
        })
    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.exception('exercise_ai_draft failed')
        from django.conf import settings
        if getattr(settings, 'DEBUG', False):
            return JsonResponse({'error': str(e)}, status=500)
        return JsonResponse({'error': '生成失败，请重试'}, status=500)


@login_required
def exercise_create(request):
    """Create an exercise (instructor/staff) — title, code, test cases, hints."""
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden('Only instructors can create exercises')

    if request.method == 'POST':
        try:
            import json as _json

            title = (request.POST.get('title') or '').strip()
            description = (request.POST.get('description') or '').strip()
            difficulty = request.POST.get('difficulty', 'beginner')
            points = int(request.POST.get('points', 10))
            starter_code = request.POST.get('starter_code', '')
            solution_code = request.POST.get('solution_code', '')
            course_id = request.POST.get('course_id') or None

            if not title or not description:
                messages.error(request, '标题与题目描述不能为空')
                return redirect('training:exercise-create')

            # Test cases: function-mode JSON array or stdin/stdout pairs
            try:
                test_cases = _json.loads(request.POST.get('test_cases', '[]'))
                if not isinstance(test_cases, list) or not test_cases:
                    raise ValueError('test_cases 必须是非空 JSON 数组')
            except (ValueError, _json.JSONDecodeError) as e:
                messages.error(request, f'测试用例格式错误: {e}')
                return redirect('training:exercise-create')

            course = Course.objects.filter(pk=course_id).first() if course_id else None

            exercise = Exercise.objects.create(
                title=title, description=description, difficulty=difficulty,
                points=points, starter_code=starter_code,
                solution_code=solution_code, test_cases=test_cases,
                course=course, created_by=request.user,
            )
            exercise.knowledge_points.set(
                _allowed_kps(request.user).filter(
                    pk__in=request.POST.getlist('knowledge_points')))

            # Hints (up to 3, in order)
            for i in range(1, 4):
                hint_text = (request.POST.get(f'hint_{i}') or '').strip()
                penalty = int(request.POST.get(f'hint_penalty_{i}', 2))
                if hint_text:
                    Hint.objects.create(
                        exercise=exercise, content=hint_text, order=i,
                        points_penalty=penalty)

            messages.success(request, f'练习《{exercise.title}》已创建（立即对学生可见）')
            return redirect('training:exercise-detail', slug=exercise.slug)
        except Exception as e:
            messages.error(request, f'创建失败: {e}')
            return redirect('training:exercise-create')

    context = {
        'courses': Course.objects.filter(is_published=True),
        'knowledge_points': _allowed_kps(request.user),
        # ?kp=<id> preselect (knowledge-point coverage matrix link)
        'selected_kp_ids': [int(request.GET['kp'])]
        if request.GET.get('kp', '').isdigit() else [],
    }
    return render(request, 'training/exercise_form.html', context)


@login_required
@require_http_methods(["POST"])
@rate_limit('exercise_ai_modify', limit=20, window_seconds=3600)
def exercise_ai_modify(request, pk):
    """AI-assisted exercise modification (skill mode).

    Body: {instruction, apply}. Default: preview only; apply=True validates
    the updated solution against its test cases in the sandbox before saving.
    """
    exercise = get_object_or_404(Exercise, pk=pk)
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body)
        instruction = (data.get('instruction') or '').strip()
        apply_changes = bool(data.get('apply'))

        if not instruction:
            return JsonResponse({'error': '修改指令不能为空'}, status=400)

        from apps.ai_agents.ai_config import is_configured
        if not is_configured():
            return JsonResponse({'error': 'AI 服务未配置（缺少 API 密钥）'}, status=400)

        from apps.ai_agents.training_agent import TrainingAgent, validate_exercise
        agent = TrainingAgent()
        current = {
            'title': exercise.title,
            'description': exercise.description,
            'starter_code': exercise.starter_code,
            'solution_code': exercise.solution_code,
            'test_cases': exercise.test_cases,
            'hints': [
                {'order': h.order, 'content': h.content, 'points_penalty': h.points_penalty}
                for h in exercise.hints.all().order_by('order')
            ],
        }
        updated = agent.modify_exercise(current, instruction)
        if not isinstance(updated, dict) or not updated.get('title'):
            return JsonResponse({'error': 'AI 返回的修改结果无效，请重试'}, status=400)

        preview = {
            'title': updated.get('title'),
            'description': (updated.get('description') or '')[:300],
            'test_cases': updated.get('test_cases') or [],
            'hints_count': len(updated.get('hints') or []),
        }

        if not apply_changes:
            return JsonResponse({'success': True, 'applied': False, 'preview': preview})

        # Sandbox validation BEFORE saving (skill-mode hard rule)
        ok, message, _detail = validate_exercise(
            updated.get('solution_code', ''),
            updated.get('test_cases', []))
        if not ok:
            return JsonResponse({
                'success': False,
                'error': f'修改后参考答案未通过测试用例（{message}）——未保存，请调整指令重试'
            }, status=400)

        exercise.title = updated.get('title', exercise.title)
        exercise.description = updated.get('description', exercise.description)
        exercise.starter_code = updated.get('starter_code', exercise.starter_code)
        exercise.solution_code = updated.get('solution_code', exercise.solution_code)
        exercise.test_cases = updated.get('test_cases', exercise.test_cases)
        exercise.save()
        exercise.hints.all().delete()
        for hint in updated.get('hints', []):
            Hint.objects.create(
                exercise=exercise, content=hint.get('content', ''),
                order=hint.get('order', 0),
                points_penalty=hint.get('points_penalty', 2))

        return JsonResponse({
            'success': True, 'applied': True,
            'message': f'已保存修改（测试用例验证：{message}）',
            'redirect_url': reverse('training:exercise-detail', args=[exercise.slug]),
        })

    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.exception('exercise_ai_modify failed')
        from django.conf import settings
        if getattr(settings, 'DEBUG', False):
            return JsonResponse({'error': str(e)}, status=500)
        return JsonResponse({'error': '修改失败，请重试'}, status=500)


@login_required
def submission_history(request, slug):
    """View all submissions for an exercise"""
    exercise = get_object_or_404(Exercise, slug=slug)

    submissions = Submission.objects.filter(
        exercise=exercise,
        student=request.user
    ).select_related('exercise').order_by('-submitted_at')

    context = {
        'exercise': exercise,
        'submissions': submissions
    }

    return render(request, 'training/submission_history.html', context)


@login_required
def submission_detail(request, pk):
    """View details of a specific submission.

    Students may only open their own submissions; instructors/staff may open
    any (they also see a plagiarism hint: max code similarity of this
    submission vs other students' submissions of the same exercise).
    """
    if request.user.is_staff or request.user.user_type == 'instructor':
        submission = get_object_or_404(Submission, pk=pk)
    else:
        submission = get_object_or_404(Submission, pk=pk, student=request.user)

    context = {
        'submission': submission,
        'similarity': None,
    }
    if request.user.is_staff or request.user.user_type == 'instructor':
        from difflib import SequenceMatcher
        others = Submission.objects.filter(
            exercise=submission.exercise
        ).exclude(pk=submission.pk).values_list('code', flat=True)
        best = 0.0
        for other_code in others:
            ratio = SequenceMatcher(None, submission.code, other_code).ratio()
            best = max(best, ratio)
        if best >= 0.7 and others:
            context['similarity'] = round(best * 100)

    return render(request, 'training/submission_detail.html', context)


@login_required
def my_progress(request):
    """Student progress dashboard for exercises + knowledge-point mastery."""
    # Get all submissions
    submissions = Submission.objects.filter(student=request.user)

    # Statistics
    total_submissions = submissions.count()
    passed_submissions = submissions.filter(status='passed').count()
    total_points = request.user.student_profile.total_points if hasattr(request.user, 'student_profile') else 0

    # Get unique exercises attempted
    exercises_attempted = submissions.values('exercise').distinct().count()

    # Get recent submissions
    recent_submissions = submissions.select_related('exercise').order_by('-submitted_at')[:10]

    # Knowledge-point mastery per enrolled course (plan v3 2.1)
    from .mastery import kp_mastery
    from apps.learning.models import Course
    enrolled_course_ids = Enrollment.objects.filter(
        student=request.user, is_active=True
    ).values_list('course_id', flat=True)
    mastery_courses = [
        {'course': course, 'rows': kp_mastery(request.user, course)}
        for course in Course.objects.filter(
            id__in=enrolled_course_ids,
            knowledge_points__isnull=False,
        ).distinct().order_by('title')
    ]

    context = {
        'total_submissions': total_submissions,
        'passed_submissions': passed_submissions,
        'total_points': total_points,
        'exercises_attempted': exercises_attempted,
        'recent_submissions': recent_submissions,
        'mastery_courses': mastery_courses,
    }

    return render(request, 'training/progress.html', context)


@login_required
def wrong_book_view(request):
    """Student wrong-question book (plan v3 2.3): failed exercise
    submissions + wrong exam answers, grouped by course → knowledge point,
    with archive (标记已掌握) and redo/review links."""
    from .wrong_book import wrong_book

    return render(request, 'training/wrong_book.html', wrong_book(request.user))


@login_required
@require_http_methods(["POST"])
def wrong_book_toggle(request):
    """Archive / restore one wrong-book item ('ex:<id>' / 'ans:<id>').

    Ownership is verified: the item must belong to the requesting student,
    otherwise 404 (never reveal whether the key exists for someone else).
    """
    from .wrong_book import archived_keys, own_item_key, set_archived

    key = (request.POST.get('key') or '').strip()
    if not (key.startswith('ex:') or key.startswith('ans:')):
        return JsonResponse({'error': '参数错误'}, status=400)
    if not own_item_key(request.user, key):
        return JsonResponse({'error': '条目不存在'}, status=404)

    now_archived = key not in archived_keys(request.user)
    set_archived(request.user, key, archived=now_archived)
    return JsonResponse({'success': True, 'archived': now_archived})
