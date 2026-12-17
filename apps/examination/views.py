from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse
from django.views.generic import ListView, DetailView, TemplateView
from django.http import HttpResponse, JsonResponse, Http404, FileResponse
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from django.db import transaction
from django.db.models import Avg, Count, F, Prefetch, Q
from django.conf import settings
from django.core.files.base import ContentFile
import json
import logging
import random

logger = logging.getLogger(__name__)

from .models import (
    Exam, Question, StudentExam, ExamAnswer, Certificate,
    MultipleChoiceQuestion, CodeQuestion, EssayQuestion, TrueFalseQuestion
)
from apps.code_runner.executor import CodeExecutor
from apps.core.rate_limit import rate_limit
from apps.core.ai_errors import ai_unconfigured_error
from apps.learning.models import Course


class ExamListView(LoginRequiredMixin, ListView):
    """Display list of available exams"""
    model = Exam
    template_name = 'examination/exam_list.html'
    context_object_name = 'exams'
    paginate_by = 10

    def get_queryset(self):
        """Only show published exams"""
        return Exam.objects.filter(is_published=True).annotate(
            question_count=Count('questions')
        ).order_by('-created_at')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # One grouped query for attempt counts instead of one per exam
        if self.request.user.is_authenticated:
            exams = context['exams']
            attempt_counts = {
                row['exam_id']: row['total']
                for row in StudentExam.objects.filter(
                    exam__in=exams, student=self.request.user
                ).values('exam_id').annotate(total=Count('id'))
            }
            for exam in exams:
                exam.user_attempts = attempt_counts.get(exam.id, 0)
                exam.can_attempt = exam.user_attempts < exam.max_attempts
        return context


class ExamDetailView(LoginRequiredMixin, DetailView):
    """Display exam details before starting"""
    model = Exam
    template_name = 'examination/exam_detail.html'
    context_object_name = 'exam'

    def get_queryset(self):
        """Draft exams are only visible to their creator and staff."""
        qs = Exam.objects.all()
        user = self.request.user
        if not user.is_staff:
            qs = qs.filter(Q(is_published=True) | Q(created_by=user))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        exam = self.object

        # Get user's previous attempts
        attempts = StudentExam.objects.filter(
            exam=exam,
            student=self.request.user,
            is_submitted=True
        ).order_by('-attempt_number')

        context['attempts'] = attempts
        context['attempt_count'] = attempts.count()
        context['can_attempt'] = context['attempt_count'] < exam.max_attempts
        context['total_points'] = exam.get_total_points()
        context['question_count'] = exam.questions.count()

        # Check if there's an ongoing attempt
        ongoing = StudentExam.objects.filter(
            exam=exam,
            student=self.request.user,
            is_submitted=False
        ).first()
        context['ongoing_attempt'] = ongoing

        return context


@login_required
def start_exam(request, pk):
    """Start a new exam attempt"""
    # Lock the exam row so concurrent clicks can't create duplicate
    # attempt_numbers (unique_together would otherwise raise IntegrityError).
    with transaction.atomic():
        exam = get_object_or_404(
            Exam.objects.select_for_update(), pk=pk, is_published=True)

        # Check if user has attempts remaining
        attempt_count = StudentExam.objects.filter(
            exam=exam,
            student=request.user
        ).count()

        if attempt_count >= exam.max_attempts:
            return JsonResponse({
                'success': False,
                'error': f'您已达到最大尝试次数 ({exam.max_attempts})'
            }, status=400)

        # Check if there's an ongoing attempt
        ongoing = StudentExam.objects.filter(
            exam=exam,
            student=request.user,
            is_submitted=False
        ).first()

        if ongoing:
            # Continue existing attempt
            return redirect('examination:exam-take', exam_id=exam.id, attempt_id=ongoing.id)

        # Create new attempt
        student_exam = StudentExam.objects.create(
            student=request.user,
            exam=exam,
            attempt_number=attempt_count + 1,
            time_remaining_seconds=exam.duration_minutes * 60
        )

    return redirect('examination:exam-take', exam_id=exam.id, attempt_id=student_exam.id)


class TakeExamView(LoginRequiredMixin, TemplateView):
    """Display exam interface with timer"""
    template_name = 'examination/exam_interface.html'

    def get(self, request, exam_id, attempt_id):
        # Staff may open any attempt (e.g. preview a draft exam); students
        # only their own.
        if request.user.is_staff:
            student_exam = get_object_or_404(
                StudentExam, id=attempt_id, exam_id=exam_id)
        else:
            student_exam = get_object_or_404(
                StudentExam,
                id=attempt_id,
                student=request.user,
                exam_id=exam_id
            )

        # Draft exams cannot be taken (unless staff)
        if not (student_exam.exam.is_published or request.user.is_staff):
            raise Http404

        # Check if already submitted
        if student_exam.is_submitted:
            return redirect('examination:exam-results', attempt_id=student_exam.id)

        # Get questions (randomized if needed). Prefetch the four specific
        # OneToOne question types so get_specific_question() is free.
        questions = list(
            student_exam.exam.questions.all().prefetch_related(
                'multiplechoicequestion', 'codequestion',
                'essayquestion', 'truefalsequestion'
            )
        )

        if student_exam.exam.randomize_questions:
            # Use a per-attempt RNG instance — never seed the process-global
            # random module (that would perturb concurrent requests).
            rng = random.Random(student_exam.randomization_seed)
            rng.shuffle(questions)

        # Get existing answers
        existing_answers = {
            answer.question_id: answer
            for answer in ExamAnswer.objects.filter(student_exam=student_exam)
        }

        # Prepare questions with their specific details
        questions_data = []
        for question in questions:
            q_data = {
                'question': question,
                'existing_answer': existing_answers.get(question.id),
            }

            # Get specific question details
            specific = question.get_specific_question()
            if isinstance(specific, MultipleChoiceQuestion):
                q_data['mc_question'] = specific
            elif isinstance(specific, CodeQuestion):
                q_data['code_question'] = specific
            elif isinstance(specific, EssayQuestion):
                q_data['essay_question'] = specific
            elif isinstance(specific, TrueFalseQuestion):
                q_data['tf_question'] = specific

            questions_data.append(q_data)

        context = {
            'student_exam': student_exam,
            'exam': student_exam.exam,
            'questions': questions_data,
            'time_remaining': student_exam.remaining_seconds(),
            'total_points': student_exam.exam.get_total_points(),
        }

        return render(request, self.template_name, context)


@login_required
@require_http_methods(["POST"])
def save_answer(request):
    """AJAX endpoint for auto-saving answers"""
    try:
        data = json.loads(request.body)
        student_exam_id = data.get('student_exam_id')
        question_id = data.get('question_id')
        answer_data = data.get('answer_data')

        student_exam = get_object_or_404(
            StudentExam,
            id=student_exam_id,
            student=request.user,
            is_submitted=False
        )

        # Server-side time limit: no saving answers after time is up
        if student_exam.is_timed_out():
            return JsonResponse({
                'success': False,
                'error': '考试时间已结束，无法继续保存答案，请提交试卷'
            }, status=400)

        question = get_object_or_404(Question, id=question_id, exam=student_exam.exam)

        # Validate the answer payload's shape and size before storing
        if not isinstance(answer_data, dict):
            return JsonResponse({
                'success': False,
                'error': '答案格式无效'
            }, status=400)
        if len(json.dumps(answer_data, ensure_ascii=False)) > 100_000:
            return JsonResponse({
                'success': False,
                'error': '答案内容过长'
            }, status=400)

        # Create or update answer
        answer, created = ExamAnswer.objects.update_or_create(
            student_exam=student_exam,
            question=question,
            defaults={'answer_data': answer_data}
        )

        return JsonResponse({
            'success': True,
            'message': '答案已保存'
        })

    except Http404:
        # 404s must stay 404s (wrong attempt/question) — not degraded to 400
        raise
    except Exception as e:
        return JsonResponse({
            'success': False,
            'error': str(e)
        }, status=400)


@login_required
@require_http_methods(["POST"])
def submit_exam(request):
    """Finalize exam and calculate score.

    The whole flow runs inside a transaction with a row lock: concurrent
    double-clicks can't double-grade, and a grading crash rolls the
    'submitted' flag back so the student is never locked out.
    """
    try:
        data = json.loads(request.body)
        student_exam_id = data.get('student_exam_id')

        with transaction.atomic():
            student_exam = StudentExam.objects.select_for_update().get(
                id=student_exam_id,
                student=request.user
            )

            if student_exam.is_submitted:
                return JsonResponse({
                    'success': False,
                    'error': '该试卷已提交'
                }, status=400)

            # Mark as submitted
            student_exam.is_submitted = True
            student_exam.end_time = timezone.now()
            student_exam.save()

            # Auto-grade all answers
            answers = ExamAnswer.objects.filter(
                student_exam=student_exam
            ).select_related('question')
            for answer in answers:
                if answer.question.question_type in ['multiple_choice', 'true_false']:
                    answer.auto_grade()

                # Grade code questions
                elif answer.question.question_type == 'code':
                    code_question = answer.question.get_specific_question()
                    if code_question:
                        executor = CodeExecutor()
                        code = answer.answer_data.get('code', '')

                        try:
                            result = executor.execute_with_tests(
                                code,
                                code_question.test_cases
                            )

                            # Calculate points based on passed tests
                            total_tests = len(code_question.test_cases)
                            passed_tests = result.get('passed_tests', 0)

                            if total_tests > 0:
                                answer.points_awarded = int(
                                    (passed_tests / total_tests) * answer.question.points
                                )
                                answer.is_correct = (passed_tests == total_tests)
                            else:
                                answer.points_awarded = 0
                                answer.is_correct = False

                            answer.feedback = result.get('message', '')
                            answer.status = 'graded'
                            answer.save()

                        except TimeoutError:
                            answer.points_awarded = 0
                            answer.is_correct = False
                            answer.feedback = '代码执行超时'
                            answer.status = 'graded'
                            answer.save()
                        except Exception as e:
                            answer.points_awarded = 0
                            answer.is_correct = False
                            answer.feedback = f'代码执行错误: {str(e)}'
                            answer.status = 'graded'
                            answer.save()

                # Grade essay questions with the AI (falls back to manual
                # review 'needs_review' when no AI key is configured)
                elif answer.question.question_type == 'essay':
                    from apps.ai_agents.ai_config import is_configured
                    essay_question = answer.question.get_specific_question()
                    graded_by_ai = False
                    if essay_question and is_configured():
                        try:
                            from apps.ai_agents.examination_agent import ExaminationAgent
                            evaluation = ExaminationAgent().evaluate_essay_answer(
                                answer.question.question_text,
                                answer.answer_data.get('text', ''),
                                essay_question.rubric,
                                essay_question.sample_answer,
                            )
                            score_pct = evaluation.get('score_percentage', 0)
                            answer.points_awarded = int(
                                (score_pct / 100) * answer.question.points
                            )
                            answer.is_correct = score_pct >= 60
                            answer.feedback = evaluation.get('feedback', '')
                            answer.status = 'graded'
                            answer.save()
                            graded_by_ai = True
                        except Exception as e:
                            logger.warning('AI essay grading failed, keeping needs_review: %s', e)
                    if not graded_by_ai:
                        answer.status = 'needs_review'
                        answer.save()

            # Calculate total score
            student_exam.score = student_exam.calculate_score()
            student_exam.save()

            # Update student profile (guarded: instructors lack a student profile)
            if student_exam.is_passing():
                profile = getattr(request.user, 'student_profile', None)
                if profile is not None:
                    profile.total_exams_passed += 1
                    profile.save()

        return JsonResponse({
            'success': True,
            'score': student_exam.score,
            'is_passing': student_exam.is_passing(),
            'redirect_url': f'/examination/results/{student_exam.id}/'
        })

    except StudentExam.DoesNotExist:
        return JsonResponse({
            'success': False,
            'error': '未找到可提交的考试记录'
        }, status=400)
    except Exception as e:
        logger.exception('submit_exam failed')
        if getattr(settings, 'DEBUG', False):
            return JsonResponse({
                'success': False,
                'error': str(e)
            }, status=400)
        return JsonResponse({
            'success': False,
            'error': '交卷失败，请重试'
        }, status=400)


class InstructorExamListView(LoginRequiredMixin, TemplateView):
    """Instructor console: own exams (incl. drafts) with publish controls."""

    template_name = 'examination/instructor_exams.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        if not (user.is_staff or user.user_type == 'instructor'):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied

        # T48: filter / sort / group controls (?course= &status= &sort= &group=)
        params = self.request.GET
        filter_course = (params.get('course') or '').strip()
        filter_status = (params.get('status') or '').strip()
        filter_sort = (params.get('sort') or '').strip()
        group_by_course = params.get('group') == '1'

        exams = Exam.objects.filter(created_by=user).annotate(
            question_count=Count('questions'),
            attempt_count=Count('student_attempts'),
        ).select_related('course').prefetch_related(
            Prefetch('questions', queryset=Question.objects.order_by('order').prefetch_related(
                'multiplechoicequestion', 'codequestion',
                'essayquestion', 'truefalsequestion', 'knowledge_points')),
            'chapters',
        )

        if filter_course:
            exams = exams.filter(course_id=filter_course)
        if filter_status in ('draft', 'published'):
            exams = exams.filter(is_published=(filter_status == 'published'))

        sort_map = {
            'newest': '-created_at',
            'oldest': 'created_at',
            'questions': '-question_count',
            'attempts': '-attempt_count',
        }
        order = sort_map.get(filter_sort, '-created_at')
        if group_by_course:
            # stable grouping: courses first (unlinked last), newest inside
            exams = exams.order_by(F('course_id').asc(nulls_last=True), order)
        else:
            exams = exams.order_by(order)

        context['exams'] = exams
        context['exam_specs'] = {
            exam.id: json.dumps(list(exam.question_specs or []))
            for exam in exams
        }
        context['filter_course'] = filter_course
        context['filter_status'] = filter_status
        context['filter_sort'] = filter_sort
        context['group_by_course'] = group_by_course
        context['filter_courses'] = (
            Course.objects.filter(instructor=user, exams__created_by=user)
            .distinct().order_by('title'))

        # T37: per-question answer statistics for difficulty calibration
        # (sample ≥ 20 → too-easy/too-hard hint + one-click adopt)
        from .models import ExamAnswer
        answer_rows = (ExamAnswer.objects
                       .filter(question__exam__created_by=user,
                               is_correct__isnull=False)
                       .values('question_id')
                       .annotate(total=Count('id'),
                                 correct=Count('id', filter=Q(is_correct=True))))
        stats_map = {
            row['question_id']: {
                'total': row['total'],
                'correct': row['correct'],
                'rate': round(row['correct'] * 100 / row['total']),
            }
            for row in answer_rows
        }
        context['question_stats'] = stats_map
        calibration_map = {}
        for exam in exams:
            for question in exam.questions.all():
                cal = _calibration(stats_map.get(question.id, {}),
                                   question.difficulty)
                if cal['suggestion']:
                    calibration_map[question.id] = cal
        context['question_calibration'] = calibration_map
        # Instructor personal preference for the AI-generate modal default
        prefs = user.preferences or {}
        try:
            context['default_question_count'] = max(
                1, min(int(prefs.get('default_exam_question_count', 10)), 30))
        except (TypeError, ValueError):
            context['default_question_count'] = 10
        return context


@login_required
def _parse_exam_chapters(request, course) -> list:
    """Validate posted chapter ids against the exam's course — server-side,
    never trusts the form. Chapters require a course (posted ids for a
    cleared/missing course are dropped)."""
    chapter_ids = []
    for raw in request.POST.getlist('chapters'):
        try:
            chapter_ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not chapter_ids or course is None:
        return []
    return list(course.chapters.filter(id__in=chapter_ids))


_SPEC_TYPE_NAMES = {
    'multiple_choice': '选择题',
    'true_false': '判断题',
    'code': '编程题',
    'essay': '简答题',
}


def _parse_exam_specs(request) -> list:
    """Parse the 题型/数量/分值 rows posted by the form into question_specs.

    Form field names: spec_count_<type> / spec_points_<type>. Rows with
    count 0 are dropped (题型不生成); invalid values are skipped — the
    server never stores a broken plan (empty result = auto distribution)."""
    specs = []
    for q_type, label in _SPEC_TYPE_NAMES.items():
        try:
            spec_count = int(request.POST.get(f'spec_count_{q_type}') or 0)
            spec_points = int(request.POST.get(f'spec_points_{q_type}') or 0)
        except (TypeError, ValueError):
            continue
        if spec_count >= 1 and 1 <= spec_points <= 100:
            specs.append({'type': q_type, 'count': spec_count,
                          'points': spec_points})
    return specs


@login_required
@require_http_methods(["POST"])
@rate_limit('exam_describe')
def exam_describe(request):
    """AI description autofill for the create form (plan v3 3.4): title in,
    1-2 sentence description out. Manual fallback when the model fails."""
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'success': False, 'error': 'Permission denied'},
                            status=403)

    try:
        title = ((json.loads(request.body or '{}').get('title')) or '').strip()[:100]
    except ValueError:
        title = ''
    if not title:
        return JsonResponse({'success': False, 'error': '标题不能为空'},
                            status=400)

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return JsonResponse({'success': False, 'error': 'AI 服务未配置（缺少 API 密钥）'},
                            status=400)

    from .exam_describe import generate_exam_description
    description = generate_exam_description(title)
    if not description:
        return JsonResponse({'success': False,
                             'error': 'AI 未返回有效描述，请手动填写'}, status=400)
    return JsonResponse({'success': True, 'description': description})


@login_required
def exam_course_chapters(request):
    """Chapter list for the exam form (user request 2026-12-02): chapters
    of the selected course with their knowledge-point counts — the exam
    declares its covered chapters, scoping AI generation."""
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'success': False, 'error': 'Permission denied'},
                            status=403)

    try:
        course_id = int(request.GET.get('course_id') or 0)
    except (TypeError, ValueError):
        course_id = 0
    if not course_id:
        return JsonResponse({'success': True, 'chapters': []})

    qs = Course.objects.all() if request.user.is_staff else \
        Course.objects.filter(instructor=request.user)
    course = qs.filter(pk=course_id).first()
    if course is None:
        return JsonResponse({'success': False, 'error': '课程不存在或不属于你'},
                            status=404)

    chapters = []
    for chapter in course.chapters.order_by('order', 'id'):
        chapters.append({
            'id': chapter.id,
            'title': chapter.title,
            'kp_count': chapter.knowledge_points.count(),
        })
    return JsonResponse({'success': True, 'chapters': chapters})


@login_required
def exam_course_kp_info(request):
    """Course-link live hint for the create form (plan v3 3.4): the selected
    course's knowledge-point count + preview link (own courses only)."""
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'success': False, 'error': 'Permission denied'},
                            status=403)

    try:
        course_id = int(request.GET.get('course_id') or 0)
    except (TypeError, ValueError):
        course_id = 0
    if not course_id:
        return JsonResponse({'success': True, 'count': 0, 'titles': []})

    qs = Course.objects.all() if request.user.is_staff else \
        Course.objects.filter(instructor=request.user)
    course = qs.filter(pk=course_id).first()
    if course is None:
        return JsonResponse({'success': False, 'error': '课程不存在或不属于你'},
                            status=404)

    kps = course.knowledge_points.order_by('order', 'id')
    return JsonResponse({
        'success': True,
        'count': kps.count(),
        'titles': list(kps.values_list('title', flat=True)[:8]),
        'preview_url': reverse('learning:instructor-course-manage',
                               args=[course.slug]),
    })


@login_required
def exam_create(request):
    """Manual exam creation form (instructor/staff) — the missing web entry
    point for building exams without the CLI."""
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied

    if request.method == 'POST':
        title = (request.POST.get('title') or '').strip()
        description = (request.POST.get('description') or '').strip()
        try:
            duration = int(request.POST.get('duration_minutes', 60))
            passing = int(request.POST.get('passing_score', 60))
            attempts = int(request.POST.get('max_attempts', 3))
        except (TypeError, ValueError):
            duration = passing = attempts = 0

        # Optional course link: enables knowledge-point-driven generation.
        # Only the instructor's own courses (or any course for staff).
        course = None
        try:
            course_id = int(request.POST.get('course_id') or 0)
        except (TypeError, ValueError):
            course_id = 0
        if course_id:
            qs = Course.objects.all() if request.user.is_staff else \
                Course.objects.filter(instructor=request.user)
            course = qs.filter(pk=course_id).first()

        errors = []
        if not title:
            errors.append('标题不能为空')
        if not (1 <= duration <= 600):
            errors.append('时长需在 1-600 分钟之间')
        if not (0 <= passing <= 100):
            errors.append('通过线需在 0-100 之间')
        if not (1 <= attempts <= 20):
            errors.append('最大尝试次数需在 1-20 之间')

        if errors:
            for error in errors:
                messages.error(request, error)
            return redirect('examination:exam-create')

        exam = Exam.objects.create(
            title=title,
            description=description,
            duration_minutes=duration,
            passing_score=passing,
            max_attempts=attempts,
            is_published=False,  # new exams start as drafts
            show_results_immediately=request.POST.get('show_results_immediately') == 'on',
            randomize_questions=request.POST.get('randomize_questions') == 'on',
            course=course,
            created_by=request.user,
        )
        exam.chapters.set(_parse_exam_chapters(request, course))
        exam.question_specs = _parse_exam_specs(request)
        exam.save()
        messages.success(
            request, f'考试《{exam.title}》已创建（草稿）——添加题目并审核后发布')
        return redirect('examination:exam-manage')

    courses = Course.objects.all() if request.user.is_staff else \
        Course.objects.filter(instructor=request.user)
    return render(request, 'examination/exam_form.html',
                  {'courses': courses,
                   'spec_types': list(_SPEC_TYPE_NAMES.items()),
                   'spec_map': {}})


@login_required
def exam_edit(request, pk):
    """Edit exam metadata (title/description/duration/passing/attempts/
    toggles/course) — drafts only. A published exam must be taken offline
    first: editing a live exam would invalidate in-progress attempts.

    User-reported: 生成后的草稿没有修改入口——题目可改但考试本身不可改。
    """
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied

    if exam.is_published:
        messages.error(request, '已发布的考试不能直接编辑——请先「下线」为草稿再修改。')
        return redirect('examination:exam-manage')

    if request.method == 'POST':
        title = (request.POST.get('title') or '').strip()
        description = (request.POST.get('description') or '').strip()
        try:
            duration = int(request.POST.get('duration_minutes', exam.duration_minutes))
            passing = int(request.POST.get('passing_score', exam.passing_score))
            attempts = int(request.POST.get('max_attempts', exam.max_attempts))
        except (TypeError, ValueError):
            duration = passing = attempts = 0

        course = None
        try:
            course_id = int(request.POST.get('course_id') or 0)
        except (TypeError, ValueError):
            course_id = 0
        if course_id:
            qs = Course.objects.all() if request.user.is_staff else \
                Course.objects.filter(instructor=request.user)
            course = qs.filter(pk=course_id).first()

        errors = []
        if not title:
            errors.append('标题不能为空')
        if not (1 <= duration <= 600):
            errors.append('时长需在 1-600 分钟之间')
        if not (0 <= passing <= 100):
            errors.append('通过线需在 0-100 之间')
        if not (1 <= attempts <= 20):
            errors.append('最大尝试次数需在 1-20 之间')
        if errors:
            for error in errors:
                messages.error(request, error)
            return redirect('examination:exam-edit', pk=exam.pk)

        exam.title = title
        exam.description = description
        exam.duration_minutes = duration
        exam.passing_score = passing
        exam.max_attempts = attempts
        exam.show_results_immediately = (
            request.POST.get('show_results_immediately') == 'on')
        exam.randomize_questions = (
            request.POST.get('randomize_questions') == 'on')
        if course is not None or not course_id:
            exam.course = course
        exam.question_specs = _parse_exam_specs(request)
        exam.save()
        exam.chapters.set(_parse_exam_chapters(request, exam.course))
        messages.success(request, f'考试《{exam.title}》已保存修改')
        return redirect('examination:exam-manage')

    courses = Course.objects.all() if request.user.is_staff else \
        Course.objects.filter(instructor=request.user)
    return render(request, 'examination/exam_form.html',
                  {'courses': courses, 'exam': exam,
                   'spec_types': list(_SPEC_TYPE_NAMES.items()),
                   'spec_map': {s.get('type'): s
                                for s in (exam.question_specs or [])}})


@login_required
@require_http_methods(["POST"])
@rate_limit('exam_ai_generate')
def exam_ai_generate(request, pk):
    """Kick off AI generation of a full exam's questions (ExamSkill,
    two-phase). The exam row must exist and be empty; generation runs via
    Celery (inline in dev eager mode) with frontend polling."""
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body or '{}')
        count = int(data.get('count', 10))
        difficulty = data.get('difficulty', 'intermediate')
        topic = (data.get('topic') or '').strip()
        kp_ids = data.get('knowledge_point_ids')
        raw_specs = data.get('question_specs')
        replace = bool(data.get('replace'))
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': '参数无效'}, status=400)

    if exam.questions.exists():
        # 重新生成（用户要求：生成后可用 AI 重来，而非一次性）——需显式
        # replace 标记；已发布考试必须先下线（防止进行中的尝试失效）。
        if not replace:
            return JsonResponse({
                'success': False,
                'error': '该考试已有题目。请新建一个空考试，或勾选「重新生成」（会清空现有题目）'
            }, status=400)
        if exam.is_published:
            return JsonResponse({
                'success': False,
                'error': '已发布的考试不能重新生成——请先「下线」再操作'
            }, status=400)
        exam.questions.all().delete()  # 级联删除题型行

    from apps.ai_agents.skill_config import skill_params
    count = max(1, min(count, skill_params('exam_generation')['max_questions']))
    if difficulty not in ('beginner', 'intermediate', 'advanced'):
        difficulty = 'intermediate'

    # Question type/points plan (user request 2026-12-02): the dialog posts
    # [{'type','count','points'}]; normalize server-side (invalid rows
    # dropped, empty = auto distribution).
    question_specs = []
    if isinstance(raw_specs, list):
        for spec in raw_specs:
            if not isinstance(spec, dict):
                continue
            q_type = spec.get('type')
            if q_type not in dict(Question.QUESTION_TYPES):
                continue
            try:
                spec_count = int(spec.get('count', 0))
                spec_points = int(spec.get('points', 0))
            except (TypeError, ValueError):
                continue
            if 1 <= spec_count and 1 <= spec_points <= 100:
                question_specs.append({'type': q_type, 'count': spec_count,
                                       'points': spec_points})

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)

    # Knowledge-point-driven generation: when the exam is linked to a course
    # with knowledge points, every question targets one KP (distinct-first —
    # no duplicate questions by construction); otherwise autonomous topic
    # generation (user feedback 2026-09-17: ClassLib/课程素材接地与自主发挥并重).
    # Plan v3 1.2: the instructor may scope generation to a subset of KPs.
    # An EMPTY selection means "no scoping" (the dialog hides the KP list on
    # load failure) — never treat it as an invalid selection (user-reported:
    # generation was hard-blocked with 400 after the KP list failed to load).
    if not isinstance(kp_ids, list):
        kp_ids = None
    if kp_ids == []:
        kp_ids = None
    knowledge_points = None
    if exam.course_id:
        course_kps = exam.course.knowledge_points.all()
        if kp_ids:
            course_kps = course_kps.filter(pk__in=kp_ids)
        knowledge_points = [
            {'id': kp.id, 'title': kp.title, 'description': kp.description}
            for kp in course_kps
        ]
        if kp_ids and not knowledge_points:
            return JsonResponse({
                'success': False,
                'error': '所选知识点均不存在或不属于关联课程'
            }, status=400)

    from celery import current_app
    from .tasks import generate_exam_questions_task

    generate_exam_questions_task.delay(
        exam.id, count=count, difficulty=difficulty, topic=topic,
        knowledge_points=knowledge_points, question_specs=question_specs)
    if current_app.conf.task_always_eager:
        from .tasks import exam_gen_status
        status = exam_gen_status(exam.id)
        return JsonResponse({
            'success': True, 'queued': False,
            'status': status,
            'message': '已生成' if status.get('status') == 'done' else '生成失败，请重试',
        })
    return JsonResponse({
        'success': True, 'queued': True,
        'message': '生成任务已提交，前端将轮询进度',
    })


@login_required
@require_http_methods(["GET"])
def exam_ai_knowledge_points(request, pk):
    """Knowledge points available for KP-scoped generation (plan v3 1.2).

    Chapter-aware (T59): when the exam declares covered chapters, only the
    knowledge points of those chapters are offered in the dialog — the
    dialog matches the actual generation scope."""
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)
    kps = []
    if exam.course_id:
        course_kps = exam.course.knowledge_points.all()
        if exam.chapters.exists():
            course_kps = course_kps.filter(chapter__in=exam.chapters.all())
        kps = [
            {'id': kp.id, 'title': kp.title,
             'description': kp.description}
            for kp in course_kps
        ]
    return JsonResponse({'success': True, 'knowledge_points': kps})


@login_required
@require_http_methods(["GET"])
def exam_ai_status(request, pk):
    """Poll AI exam-generation progress (async mode)."""
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)
    from .tasks import exam_gen_status
    status = exam_gen_status(exam.id)
    if status.get('status') == 'done':
        status['question_count'] = exam.questions.count()
    return JsonResponse({'success': True, 'status': status})


@login_required
@require_http_methods(["POST"])
def exam_publish(request, pk):
    """Publish/unpublish an exam (creator or staff)."""
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)
    # fetch 发送 JSON body → request.POST 为空；统一解析（同 learning 侧
    # 课程/单元发布按钮的修复：request.POST 读取在 JSON 请求下静默失效）
    action = (request.POST.get('action') or '').strip()
    if not action and request.content_type == 'application/json':
        try:
            action = (json.loads(request.body or '{}').get('action') or '')
        except ValueError:
            action = ''
    action = action or 'publish'
    exam.is_published = (action == 'publish')
    exam.save()
    return JsonResponse({
        'success': True,
        'is_published': exam.is_published,
        'message': '考试已发布' if exam.is_published else '考试已下线为草稿',
    })


@login_required
@require_http_methods(["POST"])
@rate_limit('question_ai_modify')
def question_ai_modify(request, pk):
    """AI-assisted exam question modification (skill mode).

    Body: {instruction, apply}. Preview by default; apply validates code
    questions (solution vs test cases in the sandbox) before saving.
    """
    question = get_object_or_404(Question, pk=pk)
    if not (request.user == question.exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    try:
        data = json.loads(request.body)
        instruction = (data.get('instruction') or '').strip()
        apply_changes = bool(data.get('apply'))

        if not instruction:
            return JsonResponse({'success': False, 'error': '修改指令不能为空'}, status=400)

        from apps.ai_agents.ai_config import is_configured
        if not is_configured():
            return ai_unconfigured_error(status=400)

        from apps.ai_agents.examination_agent import ExaminationAgent
        from apps.examination.question_ai import (
            apply_question, question_to_dict, validate_code_question)

        updated = ExaminationAgent().modify_question(
            question_to_dict(question), instruction)
        if not isinstance(updated, dict) or not updated.get('text'):
            return JsonResponse({'success': False, 'error': 'AI 返回的修改结果无效，请重试'}, status=400)

        preview = {
            'text': updated.get('text', '')[:300],
            'options': updated.get('options'),
            'correct_answer': updated.get('correct_answer'),
            'test_cases_count': len(updated.get('test_cases') or []),
        }

        if not apply_changes:
            return JsonResponse({'success': True, 'applied': False, 'preview': preview})

        ok, message = validate_code_question(updated)
        if not ok:
            return JsonResponse({
                'success': False,
                'error': f'修改后参考答案未通过测试用例（{message}）——未保存，请调整指令重试'
            }, status=400)

        points_changed = updated.get('points') is not None and \
            int(updated.get('points')) != question.points
        apply_question(question, updated)
        # Point changes affect already-submitted attempts — recompute them
        if points_changed:
            from apps.examination.question_ai import recompute_exam_scores
            recompute_exam_scores(question.exam)
        return JsonResponse({
            'success': True, 'applied': True,
            'message': f'已保存修改：题目 #{question.id}'
                        + ('（已重算相关成绩）' if points_changed else ''),
        })

    except Exception as e:
        logger.exception('question_ai_modify failed')
        if getattr(settings, 'DEBUG', False):
            return JsonResponse({'success': False, 'error': str(e)}, status=500)
        return JsonResponse({'success': False, 'error': '修改失败，请重试'}, status=500)


@login_required
@require_http_methods(["POST"])
@rate_limit('question_ai_grade')
def question_ai_grade(request, pk):
    """AI quality assessment for ONE question (grader role, plan v3 1.4).

    Synchronous — a single grader call is short; the result persists on the
    question (quality_score/verdict/feedback) and is returned as JSON.
    """
    question = get_object_or_404(Question, pk=pk)
    if not (request.user == question.exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)

    from apps.ai_agents.skills import QuestionGradeSkill
    from .question_ai import question_to_dict

    result = QuestionGradeSkill().run(question_to_dict(question))
    if result.get('score') is None and not result.get('verdict'):
        return JsonResponse({'success': False,
                             'error': 'AI 未返回有效评估结果，请重试'}, status=400)

    question.quality_score = result.get('score')
    question.quality_verdict = result.get('verdict', '')
    question.quality_feedback = {
        'issues': result.get('issues', []),
        'suggestions': result.get('suggestions', []),
    }
    question.save(update_fields=[
        'quality_score', 'quality_verdict', 'quality_feedback'])
    return JsonResponse({'success': True, **result})


@login_required
@require_http_methods(["POST"])
@rate_limit('exam_ai_grade_all')
def exam_ai_grade_all(request, pk):
    """Queue whole-exam AI quality assessment (async + polling, T40
    notification on completion)."""
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)

    from celery import current_app
    from .tasks import exam_grade_status, grade_exam_questions_task

    grade_exam_questions_task.delay(exam.id)
    if current_app.conf.task_always_eager:
        return JsonResponse({'success': True, 'queued': False,
                             'status': exam_grade_status(exam.id)})
    return JsonResponse({'success': True, 'queued': True})


@login_required
def exam_ai_grade_status(request, pk):
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)
    from .tasks import exam_grade_status
    return JsonResponse(exam_grade_status(exam.id))


@login_required
@require_http_methods(["POST"])
def exam_questions_bulk_delete(request, pk):
    """Bulk-delete selected questions of one exam (plan v3 3.5)."""
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    try:
        raw_ids = json.loads(request.body or '{}').get('ids') or []
        ids = list({int(i) for i in raw_ids})[:200]
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': '参数错误'}, status=400)
    if not ids:
        return JsonResponse({'success': False, 'error': '未选择题目'}, status=400)

    selected = exam.questions.filter(pk__in=ids)
    deleted = selected.count()
    selected.delete()  # cascades to type-specific rows — report questions only
    return JsonResponse({'success': True, 'deleted': deleted,
                         'message': f'已删除 {deleted} 道题目'})


@login_required
@require_http_methods(["POST"])
@rate_limit('exam_questions_bulk_ai_modify')
def exam_questions_bulk_ai_modify(request, pk):
    """Queue batch AI modification of selected questions (async + polling,
    T40 notification on completion)."""
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    from apps.ai_agents.ai_config import is_configured
    if not is_configured():
        return ai_unconfigured_error(status=400)

    try:
        data = json.loads(request.body or '{}')
        ids = list({int(i) for i in (data.get('ids') or [])})[:200]
        instruction = (data.get('instruction') or '').strip()
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': '参数错误'}, status=400)
    if not ids:
        return JsonResponse({'success': False, 'error': '未选择题目'}, status=400)
    if not instruction:
        return JsonResponse({'success': False, 'error': '修改指令不能为空'}, status=400)

    from celery import current_app
    from .tasks import bulk_modify_questions_task, bulk_modify_status

    bulk_modify_questions_task.delay(exam.id, ids, instruction)
    if current_app.conf.task_always_eager:
        return JsonResponse({'success': True, 'queued': False,
                             'status': bulk_modify_status(exam.id)})
    return JsonResponse({'success': True, 'queued': True})


@login_required
def exam_bulk_modify_status(request, pk):
    exam = get_object_or_404(Exam, pk=pk)
    if not (request.user == exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)
    from .tasks import bulk_modify_status
    return JsonResponse(bulk_modify_status(exam.id))


#: T37 calibration thresholds: min sample, and pass-rate bands.
CALIBRATION_MIN_SAMPLE = 20
CALIBRATION_TOO_EASY_RATE = 85   # above → 偏简单（建议提升难度）
CALIBRATION_TOO_HARD_RATE = 40   # below → 偏难（建议降低难度）

_DIFFICULTY_LADDER = ('easy', 'medium', 'hard')


def _calibration(stat: dict, current_difficulty: str) -> dict:
    """{'suggestion': bool, 'verdict': str, 'new_difficulty': str|None} from
    one question's answer statistics. Suggests the adjacent rung of the
    difficulty ladder only (already at the extreme → no suggestion)."""
    total = stat.get('total', 0)
    rate = stat.get('rate')
    if total < CALIBRATION_MIN_SAMPLE or rate is None:
        return {'suggestion': False, 'verdict': '', 'new_difficulty': None}
    ladder = _DIFFICULTY_LADDER
    idx = ladder.index(current_difficulty) \
        if current_difficulty in ladder else 1
    if rate >= CALIBRATION_TOO_EASY_RATE:
        new = ladder[min(idx + 1, len(ladder) - 1)]
        if new == current_difficulty:
            return {'suggestion': False, 'verdict': '', 'new_difficulty': None}
        return {'suggestion': True, 'verdict': '偏简单',
                'new_difficulty': new}
    if rate <= CALIBRATION_TOO_HARD_RATE:
        new = ladder[max(idx - 1, 0)]
        if new == current_difficulty:
            return {'suggestion': False, 'verdict': '', 'new_difficulty': None}
        return {'suggestion': True, 'verdict': '偏难',
                'new_difficulty': new}
    return {'suggestion': False, 'verdict': '', 'new_difficulty': None}


@login_required
@require_http_methods(["POST"])
def question_difficulty_adopt(request, pk):
    """One-click adopt of a calibration suggestion (plan v3 1.5): sets the
    question's difficulty to the suggested value. Manual-confirmation
    design — the system never changes difficulty on its own."""
    question = get_object_or_404(Question, pk=pk)
    if not (request.user == question.exam.created_by or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    try:
        difficulty = (json.loads(request.body or '{}').get('difficulty') or '')
    except ValueError:
        difficulty = ''
    if difficulty not in _DIFFICULTY_LADDER:
        return JsonResponse({'success': False, 'error': '难度值无效'}, status=400)

    question.difficulty = difficulty
    question.save(update_fields=['difficulty'])
    return JsonResponse({'success': True,
                         'message': f'已调整难度为 {question.get_difficulty_display()}'})


# ---------------------------------------------------------------------------
# Question bank page (v4 Phase 4 + T57): dashboard, browse, promote, clone
# ---------------------------------------------------------------------------


@login_required
def instructor_bank_view(request):
    """Question-bank console (instructor/staff): coverage dashboard +
    QKV-filtered question list with promote/clone actions."""
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied

    from .models import QuestionIndex

    params = request.GET
    filter_course = (params.get('course') or '').strip()
    filter_kp = (params.get('kp') or '').strip()
    filter_difficulty = (params.get('difficulty') or '').strip()
    filter_quality = (params.get('quality') or '').strip()
    search = (params.get('q') or '').strip()

    rows = QuestionIndex.objects.select_related(
        'question', 'question__exam', 'question__exam__created_by')
    if filter_course:
        rows = rows.filter(course_id=filter_course)
    if filter_difficulty:
        rows = rows.filter(difficulty=filter_difficulty)
    if filter_quality.isdigit():
        rows = rows.filter(quality_score__gte=int(filter_quality))
    if filter_kp:
        rows = rows.filter(question__knowledge_points__id=filter_kp).distinct()
    if search:
        rows = rows.filter(question__question_text__icontains=search)
    rows = rows.prefetch_related('question__knowledge_points')
    questions = [row.question for row in rows.order_by(
        'question__exam_id', '-updated_at')[:100]]

    # Dashboard: per-course bank aggregates (T57 coverage matrix lite)
    course_rows = (QuestionIndex.objects
                   .filter(question__exam__isnull=True)
                   .values('course_id', 'course__title')
                   .annotate(count=Count('question'),
                             avg_quality=Avg('quality_score')))
    dashboard = [{
        'course_id': row['course_id'],
        'title': row['course__title'] or '未归属课程',
        'count': row['count'],
        'avg_quality': (round(row['avg_quality'])
                        if row['avg_quality'] is not None else None),
    } for row in course_rows]

    context = {
        'questions': questions,
        'dashboard': dashboard,
        'filter_course': filter_course,
        'filter_kp': filter_kp,
        'filter_difficulty': filter_difficulty,
        'filter_quality': filter_quality,
        'search': search,
        'filter_courses': (Course.objects.filter(instructor=request.user)
                           .order_by('title')),
        'bank_exams': Exam.objects.filter(created_by=request.user)
        .order_by('-created_at')[:20],
    }
    if filter_course:
        from apps.learning.models import KnowledgePoint
        context['filter_kps'] = KnowledgePoint.objects.filter(
            course_id=filter_course).order_by('order', 'id')
    return render(request, 'examination/question_bank.html', context)


@login_required
@require_http_methods(["POST"])
def bank_promote_question(request, pk):
    """Promote an exam question into the reusable bank (fingerprint-idempotent)."""
    question = get_object_or_404(Question, pk=pk)
    owner_ok = (question.exam_id is None
                or request.user.is_staff
                or question.exam.created_by == request.user)
    if not owner_ok:
        return JsonResponse({'success': False, 'error': 'Permission denied'},
                            status=403)

    from .question_bank import promote_to_bank
    bank = promote_to_bank(question)
    return JsonResponse({'success': True, 'bank_id': bank.id,
                         'message': f'已入库（题库题 #{bank.id}）'})


@login_required
@require_http_methods(["POST"])
def bank_clone_to_exam(request, pk):
    """Clone a bank question into one of the instructor's exams."""
    question = get_object_or_404(Question, pk=pk)
    if not (request.user.is_staff or request.user.user_type == 'instructor'):
        return JsonResponse({'success': False, 'error': 'Permission denied'},
                            status=403)
    if question.exam_id is not None:
        return JsonResponse({'success': False,
                             'error': '该题目不在题库中（属于考试）——请先入库'},
                            status=400)

    try:
        data = json.loads(request.body or '{}')
        exam_id = int(data.get('exam_id') or 0)
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': '参数错误'}, status=400)
    exam = Exam.objects.filter(pk=exam_id).first()
    if exam is None or (exam.created_by != request.user
                        and not request.user.is_staff):
        return JsonResponse({'success': False,
                             'error': '考试不存在或不属于你'}, status=403)

    from .question_bank import use_in_exam
    order = exam.questions.count()
    clone = use_in_exam(question, exam, order=order)
    return JsonResponse({'success': True, 'question_id': clone.id,
                         'message': f'已克隆到考试「{exam.title}」（第 {order + 1} 题）'})


class ExamReviewView(LoginRequiredMixin, TemplateView):
    """Instructor essay grading console: needs_review answers per attempt."""

    template_name = 'examination/exam_review.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        exam = get_object_or_404(Exam, pk=self.kwargs['pk'])
        user = self.request.user
        if not (user == exam.created_by or user.is_staff):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied

        attempts = exam.student_attempts.filter(is_submitted=True).select_related('student')
        from .kp_analysis import exam_kp_analysis
        review_items = []
        for attempt in attempts:
            essay_answers = ExamAnswer.objects.filter(
                student_exam=attempt, question__question_type='essay'
            ).select_related('question').order_by('question__order')
            if essay_answers:
                review_items.append({
                    'attempt': attempt,
                    'student': attempt.student,
                    'answers': essay_answers,
                    # T45: the same per-KP analysis the student sees
                    'kp_analysis': exam_kp_analysis(attempt),
                })
        context['exam'] = exam
        context['review_items'] = review_items
        return context

    def render_to_response(self, context, **kwargs):
        """CSV export (?export=csv) — per-attempt score sheet."""
        if self.request.GET.get('export') == 'csv':
            import csv
            import io

            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(['用户名', '姓名', '尝试', '题目', '题型',
                             '得分', '满分', '总分'])
            for item in context['review_items']:
                for answer in item['answers']:
                    writer.writerow([
                        item['student'].username,
                        item['student'].get_full_name(),
                        item['attempt'].attempt_number,
                        answer.question.question_text[:60],
                        answer.question.get_question_type_display(),
                        answer.points_awarded if answer.points_awarded is not None else '',
                        answer.question.points,
                        item['attempt'].score if item['attempt'].score is not None else '',
                    ])
            response = HttpResponse(
                '﻿' + buf.getvalue(), content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = (
                f'attachment; filename="exam_{context["exam"].id}_scores.csv"')
            return response
        return super().render_to_response(context, **kwargs)


@login_required
@require_http_methods(["POST"])
def exam_review_grade(request, pk):
    """Grade one essay answer (instructor) and recompute the attempt score."""
    answer = get_object_or_404(ExamAnswer, pk=pk)
    if not (request.user == answer.student_exam.exam.created_by
            or request.user.is_staff):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    data = json.loads(request.body)
    try:
        points = int(data.get('points', 0))
    except (TypeError, ValueError):
        return JsonResponse({'success': False, 'error': '分值无效'}, status=400)

    max_points = answer.question.points
    if points < 0 or points > max_points:
        return JsonResponse({'success': False, 'error': f'分值需在 0-{max_points} 之间'}, status=400)

    answer.points_awarded = points
    answer.is_correct = points >= max_points * 0.6
    answer.feedback = (data.get('feedback') or '').strip()
    answer.status = 'graded'
    answer.graded_by = request.user
    answer.save()

    from apps.examination.question_ai import recompute_exam_scores
    recompute_exam_scores(answer.student_exam.exam)

    return JsonResponse({
        'success': True,
        'message': f'已评分 {points}/{max_points} 分，尝试总分已重算',
    })


@login_required
def question_create(request, exam_id):
    """Manual question creation form (exam creator/staff) — all four types.

    用户要求（2026-12-17）：生成试卷后应能继续「编辑添加」——本视图提供
    手动逐题添加；草稿考试可用（已发布需先下线，与编辑规则一致）。
    """
    exam = get_object_or_404(Exam, pk=exam_id)
    if not (request.user == exam.created_by or request.user.is_staff):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    if exam.is_published:
        messages.error(request, '已发布的考试不能直接添加题目——请先「下线」再操作')
        return redirect('examination:exam-manage')

    from .models import (CodeQuestion, EssayQuestion,
                         MultipleChoiceQuestion, Question, TrueFalseQuestion)

    q_type = (request.GET.get('type') or request.POST.get('question_type')
              or 'multiple_choice')
    if q_type not in dict(Question.QUESTION_TYPES):
        q_type = 'multiple_choice'

    if request.method == 'POST':
        import json as _json

        updated = {
            'type': q_type,  # validate_code_question 按该键判断是否代码题
            'text': (request.POST.get('text') or '').strip(),
            'points': int(request.POST.get('points') or 5),
        }
        if not updated['text']:
            messages.error(request, '题干不能为空')
            return redirect(f'{reverse("examination:question-create", args=[exam.id])}?type={q_type}')

        if q_type == 'multiple_choice':
            options = {'A': request.POST.get('option_a', ''),
                       'B': request.POST.get('option_b', ''),
                       'C': request.POST.get('option_c', ''),
                       'D': request.POST.get('option_d', '')}
            updated['options'] = options
            updated['correct_answer'] = request.POST.get('correct_answer', 'A')
            updated['explanation'] = request.POST.get('explanation', '')
            if updated['correct_answer'] not in options:
                messages.error(request, '正确答案必须是 A/B/C/D 之一')
                return redirect(f'{reverse("examination:question-create", args=[exam.id])}?type={q_type}')
        elif q_type == 'true_false':
            updated['correct_answer'] = (request.POST.get('correct_answer') == 'true')
            updated['explanation'] = request.POST.get('explanation', '')
        elif q_type == 'code':
            updated['starter_code'] = request.POST.get('starter_code', '')
            updated['solution_code'] = request.POST.get('solution_code', '')
            updated['explanation'] = request.POST.get('explanation', '')
            try:
                test_cases = _json.loads(request.POST.get('test_cases', '[]'))
                if not isinstance(test_cases, list):
                    raise ValueError('test_cases 必须是 JSON 数组')
                updated['test_cases'] = test_cases
            except (ValueError, _json.JSONDecodeError) as e:
                messages.error(request, f'测试用例格式错误: {e}')
                return redirect(f'{reverse("examination:question-create", args=[exam.id])}?type={q_type}')
            from .question_ai import validate_code_question
            ok, message = validate_code_question(updated)
            if not ok:
                messages.error(request, f'参考答案未通过测试用例（{message}）——未保存')
                return redirect(f'{reverse("examination:question-create", args=[exam.id])}?type={q_type}')
        elif q_type == 'essay':
            updated['word_limit'] = int(request.POST.get('word_limit') or 0)
            updated['rubric'] = request.POST.get('rubric', '')
            updated['sample_answer'] = request.POST.get('sample_answer', '')

        question = Question.objects.create(
            exam=exam, question_type=q_type,
            question_text=updated['text'], points=updated['points'],
            order=exam.questions.count())
        # typed detail row（与 exam_assembly.save_generated_questions 同构）
        if q_type == 'multiple_choice':
            MultipleChoiceQuestion.objects.create(
                question=question, options=updated['options'],
                correct_answer=updated['correct_answer'],
                explanation=updated['explanation'])
        elif q_type == 'true_false':
            TrueFalseQuestion.objects.create(
                question=question, correct_answer=updated['correct_answer'],
                explanation=updated['explanation'])
        elif q_type == 'code':
            CodeQuestion.objects.create(
                question=question, starter_code=updated['starter_code'],
                solution_code=updated['solution_code'],
                test_cases=updated['test_cases'],
                explanation=updated['explanation'])
        elif q_type == 'essay':
            EssayQuestion.objects.create(
                question=question, word_limit=updated['word_limit'],
                rubric=updated['rubric'], sample_answer=updated['sample_answer'])
        if exam.course_id:
            kp_ids = request.POST.getlist('knowledge_points')
            question.knowledge_points.set(
                exam.course.knowledge_points.filter(pk__in=kp_ids))

        messages.success(request, '题目已添加')
        return redirect('examination:exam-manage')

    context = {
        'exam': exam,
        'create_mode': True,
        'question_type': q_type,
        'question_type_label': dict(Question.QUESTION_TYPES).get(q_type, ''),
        'data': {'text': '', 'points': 5, 'correct_answer': 'A',
                 'options': {'A': '', 'B': '', 'C': '', 'D': ''},
                 'starter_code': '', 'solution_code': '', 'test_cases': [],
                 'explanation': '', 'word_limit': 0, 'rubric': '',
                 'sample_answer': ''},
        'option_a': '', 'option_b': '', 'option_c': '', 'option_d': '',
        'test_cases_json': '[]',
        'available_kps': (exam.course.knowledge_points.all()
                          if exam.course_id else None),
        'selected_kp_ids': [],
    }
    return render(request, 'examination/question_form.html', context)


@login_required
def question_edit(request, pk):
    """Manual question editing form (exam creator/staff) — all four types."""
    question = get_object_or_404(Question, pk=pk)
    if not (request.user == question.exam.created_by or request.user.is_staff):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied

    from .question_ai import apply_question, question_to_dict

    if request.method == 'POST':
        import json as _json

        updated = question_to_dict(question)
        updated['text'] = (request.POST.get('text') or '').strip()
        updated['points'] = int(request.POST.get('points', question.points))
        q_type = question.question_type

        if q_type == 'multiple_choice':
            options = {'A': request.POST.get('option_a', ''),
                       'B': request.POST.get('option_b', ''),
                       'C': request.POST.get('option_c', ''),
                       'D': request.POST.get('option_d', '')}
            updated['options'] = options
            updated['correct_answer'] = request.POST.get('correct_answer', 'A')
            updated['explanation'] = request.POST.get('explanation', '')
            if updated['correct_answer'] not in options:
                messages.error(request, '正确答案必须是 A/B/C/D 之一')
                return redirect('examination:question-edit', pk=question.pk)
        elif q_type == 'true_false':
            updated['correct_answer'] = (request.POST.get('correct_answer') == 'true')
            updated['explanation'] = request.POST.get('explanation', '')
        elif q_type == 'code':
            updated['starter_code'] = request.POST.get('starter_code', '')
            updated['solution_code'] = request.POST.get('solution_code', '')
            updated['explanation'] = request.POST.get('explanation', '')
            try:
                test_cases = _json.loads(request.POST.get('test_cases', '[]'))
                if not isinstance(test_cases, list):
                    raise ValueError('test_cases 必须是 JSON 数组')
                updated['test_cases'] = test_cases
            except (ValueError, _json.JSONDecodeError) as e:
                messages.error(request, f'测试用例格式错误: {e}')
                return redirect('examination:question-edit', pk=question.pk)
            # Sandbox validation before saving code questions (skill mode)
            from .question_ai import validate_code_question
            ok, message = validate_code_question(updated)
            if not ok:
                messages.error(request, f'参考答案未通过测试用例（{message}）——未保存')
                return redirect('examination:question-edit', pk=question.pk)
        elif q_type == 'essay':
            updated['word_limit'] = int(request.POST.get('word_limit') or 0)
            updated['rubric'] = request.POST.get('rubric', '')
            updated['sample_answer'] = request.POST.get('sample_answer', '')

        points_changed = updated['points'] != question.points
        apply_question(question, updated)
        # Knowledge points: only those of the exam's course are accepted
        # (filtered server-side — never trust the posted ids).
        if question.exam.course_id:
            kp_ids = request.POST.getlist('knowledge_points')
            question.knowledge_points.set(
                question.exam.course.knowledge_points.filter(pk__in=kp_ids))
        else:
            question.knowledge_points.clear()
        if points_changed:
            from .question_ai import recompute_exam_scores
            recompute_exam_scores(question.exam)

        messages.success(request, '题目已更新')
        return redirect('examination:exam-manage')

    context = {
        'question': question,
        'create_mode': False,
        'question_type': question.question_type,
        'data': question_to_dict(question),
        # flat option fields for the template (no `in` operator in DTL)
        'option_a': question_to_dict(question).get('options', {}).get('A', ''),
        'option_b': question_to_dict(question).get('options', {}).get('B', ''),
        'option_c': question_to_dict(question).get('options', {}).get('C', ''),
        'option_d': question_to_dict(question).get('options', {}).get('D', ''),
        'test_cases_json': json.dumps(
            question_to_dict(question).get('test_cases', []), ensure_ascii=False),
        'available_kps': (question.exam.course.knowledge_points.all()
                          if question.exam.course_id else []),
        'selected_kp_ids': list(
            question.knowledge_points.values_list('id', flat=True)),
    }
    return render(request, 'examination/question_form.html', context)


class ExamResultsView(LoginRequiredMixin, DetailView):
    """Display exam results and score breakdown"""
    """Display exam results and score breakdown"""
    model = StudentExam
    template_name = 'examination/exam_results.html'
    context_object_name = 'student_exam'
    pk_url_kwarg = 'attempt_id'

    def get_queryset(self):
        """Only allow users to view their own results"""
        return StudentExam.objects.filter(student=self.request.user, is_submitted=True)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student_exam = self.object

        # Get all answers with question details
        answers = ExamAnswer.objects.filter(
            student_exam=student_exam
        ).select_related('question').prefetch_related(
            'question__multiplechoicequestion', 'question__codequestion',
            'question__essayquestion', 'question__truefalsequestion'
        ).order_by('question__order')

        answers_data = []
        for answer in answers:
            a_data = {
                'answer': answer,
                'question': answer.question,
                'specific': answer.question.get_specific_question()
            }
            answers_data.append(a_data)

        context['answers'] = answers_data
        context['total_points'] = student_exam.exam.get_total_points()
        context['earned_points'] = sum(
            a.points_awarded for a in answers if a.points_awarded is not None
        )
        context['is_passing'] = student_exam.is_passing()
        # T45: per-knowledge-point score analysis (which KPs scored low)
        from .kp_analysis import exam_kp_analysis
        context['kp_analysis'] = exam_kp_analysis(student_exam)
        # T7: answer keys/explanations are only shown when the exam allows
        # immediate results (show_results_immediately)
        context['show_details'] = student_exam.exam.show_results_immediately

        # Certificate (if one was generated before)
        try:
            context['certificate'] = student_exam.certificate
        except Certificate.DoesNotExist:
            context['certificate'] = None

        return context


@login_required
def certificate_download(request, attempt_id):
    """Download (or lazily generate) the certificate PDF for a passed attempt."""
    student_exam = get_object_or_404(
        StudentExam,
        id=attempt_id,
        student=request.user,
        is_submitted=True
    )

    if not student_exam.is_passing():
        return render(request, 'examination/certificate_unavailable.html', {
            'student_exam': student_exam,
        }, status=403)

    certificate = Certificate.objects.filter(student_exam=student_exam).first()
    if certificate is None:
        from .certificates import generate_certificate_pdf

        certificate = Certificate(student_exam=student_exam)
        certificate.save()  # assigns verification_code first (PDF embeds it)
        pdf_bytes = generate_certificate_pdf(
            student_exam, verification_code=certificate.verification_code)
        certificate.certificate_pdf.save(
            f'certificate_{student_exam.id}.pdf',
            ContentFile(pdf_bytes),
        )
        certificate.save()

    response = FileResponse(certificate.certificate_pdf.open('rb'),
                            content_type='application/pdf')
    response['Content-Disposition'] = (
        f'attachment; filename="certificate-{certificate.verification_code[:8]}.pdf"'
    )
    return response


def certificate_verify(request, code):
    """Public certificate verification page (code lookup)."""
    certificate = Certificate.objects.filter(
        verification_code=code
    ).select_related('student_exam__student', 'student_exam__exam').first()

    return render(request, 'examination/certificate_verify.html', {
        'certificate': certificate,
        'valid': certificate is not None,
    })
