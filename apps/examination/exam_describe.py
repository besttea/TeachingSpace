"""Exam-description autofill (plan v3 3.4): one-shot worker call turning a
title into a short student-facing description. Never raises — an empty
string means "model unavailable", and the caller falls back to manual."""

import logging

logger = logging.getLogger(__name__)

_SYSTEM = '你是考试设计助手。只输出考试说明本身，不要任何前缀或引号。'


def generate_exam_description(title: str, course_title: str = '') -> str:
    """Return a 1-2 sentence exam description for ``title`` (or '')."""
    from apps.ai_agents.harness import HarnessCore

    scope = f'（课程：{course_title}）' if course_title else ''
    prompt = (
        f'请为考试「{title}」{scope}写一段考试说明：1-2 句话，面向学生，'
        f'说明考试范围、题型与要求。直接输出说明文本。')
    try:
        text = str(HarnessCore.call(
            prompt, role='worker', system_prompt=_SYSTEM,
            temperature=0.4, max_tokens=200)).strip()
    except Exception as e:
        logger.warning('exam describe failed for %r: %s', title, e)
        return ''
    # strip stray quotes/fences the model may wrap the answer in
    text = text.strip('"\'`“”\n')
    return text[:500]
