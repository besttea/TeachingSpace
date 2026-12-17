"""Skill-level tunable parameters — the harness architecture's adjustment
knobs (user feedback 2026-09-17: skill 参数化可调机制必须体现在 AI 设置中).

Every skill reads its knobs through :func:`skill_params` instead of
hardcoding temperature/max_tokens/caps. Three layering levels, lowest
wins over default, highest wins overall:

1. ``DEFAULTS`` (this file) — sane production defaults
2. ``AI_SKILL_PARAMS`` setting — a JSON object (set via .env, e.g.
   ``AI_SKILL_PARAMS={"exam_generation": {"max_questions": 20, "temperature": 0.5}}``)
3. per-knob env vars ``AI_SKILL_<NAME>_<KEY>`` (e.g.
   ``AI_SKILL_EXAM_GENERATION_TEMPERATURE=0.6``) — for container/task-specific
   tuning without touching .env JSON
"""

import logging
import os

from django.conf import settings

logger = logging.getLogger(__name__)

DEFAULTS = {
    'exam_generation': {
        # phase 1 (planner): question type distribution
        'plan_temperature': 0.2,
        'plan_max_tokens': 2000,  # 30 题题型数组需 ~300+ token；300 会被截断（用户反馈「只能生成10道题」）
        # phase 2 (worker): one request per question
        'temperature': 0.2,
        'max_tokens': 1200,
        'max_questions': 30,
        # sandbox validation of code questions before saving
        'validate_code': True,
        # near-duplicate filtering (SequenceMatcher ratio on normalized text)
        'dedup_enabled': True,
        'dedup_threshold': 0.85,
    },
    'exercise_generation': {
        'temperature': 0.2,
        # 1500 常常不够（description + starter + solution + 多个 test_cases +
        # 3 条 hints 的 JSON，推理模型还会先花思考预算）→ 截断后 harness 拿不到
        # 完整 JSON。2026-12-17 实测：20 个主题里 6 个被截断报「未返回文本内容」。
        'max_tokens': 4000,
        'max_attempts': 2,       # 空响应/截断时重试次数
        'max_fix_attempts': 2,   # sandbox-feedback regeneration loop
        'validate_code': True,
        'dedup_enabled': True,
        'dedup_threshold': 0.85,
    },
    'course_design': {
        'outline_temperature': 0.2,
        'outline_max_tokens': 800,
        # Outline generation is batched: N chapters per planner call. A long
        # outline in one response gets truncated by the model's output budget
        # and the JSON salvage then yields an unusable shape (empty outline).
        # 3 (not 5): the planner is a reasoning model, so its thinking spends
        # part of outline_batch_max_tokens — 5 chapters routinely came back
        # cut off (live run 2026-09-18: 6 of 10 chapters).
        'outline_batch_size': 3,
        'outline_batch_max_tokens': 3000,
        'outline_repair_attempts': 1,   # re-ask when a batch is unusable
        # Lessons per chapter for the AUTO mode (the create form can pin an
        # exact count per course instead).
        'min_lessons_per_chapter': 2,
        'max_lessons_per_chapter': 4,
        'content_temperature': 0.3,
        'content_max_tokens': 1200,
        'deep_content_temperature': 0.5,
        'deep_content_max_tokens': 3000,
        'max_lessons': 30,   # content budget per run (cell generation only —
                             # never drops chapters/lessons from the outline)
        'max_cells_per_lesson': 10,
    },
    'knowledge_extraction': {
        'temperature': 0.2,
        'max_tokens': 800,
        'max_points_per_chapter': 8,   # 每章上限（章节级兜底调用）
        'max_points_per_section': 5,   # 每小节上限（2026-12-03 逐小节提炼）
        'chapter_char_cap': 6000,   # teaching text truncated before the call
        'dedup_enabled': True,
        'dedup_threshold': 0.85,
    },
    'prereq_suggestion': {
        'temperature': 0.2,
        'max_tokens': 1000,
        'max_pairs': 12,   # suggested prerequisite pairs per course run
        'min_kps': 2,      # fewer KPs → no suggestion (task error)
    },
    'question_quality': {
        'temperature': 0.2,
        'max_tokens': 700,
    },
    # ---- cell-level generation (lesson editor AI toolbar) ----
    'text_generation': {
        'temperature': 0.5,
        'max_tokens': 1200,
        'context_char_cap': 4000,
    },
    'code_generation': {
        'temperature': 0.3,
        'max_tokens': 900,
        'context_char_cap': 4000,
    },
    'image_generation': {
        'temperature': 0.4,
        'max_tokens': 1500,
        'max_fix_attempts': 2,   # validator-feedback repair loop
        'render_timeout': 120,   # seconds for the Manim still render
        # Default image backend = Doubao Seedream (direct text-to-image);
        # 'manim' keeps the AI-script + local still-frame path. The model id
        # is also selectable on the settings page (ai_models['image'] wins).
        'backend': 'doubao_seedream',
        'model': 'doubao-seedream-5-0-pro-260628',
        'size': '1024x1024',     # Seedream size preset
        'watermark': False,
    },
    'video_generation': {
        'temperature': 0.4,
        'max_tokens': 1500,
        'max_fix_attempts': 2,   # validator-feedback repair loop
        'render_quality': 'medium',   # low|medium|high|production
        'render_timeout': 300,
        'default_duration': 60,       # target seconds (script pacing only)
        # Default video backend = Doubao Seedance (direct text-to-video);
        # 'manim' keeps the AI-script + local render path. The model id is
        # also selectable on the settings page (ai_models['video'] wins).
        'backend': 'doubao_seedance',
        'model': 'doubao-seedance-2-5-260628',
        'resolution': '720p',    # 480p|720p|1080p
        'ratio': '16:9',
        'seedance_duration': 5,  # seconds of generated footage (not the Manim pacing above)
        'watermark': False,
        'seedance_timeout': 300,  # seconds to wait for the Seedance task
    },
}


def _cast(value: str, like):
    """Cast an env-var string to the default value's type."""
    if isinstance(like, bool):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    if isinstance(like, int):
        return int(value)
    if isinstance(like, float):
        return float(value)
    return value


def skill_params(name: str) -> dict:
    """Effective parameters for one skill (layered, see module docstring).

    Layering (highest wins): DB PlatformSetting ``ai_skill_params:<name>``
    (web settings page) → per-knob env vars → AI_SKILL_PARAMS setting →
    DEFAULTS in this file.
    """
    if name not in DEFAULTS:
        # Skill name ↔ config key mismatch is a code bug (a skill silently
        # running with empty params would KeyError at first use) — surface
        # it loudly instead.
        logger.error(
            'skill_params(%r): no defaults registered in DEFAULTS — '
            'skill name and config key are out of sync (see DEFAULTS keys)', name)
    params = dict(DEFAULTS.get(name, {}))

    configured = getattr(settings, 'AI_SKILL_PARAMS', None) or {}
    params.update(configured.get(name, {}) or {})

    env_prefix = f'AI_SKILL_{name.upper()}_'
    for key in list(params):
        raw = os.environ.get(env_prefix + key.upper())
        if raw is None:
            continue
        try:
            params[key] = _cast(raw, params[key])
        except ValueError:
            pass  # malformed override: keep the previous layer's value

    # Web-tunable DB layer (highest priority — the settings page wins).
    try:
        from apps.core.settings_db import get_platform_setting
        db_override = get_platform_setting(f'ai_skill_params:{name}', {}) or {}
        if isinstance(db_override, dict):
            for key in list(params):
                if key in db_override:
                    try:
                        params[key] = _cast(str(db_override[key]), params[key])
                    except ValueError:
                        pass  # malformed web value: keep the lower layer
    except Exception as e:  # pragma: no cover — defensive, DB may be mid-migrate
        logger.warning('skill_params(%s): DB layer unavailable: %s', name, e)
    return params
