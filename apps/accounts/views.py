from django.shortcuts import render, redirect
from django.conf import settings
from django.contrib.auth import login, authenticate, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.contrib import messages
from django.db import IntegrityError
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods
from datetime import timedelta

from .models import User, StudentProfile
from apps.learning.models import Enrollment, LessonProgress
from apps.training.models import Submission
from apps.examination.models import StudentExam

#: Max profile picture size (5 MB)
MAX_PROFILE_PICTURE_SIZE = 5 * 1024 * 1024

#: Login brute-force protection (per username+IP, cache-backed).
#: Defaults live in the rate registry (apps/core/rate_limit.py) as
#: ``login_attempt`` — 参数设置页「请求限流」卡可覆盖（评审 P0-1：复用
#: 现有 rate_limit 体系）。
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 15 * 60


def _login_limit_params():
    """(limit, window_seconds) for login attempts — DB override wins."""
    try:
        from apps.core.settings_db import get_platform_setting
        override = get_platform_setting('rate:login_attempt', {}) or {}
        limit = int(override.get('limit', LOGIN_MAX_ATTEMPTS))
        window = int(override.get('window_seconds', LOGIN_LOCKOUT_SECONDS))
        return max(1, limit), max(30, window)
    except (TypeError, ValueError):
        return LOGIN_MAX_ATTEMPTS, LOGIN_LOCKOUT_SECONDS


def _login_failure_key(request, username):
    return f'login_fail:{request.META.get("REMOTE_ADDR", "unknown")}:{username}'


def _login_limited(request, username):
    from django.core.cache import cache
    limit, _window = _login_limit_params()
    return (cache.get(_login_failure_key(request, username), 0) >= limit)


def _login_failure(request, username):
    from django.core.cache import cache
    _limit, window = _login_limit_params()
    key = _login_failure_key(request, username)
    cache.add(key, 0, window)  # ensures the TTL window exists
    cache.incr(key)


def _login_success(request, username):
    from django.core.cache import cache
    cache.delete(_login_failure_key(request, username))


def register_view(request):
    """User registration view (self-registration is student-only)"""
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    if request.method == 'POST':
        # Get form data. user_type is fixed to 'student' — instructor/admin
        # accounts must be created by an administrator, never self-assigned.
        username = request.POST.get('username', '').strip()
        email = request.POST.get('email', '').strip()
        password = request.POST.get('password')
        password_confirm = request.POST.get('password_confirm')

        # Validation
        if not all([username, email, password, password_confirm]):
            messages.error(request, 'All fields are required.')
            return render(request, 'accounts/register.html')

        if password != password_confirm:
            messages.error(request, 'Passwords do not match.')
            return render(request, 'accounts/register.html')

        # Enforce Django's configured password validators
        try:
            validate_password(password, user=User(username=username, email=email))
        except ValidationError as e:
            for message_text in e.messages:
                messages.error(request, message_text)
            return render(request, 'accounts/register.html')

        if User.objects.filter(username=username).exists():
            messages.error(request, 'Username already exists.')
            return render(request, 'accounts/register.html')

        if User.objects.filter(email=email).exists():
            messages.error(request, 'Email already exists.')
            return render(request, 'accounts/register.html')

        # Create user
        try:
            user = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                user_type='student'
            )

            python_experience = request.POST.get('python_experience', 'beginner')
            StudentProfile.objects.create(
                user=user,
                python_experience=python_experience
            )

            # Log the user in
            login(request, user)
            messages.success(request, f'Welcome {username}! Your account has been created.')
            return redirect('accounts:dashboard')

        except IntegrityError:
            # Race on username/email uniqueness
            messages.error(request, 'Username or email already exists.')
            return render(request, 'accounts/register.html')
        except Exception as e:
            messages.error(request, f'Error creating account: {str(e)}')
            return render(request, 'accounts/register.html')

    return render(request, 'accounts/register.html')


def login_view(request):
    """User login view"""
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')

        if not all([username, password]):
            messages.error(request, 'Both username and password are required.')
            return render(request, 'accounts/login.html')

        # Brute-force protection: lock after repeated failures
        if _login_limited(request, username):
            _limit, window = _login_limit_params()
            messages.error(
                request,
                f'尝试次数过多，请 {max(1, window // 60)} 分钟后再试。')
            return render(request, 'accounts/login.html')

        # Authenticate user
        user = authenticate(request, username=username, password=password)

        if user is not None:
            login(request, user)
            _login_success(request, username)
            messages.success(request, f'Welcome back, {user.username}!')

            # Redirect to next parameter (same-host / relative URLs only)
            # or the dashboard. Never trust an arbitrary external URL.
            next_url = request.GET.get('next', '')
            if not url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                next_url = ''
            if not next_url:
                next_url = 'accounts:dashboard'
            return redirect(next_url)
        else:
            _login_failure(request, username)
            messages.error(request, 'Invalid username or password.')
            return render(request, 'accounts/login.html')

    return render(request, 'accounts/login.html')


@require_http_methods(["POST"])
def logout_view(request):
    """User logout view (POST-only: logout is a state change)"""
    logout(request)
    messages.success(request, 'You have been logged out successfully.')
    return redirect('home')


@login_required
def dashboard_view(request):
    """User dashboard view"""
    context = {
        'user': request.user
    }

    # Student-specific data
    if request.user.user_type == 'student':
        # Get student profile
        try:
            profile = StudentProfile.objects.get(user=request.user)
            context['profile'] = profile
        except StudentProfile.DoesNotExist:
            # Create profile if it doesn't exist
            profile = StudentProfile.objects.create(user=request.user)
            context['profile'] = profile

        # Get enrollments
        enrollments = Enrollment.objects.filter(
            student=request.user,
            is_active=True
        ).select_related('course')
        context['enrollments'] = enrollments
        context['total_courses'] = enrollments.count()

        # 自适应学习建议（申报书 P0·A1）：前置已满足的未掌握知识点 +
        # 具体动作（重做错题/去练习/去学习），规则文案无 AI 依赖。
        from apps.training.recommender import learning_suggestions
        context['suggestions'] = learning_suggestions(request.user, limit=3)

        # Get recent lesson progress
        recent_lessons = LessonProgress.objects.filter(
            enrollment__student=request.user
        ).select_related(
            'lesson',
            'lesson__chapter',
            'lesson__chapter__course'
        ).order_by('-last_accessed')[:5]
        context['recent_lessons'] = recent_lessons

        # Get submission statistics
        total_submissions = Submission.objects.filter(student=request.user).count()
        passed_submissions = Submission.objects.filter(
            student=request.user,
            status='passed'
        ).count()
        context['total_submissions'] = total_submissions
        context['passed_submissions'] = passed_submissions

        # Get exam statistics
        exam_attempts = StudentExam.objects.filter(student=request.user, is_submitted=True)
        context['exams_taken'] = exam_attempts.count()
        context['exams_passed'] = sum(1 for attempt in exam_attempts if attempt.is_passing())

        # Calculate completion stats
        completed_lessons = LessonProgress.objects.filter(
            enrollment__student=request.user,
            is_completed=True
        ).count()
        context['completed_lessons'] = completed_lessons

        # Recent activity (last 7 days)
        week_ago = timezone.now() - timedelta(days=7)
        recent_activity = LessonProgress.objects.filter(
            enrollment__student=request.user,
            last_accessed__gte=week_ago
        ).count()
        context['recent_activity'] = recent_activity

        # Learning calendar: activity counts per day over the last 90 days
        from collections import Counter
        ninety_days_ago = timezone.now().date() - timedelta(days=89)
        activity_counts = Counter()
        for day in LessonProgress.objects.filter(
            enrollment__student=request.user,
            last_accessed__date__gte=ninety_days_ago
        ).values_list('last_accessed__date', flat=True):
            activity_counts[day] += 1
        for day in Submission.objects.filter(
            student=request.user,
            submitted_at__date__gte=ninety_days_ago
        ).values_list('submitted_at__date', flat=True):
            activity_counts[day] += 1
        for day in StudentExam.objects.filter(
            student=request.user, is_submitted=True,
            start_time__date__gte=ninety_days_ago
        ).values_list('start_time__date', flat=True):
            activity_counts[day] += 1
        activity = []
        for offset in range(90):
            day = ninety_days_ago + timedelta(days=offset)
            activity.append({'date': day, 'count': activity_counts.get(day, 0)})
        context['activity'] = activity

    # Instructor-specific data
    elif request.user.user_type == 'instructor':
        from apps.learning.models import Course

        # Get courses taught
        courses_taught = Course.objects.filter(instructor=request.user)
        context['courses_taught'] = courses_taught
        context['total_courses_taught'] = courses_taught.count()

        # Get total enrollments across all courses
        total_students = Enrollment.objects.filter(
            course__instructor=request.user,
            is_active=True
        ).values('student').distinct().count()
        context['total_students'] = total_students

    return render(request, 'accounts/dashboard.html', context)


@login_required
def profile_view(request):
    """User profile view and edit"""
    if request.method == 'POST':
        # Update basic info
        user = request.user
        user.first_name = request.POST.get('first_name', '')
        user.last_name = request.POST.get('last_name', '')
        new_email = request.POST.get('email', user.email).strip()
        user.bio = request.POST.get('bio', '')

        # Email must stay unique (and not be silently reset by a blank field)
        if new_email and new_email != user.email and User.objects.filter(email=new_email).exists():
            messages.error(request, 'Email already exists.')
            return redirect('accounts:profile')
        user.email = new_email

        # Handle profile picture upload (size + type checked)
        if 'profile_picture' in request.FILES:
            upload = request.FILES['profile_picture']
            if upload.size > MAX_PROFILE_PICTURE_SIZE:
                messages.error(request, 'Profile picture must be smaller than 5 MB.')
                return redirect('accounts:profile')
            if not (upload.content_type or '').startswith('image/'):
                messages.error(request, 'Profile picture must be an image file.')
                return redirect('accounts:profile')
            user.profile_picture = upload

        user.save()

        # Update student profile if exists
        if hasattr(user, 'student_profile'):
            profile = user.student_profile
            profile.python_experience = request.POST.get('python_experience', profile.python_experience)
            profile.save()

        messages.success(request, 'Profile updated successfully!')
        return redirect('accounts:profile')

    context = {
        'user': request.user
    }

    # Get student profile if exists
    if hasattr(request.user, 'student_profile'):
        context['profile'] = request.user.student_profile

    return render(request, 'accounts/profile.html', context)


# ---------------------------------------------------------------------------
# 网页参数设置（分角色：学生个人偏好 / 教师生成默认值 + AI 旋钮 / 管理员全局）
# ---------------------------------------------------------------------------

_PERSONAL_PREF_KEYS = (
    'default_difficulty',        # instructor: beginner/intermediate/advanced
    'default_chapter_count',     # instructor: 1-10
    'default_lessons_per_chapter',  # instructor: 0 = auto, 2-5 fixed
    'default_exam_question_count',  # instructor: 1-30
    'heartbeat_enabled',         # student: bool (学习时长心跳)
)

# 管理员可编辑的全局限流条目（key → (label, 代码默认值)）
#: 限流默认值单一来源：apps/core/rate_limit.py::ENDPOINT_DEFAULTS（与各端点
#: 装饰器共享同一张表，设置页清空即回退到这些值）。
from apps.core.rate_limit import ENDPOINT_DEFAULTS as _GLOBAL_RATE_DEFAULTS

_SKILL_NAMES = ('exam_generation', 'exercise_generation',
                'course_design', 'knowledge_extraction',
                'text_generation', 'code_generation',
                'image_generation', 'video_generation')

#: course_design 的结构化表单字段（key → (类型, 下限, 上限)）。课程生成是教师
#: 最常调的一块，裸 JSON 太不友好；其余 skill 组仍用 JSON 文本域。
#: 高级 JSON（skill_course_design）保留并可覆盖这里的任何键。
_COURSE_DESIGN_STRUCTURED = {
    'min_lessons_per_chapter': (int, 1, 4),
    'max_lessons_per_chapter': (int, 2, 6),
    'outline_batch_size': (int, 1, 10),
    'outline_repair_attempts': (int, 0, 3),
    'max_lessons': (int, 1, 50),
    'max_cells_per_lesson': (int, 1, 20),
    'outline_temperature': (float, 0.0, 1.0),
    'content_temperature': (float, 0.0, 1.0),
}

#: 结构化字段的渲染元数据（步长 / 单位提示），模板直接读，避免在 HTML 里散落数字
_COURSE_DESIGN_FIELD_META = {
    'min_lessons_per_chapter': {'label': '每章单元数下限', 'step': '1'},
    'max_lessons_per_chapter': {'label': '每章单元数上限', 'step': '1'},
    'outline_batch_size': {'label': '每批生成章节数', 'step': '1'},
    'outline_repair_attempts': {'label': '不合格重试次数', 'step': '1'},
    'max_lessons': {'label': '整套课程单元上限', 'step': '1'},
    'max_cells_per_lesson': {'label': '每单元单元格上限', 'step': '1'},
    'outline_temperature': {'label': '大纲温度', 'step': '0.1'},
    'content_temperature': {'label': '内容温度', 'step': '0.1'},
}


@login_required
def settings_view(request):
    """Role-gated web settings page.

    - 学生: personal preferences only (heartbeat toggle)
    - 教师: personal defaults + AI skill parameter JSONs (content tuning)
    - 管理员: additionally global rate limits + AI daily cost limit
    """
    from apps.ai_agents.skill_config import DEFAULTS as SKILL_DEFAULTS
    from apps.core.settings_db import (
        get_platform_setting, set_platform_setting)

    is_admin = request.user.is_staff
    is_instructor = is_admin or request.user.user_type == 'instructor'
    saved_message = None

    if request.method == 'POST':
        # ---- personal preferences (all roles) ----
        prefs = dict(request.user.preferences or {})
        if is_instructor:
            difficulty = request.POST.get('default_difficulty')
            if difficulty in ('beginner', 'intermediate', 'advanced'):
                prefs['default_difficulty'] = difficulty
            try:
                prefs['default_chapter_count'] = max(
                    1, min(int(request.POST.get('default_chapter_count', 3)), 10))
            except (TypeError, ValueError):
                prefs['default_chapter_count'] = 3
            try:
                prefs['default_lessons_per_chapter'] = max(
                    0, min(int(request.POST.get('default_lessons_per_chapter', 0)), 6))
            except (TypeError, ValueError):
                prefs['default_lessons_per_chapter'] = 0
            try:
                prefs['default_exam_question_count'] = max(
                    1, min(int(request.POST.get('default_exam_question_count', 10)), 30))
            except (TypeError, ValueError):
                prefs['default_exam_question_count'] = 10
        else:
            prefs['heartbeat_enabled'] = (
                request.POST.get('heartbeat_enabled') == 'on')
        request.user.preferences = prefs
        request.user.save()

        # ---- AI skill parameters (instructor + admin) ----
        if is_instructor:
            import json as _json
            from apps.ai_agents.skill_config import skill_params

            for name in _SKILL_NAMES:
                if name == 'course_design':
                    continue  # structured form below
                raw = (request.POST.get(f'skill_{name}') or '').strip()
                if not raw:
                    set_platform_setting(f'ai_skill_params:{name}', {},
                                         category='ai', description=f'{name} 参数')
                    continue
                try:
                    parsed = _json.loads(raw)
                    if not isinstance(parsed, dict):
                        raise ValueError('必须是 JSON 对象')
                except (ValueError, _json.JSONDecodeError) as e:
                    messages.error(request, f'{name} 参数 JSON 格式错误：{e}')
                    return redirect('accounts:settings')
                set_platform_setting(f'ai_skill_params:{name}', parsed,
                                     category='ai', description=f'{name} 参数')

            # ---- course_design: structured fields + advanced JSON overlay ----
            cd_advanced = (request.POST.get('skill_course_design') or '').strip()
            cd_posted = any(f'cd_{key}' in request.POST
                            for key in _COURSE_DESIGN_STRUCTURED)
            if cd_posted or cd_advanced:
                # Layer over the current effective values so fields the form
                # did not send keep whatever they resolve to today.
                merged = dict(skill_params('course_design'))
                for key, (cast, lo, hi) in _COURSE_DESIGN_STRUCTURED.items():
                    raw = request.POST.get(f'cd_{key}')
                    if raw is None or str(raw).strip() == '':
                        continue
                    try:
                        value = max(lo, min(cast(raw), hi))
                    except (TypeError, ValueError):
                        continue  # malformed input: keep the effective value
                    merged[key] = round(value, 2) if cast is float else value
                if cd_advanced:
                    try:
                        parsed = _json.loads(cd_advanced)
                        if not isinstance(parsed, dict):
                            raise ValueError('必须是 JSON 对象')
                    except (ValueError, _json.JSONDecodeError) as e:
                        messages.error(
                            request, f'course_design 高级 JSON 格式错误：{e}')
                        return redirect('accounts:settings')
                    merged.update(parsed)  # 高级 JSON 覆盖结构化字段
                set_platform_setting('ai_skill_params:course_design', merged,
                                     category='ai', description='course_design 参数')
            else:
                # 表单未包含课程生成参数 → 恢复默认值（与 JSON 文本域留空同义）
                set_platform_setting('ai_skill_params:course_design', {},
                                     category='ai', description='course_design 参数')

            # ---- 模型选择（教师 + 管理员）：只收非空字段，整存整替 ----
            # 单表单每次提交全部字段，merge 无意义；留空 = 回退 env/默认，
            # 全空 = {} 复位。密钥在下方「我的 API 密钥」卡按角色配置。
            override = {}
            from apps.ai_agents import ai_config
            for key in ('default', 'planner', 'worker', 'grader', 'image', 'video'):
                raw = (request.POST.get(f'model_{key}') or '').strip()
                if raw:
                    override[key] = raw
            image_backend = (request.POST.get('model_image_backend') or '').strip()
            if image_backend in dict(ai_config.IMAGE_BACKENDS):
                override['image_backend'] = image_backend
            video_backend = (request.POST.get('model_video_backend') or '').strip()
            if video_backend in dict(ai_config.VIDEO_BACKENDS):
                override['video_backend'] = video_backend
            set_platform_setting('ai_models', override, category='ai',
                                 description='模型路由覆盖（默认/规划/生成/评分/生图/视频/后端）')

            # ---- 我的 API 密钥（教师 + 管理员，2026-12-02 修正：每个人各用各的）
            # 留空 = 保持；勾选「清除」= 删除已存值。
            from apps.core.credentials_db import USER_FIELDS, \
                set_user_credentials
            updates = {field: request.POST.get(f'user_cred_{field}', '')
                       for field in USER_FIELDS}
            clears = [field for field in USER_FIELDS
                      if request.POST.get(f'user_cred_clear_{field}') == 'on']
            set_user_credentials(request.user, updates, clears)

        # ---- global knobs (admin only) ----
        if is_admin:
            from apps.core.settings_db import delete_platform_setting
            for key, (d_limit, d_window) in _GLOBAL_RATE_DEFAULTS.items():
                limit_raw = (request.POST.get(f'rate_limit_{key}') or '').strip()
                window_raw = (request.POST.get(f'rate_window_{key}') or '').strip()
                if not limit_raw and not window_raw:
                    # 双空 = 清除覆盖，回退到代码默认值（与页面提示一致）
                    delete_platform_setting(f'rate:{key}')
                    continue
                try:
                    limit = max(1, int(limit_raw or d_limit))
                    window = max(30, int(window_raw or d_window))
                except (TypeError, ValueError):
                    continue
                set_platform_setting(
                    f'rate:{key}', {'limit': limit, 'window_seconds': window},
                    category='rate', description='请求限流')
            try:
                cost = float(request.POST.get('ai_cost_limit_daily') or -1)
                if cost >= 0:
                    set_platform_setting('ai_cost_limit_daily', cost,
                                         category='ai', description='AI 每日成本上限（USD）')
            except (TypeError, ValueError):
                pass

            # ---- 平台全局 API 密钥（仅管理员，按角色兜底）：env 优先于全局；
            # 个人密钥优先于全局。留空保持不变；页面永不明文回显。
            from apps.core.credentials_db import set_ai_credentials
            set_ai_credentials({
                'default': {
                    'api_key': request.POST.get('cred_default_api_key', ''),
                    'base_url': request.POST.get('cred_default_base_url', ''),
                },
                'planner': {
                    'api_key': request.POST.get('cred_planner_api_key', ''),
                    'base_url': request.POST.get('cred_planner_base_url', ''),
                },
                'worker': {
                    'api_key': request.POST.get('cred_worker_api_key', ''),
                    'base_url': request.POST.get('cred_worker_base_url', ''),
                },
                'grader': {
                    'api_key': request.POST.get('cred_grader_api_key', ''),
                    'base_url': request.POST.get('cred_grader_base_url', ''),
                },
                'image': {'token': request.POST.get('cred_image_token', '')},
                'video': {'token': request.POST.get('cred_video_token', '')},
            })

        messages.success(request, '设置已保存')
        return redirect('accounts:settings')

    context = {
        'is_admin': is_admin,
        'is_instructor': is_instructor,
        'prefs': dict(request.user.preferences or {}),
        'saved_message': saved_message,
    }

    if is_instructor:
        import json as _json
        from apps.ai_agents.skill_config import skill_params

        context['skill_rows'] = [
            {
                'name': name,
                'current_json': _json.dumps(current, ensure_ascii=False)
                if current else '',
                'defaults': list(SKILL_DEFAULTS.get(name, {}).items()),
            }
            for name in _SKILL_NAMES
            if name != 'course_design'   # rendered as a structured form below
            for current in [get_platform_setting(f'ai_skill_params:{name}', {})]
        ]

        # 课程生成参数：结构化字段取「当前有效值」（DB > env > 默认），
        # 高级 JSON 只显示已存入 DB 的覆盖项。
        cd_current = skill_params('course_design')
        cd_stored = get_platform_setting('ai_skill_params:course_design', {}) or {}
        context['course_design_fields'] = [
            {
                'key': key,
                'label': _COURSE_DESIGN_FIELD_META[key]['label'],
                'step': _COURSE_DESIGN_FIELD_META[key]['step'],
                'min': lo,
                'max': hi,
                'value': cd_current.get(key, lo),
            }
            for key, (cast, lo, hi) in _COURSE_DESIGN_STRUCTURED.items()
        ]
        context['course_design_advanced_json'] = (
            _json.dumps(cd_stored, ensure_ascii=False) if cd_stored else '')

        # 模型选择卡：value = 已存入 DB 的覆盖值（可为空），placeholder =
        # 当前生效值。留空 = 回退到生效值（env/默认），与 POST 语义一致。
        from apps.ai_agents import ai_config
        from apps.ai_agents.harness import HarnessCore

        stored_models = get_platform_setting('ai_models', {}) or {}
        if not isinstance(stored_models, dict):
            stored_models = {}
        img_params = skill_params('image_generation')
        vid_params = skill_params('video_generation')

        context['model_rows'] = [
            {'name': 'model_default', 'label': '默认模型（聊天 / 通用兜底）',
             'stored': stored_models.get('default', ''),
             'effective': ai_config.model_name()},
            {'name': 'model_planner', 'label': '规划模型（大纲 / 题型分布）',
             'stored': stored_models.get('planner', ''),
             'effective': HarnessCore.role_model('planner')},
            {'name': 'model_worker', 'label': '生成模型（单元内容 / 习题 / 考题）',
             'stored': stored_models.get('worker', ''),
             'effective': HarnessCore.role_model('worker')},
            {'name': 'model_grader', 'label': '评分模型（评分 / 校验反馈）',
             'stored': stored_models.get('grader', ''),
             'effective': HarnessCore.role_model('grader')},
            {'name': 'model_image', 'label': '生图模型（仅豆包 Seedream 后端使用）',
             'stored': stored_models.get('image', ''),
             'effective': stored_models.get('image') or img_params['model']},
            {'name': 'model_video', 'label': '视频模型（仅豆包 Seedance 后端使用）',
             'stored': stored_models.get('video', ''),
             'effective': stored_models.get('video') or vid_params['model']},
        ]
        context['model_image_backend_stored'] = stored_models.get('image_backend', '')
        context['model_image_backend_effective'] = (
            stored_models.get('image_backend') or img_params['backend'])
        context['model_video_backend_stored'] = stored_models.get('video_backend', '')
        context['model_video_backend_effective'] = (
            stored_models.get('video_backend') or vid_params['backend'])
        context['model_suggestions'] = ai_config.KNOWN_MODELS
        context['image_model_suggestions'] = (
            list(ai_config.KNOWN_MODELS) + [img_params['model']])
        context['video_model_suggestions'] = (
            list(ai_config.KNOWN_MODELS) + [vid_params['model']])
        context['video_backends'] = ai_config.VIDEO_BACKENDS
    if is_admin:
        context['rate_rows'] = [
            {
                'key': key,
                'default_limit': defaults[0],
                'default_window': defaults[1],
                'current_limit': current.get('limit', defaults[0]),
                'current_window': current.get('window_seconds', defaults[1]),
            }
            for key, defaults in _GLOBAL_RATE_DEFAULTS.items()
            for current in [get_platform_setting(f'rate:{key}', {})]
        ]
        context['ai_cost_current'] = get_platform_setting(
            'ai_cost_limit_daily',
            getattr(settings, 'AI_COST_LIMIT_DAILY', 50.0))

        # 平台全局密钥卡：只回传「是否已配置」状态（按角色），绝不明文回显。
        from apps.core.credentials_db import TEXT_ROLES, role_credential
        from apps.ai_agents import ai_config

        providers = ai_config.providers()
        active = ai_config.provider_name()
        context['cred_status'] = {
            role: {
                'api_key': bool(role_credential(role, 'api_key')),
                'base_url': bool(role_credential(role, 'base_url')),
            }
            for role in TEXT_ROLES
        }
        context['cred_status_image'] = bool(role_credential('image', 'token'))
        context['cred_status_video'] = bool(role_credential('video', 'token'))
        context['cred_env_locked'] = bool(
            providers.get(active, {}).get('api_key', ''))

    # 我的 API 密钥（教师 + 管理员）：个人层级状态，永不明文回显
    if is_instructor:
        from apps.core.credentials_db import USER_FIELDS, user_credential
        context['user_cred_status'] = {
            field: bool(user_credential(request.user, field))
            for field in USER_FIELDS
        }
        context['user_cred_roles'] = [
            {'label': '默认（聊天 / 兜底）', 'key_field': 'api_key',
             'url_field': 'base_url'},
            {'label': '规划（大纲 / 题型分布）', 'key_field': 'planner_api_key',
             'url_field': 'planner_base_url'},
            {'label': '生成（单元内容 / 习题 / 考题）',
             'key_field': 'worker_api_key', 'url_field': 'worker_base_url'},
            {'label': '评分（评分 / 校验）', 'key_field': 'grader_api_key',
             'url_field': 'grader_base_url'},
        ]
    if is_admin:
        context['cred_status_rows'] = [
            {'role': 'default', 'label': '默认（聊天 / 兜底）'},
            {'role': 'planner', 'label': '规划'},
            {'role': 'worker', 'label': '生成'},
            {'role': 'grader', 'label': '评分'},
        ]

    return render(request, 'accounts/settings.html', context)


@login_required
def notifications_view(request):
    """Notification list (OPTIMIZATION_PLAN T40) — own notifications only."""
    from .models import Notification
    from django.core.paginator import Paginator

    items = Notification.objects.filter(user=request.user)
    paginator = Paginator(items, 20)
    page_obj = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'accounts/notifications.html', {
        'page_obj': page_obj,
    })


@login_required
@require_http_methods(["POST"])
def notifications_mark_read(request):
    """Mark all of the current user's notifications read (bell badge clears)."""
    from .models import Notification

    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    return redirect('accounts:notifications')
