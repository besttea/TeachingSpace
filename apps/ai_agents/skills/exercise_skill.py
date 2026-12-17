"""ExerciseSkill — exercise generation with a sandbox validation fix-loop.

Pipeline: generate (worker) → validate in sandbox → on failure inject the
execution feedback and regenerate (max 2 fixes) → return the exercise dict
with its validation status. The caller persists.

Batch callers (generate_exercises) pass ``existing`` so every new exercise
prompt carries the already-generated titles as negative examples — the
per-request model has no memory, and without this it repeats the same
canonical exercise.
"""

import json
import logging

from ..harness import HarnessCore
from ..skill_config import skill_params
from .base import Skill
from .text_similarity import is_near_duplicate

logger = logging.getLogger(__name__)

_CONTRACT = """
Return JSON ONLY with this exact structure:
{
    "title": "Exercise Title",
    "description": "Problem description...",
    "starter_code": "def function_name():\\n    pass",
    "solution_code": "def function_name():\\n    # solution",
    "test_cases": [
        {"input": "function_name(1, 2)", "expected": 3, "is_hidden": false}
    ],
    "hints": [
        {"order": 1, "content": "First hint...", "points_penalty": 2}
    ]
}

Test cases are FUNCTION-BASED: 'input' is a Python expression calling the
student's function; 'expected' is the EXACT return value. At least 3 cases.
"""


def _existing_context(existing: list) -> str:
    """Negative-example list for batch generation."""
    if not existing:
        return ''
    lines = [f"- {title[:60]}" for title in existing[-10:]]
    return ('\n\nExercises ALREADY generated on this topic (MUST NOT repeat '
            'or rephrase them):\n' + '\n'.join(lines))


class ExerciseSkill(Skill):
    name = 'exercise_generation'
    description = 'AI 生成习题：生成 → 沙箱验证 → 反馈修复循环'

    def __init__(self):
        self.params = skill_params(self.name)

    def run(self, topic, difficulty='beginner', existing=None) -> dict:
        params = self.params
        existing = existing or []
        exercise = self._generate(topic, difficulty, existing)
        ok, message, detail = self.validate(exercise)
        attempts = 1

        while not ok and attempts <= params['max_fix_attempts']:
            logger.warning('exercise failed validation (%s) — fix attempt %d',
                           message, attempts)
            exercise = self._fix(exercise, f'{message}: {detail.get("error") or ""}')
            ok, message, detail = self.validate(exercise)
            attempts += 1

        return {
            'exercise': exercise,
            'validated': ok,
            'validation_message': message,
            'attempts': attempts,
        }

    def validate(self, payload: dict) -> tuple[bool, str]:
        if not self.params['validate_code']:
            return True, '跳过沙箱验证（skill 参数）', {}
        from ..training_agent import validate_exercise
        ok, message, detail = validate_exercise(
            payload.get('solution_code', ''), payload.get('test_cases', []))
        return ok, message, detail

    def _call_worker(self, prompt):
        """调 worker 生成 JSON；空响应/被截断时重试（默认 2 次）。

        2026-12-17：max_tokens=1500 时推理模型常常耗尽预算，harness 抛
        「模型未返回文本内容」，直接失败丢题。
        """
        attempts = max(1, int(self.params.get('max_attempts', 2)))
        last_error = None
        for attempt in range(attempts):
            try:
                result = HarnessCore.call(
                    prompt, role='worker',
                    system_prompt='You are an expert Python coding interviewer. JSON only.',
                    temperature=self.params['temperature'],
                    max_tokens=self.params['max_tokens'], json_mode=True)
            except Exception as e:
                last_error = e
                logger.warning('exercise worker failed (attempt %d/%d): %s',
                               attempt + 1, attempts, e)
                continue
            if isinstance(result, list):
                result = result[0] if result else {}
            if isinstance(result, dict) and result:
                return result
            logger.warning('exercise worker returned empty (attempt %d/%d)',
                           attempt + 1, attempts)
        if last_error is not None:
            raise last_error
        return {}

    def _generate(self, topic, difficulty, existing) -> dict:
        prompt = (
            f"Create a Python coding exercise on {topic} for {difficulty} level.\n"
            f"Requirements: clear problem statement; starter skeleton; a solution "
            f"that PASSES all test cases; ≥3 edge-case test cases; 3 progressive "
            f"hints.\n\n{_CONTRACT}"
            f"{_existing_context(existing)}")
        return self._call_worker(prompt)

    def _fix(self, previous, feedback) -> dict:
        prompt = (
            f"Your previous exercise draft was REJECTED by the sandbox executor:\n"
            f"{feedback}\n\nPrevious draft:\n{json.dumps(previous, ensure_ascii=False)[:3000]}"
            f"\n\nFix it so solution_code passes ALL test_cases. Return the corrected "
            f"full JSON.\n\n{_CONTRACT}")
        return self._call_worker(prompt)

    def is_duplicate(self, exercise: dict, existing: list) -> bool:
        """Near-duplicate check against already-accepted exercises (batch)."""
        if not self.params['dedup_enabled']:
            return False
        return is_near_duplicate(exercise.get('title', ''), existing,
                                 self.params['dedup_threshold'])
