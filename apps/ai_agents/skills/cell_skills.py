"""Cell-level generation skills — the lesson editor's AI toolbar backend.

Four skills, one per cell type (user feedback 2026-09-17): text, code,
image (Doubao Seedream or a Manim still frame) and video (Doubao Seedance
or a Manim animation). All follow the Skill contract: produce content
dicts, never persist; knobs live in skill_config DEFAULTS (editable on the
web settings page); every model call goes through HarnessCore (role
routing + fallback + audit) — except the direct Doubao API backends, which
are plain HTTP and audit nothing.
"""

import logging

from django.conf import settings

from .. import ai_config
from ..harness import HarnessCore
from ..image_backends import generate_seedream_image
from ..skill_config import skill_params
from ..video_backends import generate_seedance_video
from .base import Skill

logger = logging.getLogger(__name__)


def _context_block(context: str, cap: int) -> str:
    """Optional grounding material (ClassLib/lesson text), truncated."""
    text = (context or '').strip()
    if not text:
        return ''
    return f'\n\nGround the content in this material (cover its key points):\n{text[:cap]}'


def _strip_fences(script: str) -> str:
    return (script or '').replace('```python', '').replace('```', '').strip()


def _generate_manim_script(params: dict, base_prompt: str,
                           repair_feedback: str = '') -> tuple:
    """One harness call for a Manim script; returns (script, error)."""
    prompt = base_prompt
    if repair_feedback:
        prompt = (
            f'Your previous Manim script was REJECTED by the validator:\n'
            f'{repair_feedback}\n\n'
            f'Fix ONLY the reported problem and keep the script complete and '
            f'short. Return the corrected Python code, no fences.\n\n'
            f'{base_prompt}')
    try:
        result = HarnessCore.call(
            prompt, role='worker',
            system_prompt='You are an expert in Manim. Return Python code only.',
            temperature=params['temperature'],
            max_tokens=params['max_tokens'])
    except Exception as e:
        logger.warning('manim script generation failed: %s', e)
        return '', str(e)[:200]
    return _strip_fences(result), ''


def _validated_manim_script(params: dict, base_prompt: str) -> dict:
    """Generate + validate + repair loop (validator feedback fed back to
    the model, ≤ max_fix_attempts repairs — the truncated/broken-script
    failure mode the user hit)."""
    from apps.video_generator.script_validator import validate_script

    max_attempts = params.get('max_fix_attempts', 2)
    script, error = _generate_manim_script(params, base_prompt)
    if error and not script:
        return {'script': '', 'error': error, 'validated': False}
    for attempt in range(max_attempts + 1):
        problems = validate_script(script) if script else ['空脚本']
        if not problems:
            return {'script': script, 'error': '', 'validated': True}
        if attempt >= max_attempts:
            return {
                'script': script,
                'error': '脚本校验失败: ' + '; '.join(problems[:3]),
                'validated': False,
            }
        logger.warning('manim script invalid (%s) — repair attempt %d',
                       problems[0], attempt + 1)
        script, error = _generate_manim_script(
            params, base_prompt, repair_feedback='; '.join(problems[:3]))
        if error and not script:
            return {'script': '', 'error': error, 'validated': False}
    return {'script': '', 'error': '脚本校验失败', 'validated': False}


class TextSkill(Skill):
    """Generate markdown teaching content for one topic."""

    name = 'text_generation'
    description = 'AI 生成文本单元格：Markdown 教学内容（可接地素材）'

    def __init__(self):
        self.params = skill_params(self.name)

    def run(self, topic, context='') -> dict:
        params = self.params
        prompt = (
            f'Write a Markdown teaching section on "{topic}" for a Python '
            f'learning notebook: 2-4 paragraphs, clear headings (##), one '
            f'bullet list, inline code where useful; LaTeX $...$ allowed for '
            f'math. Chinese. Markdown ONLY — no fences around the whole '
            f'answer.\n\n{topic}{_context_block(context, params["context_char_cap"])}')
        try:
            result = HarnessCore.call(
                prompt, role='worker',
                system_prompt='You are a Python instructor writing notebook '
                              'text cells. Markdown only.',
                temperature=params['temperature'],
                max_tokens=params['max_tokens'])
        except Exception as e:
            logger.warning('text generation failed: %s', e)
            return {'content': '', 'error': str(e)[:200]}
        return {'content': (result or '').strip()}

    def revise(self, instruction, existing='', context='') -> dict:
        """指令式处理：结合小节上下文（前后单元格 + 素材）修改/扩展当前内容。

        返回**完整**的更新后单元格内容（前端整体替换），不是补丁。
        """
        params = self.params
        prompt = (
            f'You are editing ONE text cell of a Python teaching notebook. '
            f'Apply the instructor\'s instruction to the current cell content '
            f'(revise, extend or transform it). Stay strictly on the section '
            f'topic and consistent with the neighbouring cells — do NOT '
            f'repeat material they already cover.\n\n'
            f'{context}\n\n'
            f'当前单元格内容（据此修改）:\n{existing}\n\n'
            f'教师指令:\n{instruction}\n\n'
            f'Return the COMPLETE updated cell content (the whole cell, not a '
            f'diff). Markdown ONLY — no fences around the whole answer; '
            f'2-4 paragraphs scale, headings ##, one bullet list, inline code '
            f'where useful; LaTeX $...$ allowed. Chinese.')
        try:
            result = HarnessCore.call(
                prompt, role='worker',
                system_prompt='You are a Python instructor editing notebook '
                              'text cells. Markdown only.',
                temperature=params['temperature'],
                max_tokens=params['max_tokens'])
        except Exception as e:
            logger.warning('text revision failed: %s', e)
            return {'content': '', 'error': str(e)[:200]}
        return {'content': (result or '').strip()}


class CodeSkill(Skill):
    """Generate a runnable Python snippet for one topic."""

    name = 'code_generation'
    description = 'AI 生成代码单元格：可运行的 Python 示例（可接地素材）'

    def __init__(self):
        self.params = skill_params(self.name)

    def run(self, topic, context='') -> dict:
        params = self.params
        prompt = (
            f'Write ONE runnable Python code cell teaching "{topic}": '
            f'5-15 lines, self-contained, with a short comment header and a '
            f'print that shows the result. No markdown fences, code only.'
            f'{_context_block(context, params["context_char_cap"])}')
        try:
            result = HarnessCore.call(
                prompt, role='worker',
                system_prompt='You write short, correct, runnable Python '
                              'notebook cells. Code only.',
                temperature=params['temperature'],
                max_tokens=params['max_tokens'])
        except Exception as e:
            logger.warning('code generation failed: %s', e)
            return {'content': '', 'error': str(e)[:200]}
        return {'content': (result or '').strip()}

    def revise(self, instruction, existing='', context='') -> dict:
        """指令式处理：结合小节上下文修改/扩展当前代码。返回完整新代码。"""
        params = self.params
        prompt = (
            f'You are editing ONE code cell of a Python teaching notebook. '
            f'Apply the instructor\'s instruction to the current code (revise, '
            f'extend, simplify or transform it). Stay consistent with the '
            f'section topic and the neighbouring cells — do NOT duplicate '
            f'what they already show.\n\n'
            f'{context}\n\n'
            f'当前代码（据此修改）:\n{existing}\n\n'
            f'教师指令:\n{instruction}\n\n'
            f'Return the COMPLETE updated code (the whole cell, not a diff). '
            f'Python code ONLY — no markdown fences; 5-15 lines, '
            f'self-contained, short comment header, a print that shows the '
            f'result.')
        try:
            result = HarnessCore.call(
                prompt, role='worker',
                system_prompt='You write short, correct, runnable Python '
                              'notebook cells. Code only.',
                temperature=params['temperature'],
                max_tokens=params['max_tokens'])
        except Exception as e:
            logger.warning('code revision failed: %s', e)
            return {'content': '', 'error': str(e)[:200]}
        return {'content': (result or '').strip()}


class ImageSkill(Skill):
    """Text-to-image with two backends (settings-page selectable).

    Default ``doubao_seedream``: direct Doubao Seedream API call (token from
    the ``doubao_pic`` env var). ``manim``: the AI-script + local still-frame
    path. Any Seedream failure (missing token, HTTP/network error) falls back
    to Manim automatically — never raises.
    """

    name = 'image_generation'
    description = 'AI 文生图：豆包 Seedream 直连 / Manim 静帧（自动回退）'

    def __init__(self):
        self.params = skill_params(self.name)

    def run(self, description) -> dict:
        params = self.params
        override = ai_config.ai_models_override()
        backend = override.get('image_backend') or params['backend']
        model = override.get('image') or params['model']
        if backend == 'doubao_seedream':
            result = generate_seedream_image(
                prompt=description, model=model, size=params['size'],
                watermark=params['watermark'],
                token=ai_config.image_token(),
                base_url=getattr(settings, 'DOUBAO_IMAGE_BASE_URL', ''))
            if result.get('success'):
                return {**result, 'backend': 'doubao_seedream',
                        'description': description}
            logger.warning('seedream 生图失败（%s）— 回退 Manim 静帧',
                           result.get('error'))
        prompt = (
            f'Create a Manim Community script that draws a STATIC diagram '
            f'illustrating: "{description}"\n\n'
            f'Requirements:\n'
            f'1. from manim import *; one Scene subclass; construct method\n'
            f'2. Build the shapes/text with no long animations — short FadeIn '
            f'is fine, the last frame must be the complete diagram\n'
            f'3. Use MathTex/Text with Chinese only via Text(font="Noto Sans CJK SC") '
            f'or avoid Chinese in labels; prefer English labels + simple shapes\n'
            f'4. KEEP IT SHORT: at most 40 lines, at most 8 objects\n'
            f'5. No interactivity, no file IO, no imports beyond manim\n'
            f'Return ONLY the Python code, no fences.')
        result = _validated_manim_script(params, prompt)
        result['description'] = description
        result['backend'] = 'manim'
        return result


class VideoSkill(Skill):
    """Text-to-video with two backends (settings-page selectable).

    Default ``doubao_seedance``: direct Doubao Seedance API call — the
    task is submitted, polled to completion and the video downloaded (token
    from the ``doubao_pic`` env var). ``manim``: the AI-script path, whose
    render stays with the caller. Any Seedance failure (missing token,
    HTTP/network error, timeout) falls back to Manim automatically.
    """

    name = 'video_generation'
    description = 'AI 文生视频：豆包 Seedance 直连 / Manim 动画脚本（自动回退，渲染由调用方异步执行）'

    def __init__(self):
        self.params = skill_params(self.name)

    def generate_script(self, instruction, existing='', difficulty='beginner',
                        duration=60) -> dict:
        """Manim 脚本生成/修改（Manim 动画单元格的 AI 生成程序后端）。

        ``existing`` 为空 = 按指令（场景描述）生成新脚本；非空 = 指令式
        修改现有脚本（返回完整新脚本）。脚本经校验器 + 修复循环（≤
        ``max_fix_attempts`` 次反馈修复）。
        """
        params = self.params
        if existing:
            prompt = (
                f'You are editing a Manim Community animation script for a '
                f'{difficulty} level student, paced for about {duration} '
                f'seconds. Apply the instructor\'s instruction to the current '
                f'script — revise, extend or fix it. Return the COMPLETE '
                f'updated script (not a diff).\n\n'
                f'当前脚本:\n{existing}\n\n'
                f'教师指令:\n{instruction}\n\n'
                f'Requirements:\n'
                f'1. from manim import *; one Scene subclass; construct method\n'
                f'2. Clear animations: Write, FadeIn, Transform, Create\n'
                f'3. Visualize with shapes, axes, Text or MathTex (prefer '
                f'English labels for reliability)\n'
                f'4. KEEP IT SHORT: at most 60 lines\n'
                f'5. No file IO, no network, no imports beyond manim\n'
                f'Return ONLY the Python code, no fences.')
        else:
            prompt = (
                f'Create a Manim Community animation explaining '
                f'"{instruction}" for a {difficulty} level student, paced for '
                f'about {duration} seconds.\n\n'
                f'Requirements:\n'
                f'1. from manim import *; one Scene subclass; construct method\n'
                f'2. Clear animations: Write, FadeIn, Transform, Create\n'
                f'3. Visualize with shapes, axes, Text or MathTex (prefer '
                f'English labels for reliability)\n'
                f'4. KEEP IT SHORT: at most 60 lines\n'
                f'5. No file IO, no network, no imports beyond manim\n'
                f'Return ONLY the Python code, no fences.')
        result = _validated_manim_script(params, prompt)
        result['topic'] = instruction
        return result

    def run(self, topic, difficulty='beginner', duration=60) -> dict:
        params = self.params
        override = ai_config.ai_models_override()
        backend = override.get('video_backend') or params['backend']
        model = override.get('video') or params['model']
        if backend == 'doubao_seedance':
            result = generate_seedance_video(
                prompt=topic, model=model, resolution=params['resolution'],
                ratio=params['ratio'], duration=params['seedance_duration'],
                watermark=params['watermark'],
                timeout=params['seedance_timeout'],
                token=ai_config.video_token(),
                base_url=getattr(settings, 'DOUBAO_VIDEO_BASE_URL', ''))
            if result.get('success'):
                return {**result, 'backend': 'doubao_seedance', 'topic': topic}
            logger.warning('seedance 视频生成失败（%s）— 回退 Manim 动画',
                           result.get('error'))
        result = self.generate_script(
            topic, difficulty=difficulty, duration=duration)
        result['backend'] = 'manim'
        return result
