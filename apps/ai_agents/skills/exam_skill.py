"""ExamSkill — exam question generation (two-phase, code questions validated).

Pipeline: planner asks for a question TYPE distribution → worker generates
each question individually (short prompts, reasoning-model safe) → code
questions are sandbox-validated → near-duplicate questions are dropped →
returns the question list. Persistence (as drafts) stays with the caller.

User feedback 2026-09-17: per-question requests were generated with NO
awareness of each other, so the model kept repeating the same canonical
question 5-6 times. Two fixes: (1) every per-question prompt now lists the
questions already generated (negative examples); (2) a post-generation
similarity filter drops near-duplicates regardless of model behavior.
"""

import logging

from ..harness import HarnessCore
from ..skill_config import skill_params
from .base import Skill
from .text_similarity import is_near_duplicate, normalize_text

logger = logging.getLogger(__name__)

_QUESTION_SYSTEM = 'You are an expert examiner. Return JSON only.'


def _plan_prompt(topic, difficulty, count, knowledge_points=None) -> str:
    # NOTE: f-string, not str.format — the JSON braces would clash with
    # format placeholders (KeyError: '"types"').
    prompt = (
        f"Plan a {difficulty} exam on '{topic}' with {count} questions. "
        f"Return JSON ONLY: "
        f'{{"types": ["multiple_choice", "code", "true_false", "essay", ...]}} '
        f"Exactly {count} entries. Mix: mostly multiple_choice/true_false, "
        f"at least one code and one essay. Order: easy first.")
    if knowledge_points:
        prompt += (
            "\n\nThe exam MUST cover these knowledge points, one per question, "
            "never repeating a knowledge point until all are covered: "
            + '; '.join(kp['title'] for kp in knowledge_points))
    return prompt


_TYPE_CONTRACTS = {
    'multiple_choice': (
        '{"type": "multiple_choice", "text": "...", "points": 5, '
        '"options": {"A": "...", "B": "...", "C": "...", "D": "..."}, '
        '"correct_answer": "A", "explanation": "..."}\n'
        'correct_answer MUST be one of the option keys; the answer must be unambiguous.'),
    'true_false': (
        '{"type": "true_false", "text": "...", "points": 2, '
        '"correct_answer": true, "explanation": "..."}'),
    'code': (
        '{"type": "code", "text": "Write a function ...", "points": 10, '
        '"starter_code": "def f():\\n    pass", '
        '"solution_code": "def f():\\n    ...", '
        '"test_cases": [{"input": "f(1, 2)", "expected": 3, "is_hidden": false}], '
        '"explanation": "..."}\n'
        'test_cases are FUNCTION-BASED; solution_code must pass ALL of them.'),
    'essay': (
        '{"type": "essay", "text": "Explain ...", "points": 5, '
        '"word_limit": 200, "rubric": "...", "sample_answer": "..."}'),
}


def _normalize(text: str) -> str:
    """Lowercased alphanumeric tokens — similarity input (shared util)."""
    return normalize_text(text)


def _is_duplicate(candidate: dict, existing: list, threshold: float) -> bool:
    """True when the candidate's text is a near-duplicate of an accepted one."""
    return is_near_duplicate(candidate.get('text', ''), existing, threshold)


def _already_generated_context(existing: list, limit: int = 10) -> str:
    """Negative-example list for the per-question prompt."""
    if not existing:
        return ''
    lines = []
    for question in existing[-limit:]:
        lines.append(f"- {question.get('text', '')[:80]}")
    return ('\n\nQuestions ALREADY generated for this exam (MUST NOT repeat '
            'or rephrase them):\n' + '\n'.join(lines))


class ExamSkill(Skill):
    name = 'exam_generation'
    description = 'AI 生成考题：题型分布(planner) → 逐题(worker) → 代码题沙箱验证 → 去重'

    def __init__(self):
        self.params = skill_params(self.name)

    def run(self, topic, difficulty='intermediate', count=10,
            knowledge_points=None, bank_material=None,
            question_specs=None) -> dict:
        """``bank_material`` (v4 Phase 3): {kp_id: candidate_text} — bank
        questions fetched by the CALLER (skills stay DB-free) and injected
        into each per-KP prompt as grounding material.

        ``question_specs`` (user request 2026-12-02): explicit type/points
        plan — [{'type': 'multiple_choice', 'count': 8, 'points': 4}, ...].
        When provided, the planner is SKIPPED and questions are generated
        exactly per spec with server-forced points. Empty/zero-count specs
        keep the planner flow (auto distribution)."""
        params = self.params
        count = max(1, min(count, params['max_questions']))
        knowledge_points = knowledge_points or []
        bank_material = bank_material or {}

        # Normalize the spec list: valid types, count>=1, points>=1.
        specs = []
        if question_specs:
            for spec in question_specs:
                if not isinstance(spec, dict):
                    continue
                q_type = spec.get('type')
                if q_type not in _TYPE_CONTRACTS:
                    continue
                try:
                    spec_count = int(spec.get('count', 0))
                    spec_points = int(spec.get('points', 0))
                except (TypeError, ValueError):
                    continue
                if spec_count >= 1 and 1 <= spec_points <= 100:
                    specs.append({'type': q_type, 'count': spec_count,
                                  'points': spec_points})

        if specs:
            # ---- Spec mode: expand the explicit plan into the type list ----
            spec_mode = True
            types = []
            points_by_index = []
            for spec in specs:
                types.extend([spec['type']] * spec['count'])
                points_by_index.extend([spec['points']] * spec['count'])
        else:
            spec_mode = False
            # ---- Phase 1 (planner): question type distribution ----
            try:
                plan = HarnessCore.call(
                    _plan_prompt(topic, difficulty, count, knowledge_points),
                    role='planner', system_prompt=_QUESTION_SYSTEM,
                    temperature=params['plan_temperature'],
                    max_tokens=params['plan_max_tokens'], json_mode=True)
                types = plan.get('types', []) if isinstance(plan, dict) else []
            except Exception as e:
                logger.warning('type planning failed (%s) — using default mix', e)
                types = ['multiple_choice'] * max(1, count - 2) + ['code', 'essay']
            points_by_index = []
        types = [t for t in types[:count] if t in _TYPE_CONTRACTS]
        if not spec_mode and len(types) < count:
            # 规划模型偶发被输出预算截断，返回的题型数组短于要求——
            # 用户反馈「只能生成 10 道题」：用默认配比补齐，绝不静默少出题。
            # 规范模式不补齐：教师显式配置的题型/数量必须严格遵循。
            logger.warning('planner returned %d/%d types — topping up with '
                           'the default mix', len(types), count)
            fallback = (['multiple_choice'] * max(1, count - 2)
                        + ['code', 'essay'])
            types = types + fallback[len(types):]

        # ---- Phase 2 (worker): one short request per question ----
        # Knowledge-point-driven distribution: questions cycle through the
        # KPs distinct-first (index % len), so no two questions share a KP
        # until every KP is covered — duplicates are impossible by design.
        questions = []
        duplicates_skipped = 0
        validated_code = 0
        code_total = 0
        for index, q_type in enumerate(types):
            knowledge_point = (knowledge_points[index % len(knowledge_points)]
                               if knowledge_points else None)
            material = ''
            if knowledge_point:
                material = bank_material.get(knowledge_point.get('id'), '')
            # Spec mode: server-forced points per question (parallel list)
            spec_points = (points_by_index[index] if points_by_index
                           and index < len(points_by_index) else None)
            question = self._generate_question(topic, difficulty, q_type, index,
                                               questions,
                                               knowledge_point=knowledge_point,
                                               bank_material=material,
                                               points=spec_points)
            if not question:
                continue
            if spec_points is not None:
                question['points'] = spec_points
            if knowledge_point:
                question['_knowledge_point_id'] = knowledge_point.get('id')
            if params['dedup_enabled'] and _is_duplicate(
                    question, questions, params['dedup_threshold']):
                logger.warning('question %d dropped as near-duplicate: %s',
                               index, question.get('text', '')[:60])
                duplicates_skipped += 1
                continue
            if q_type == 'code':
                code_total += 1
                ok, message = self._validate_code(question)
                question['_validated'] = ok
                question['_validation_message'] = message
                if ok:
                    validated_code += 1
            questions.append(question)

        return {
            'questions': questions,
            'duplicates_skipped': duplicates_skipped,
            'code_validated': f'{validated_code}/{code_total}',
            'all_code_valid': validated_code == code_total,
        }

    def validate(self, payload: dict) -> tuple[bool, str]:
        code_questions = [q for q in payload.get('questions', [])
                          if q.get('type') == 'code']
        for question in code_questions:
            ok, message = self._validate_code(question)
            if not ok:
                return False, f'代码题验证失败: {message}'
        return True, ''

    def _generate_question(self, topic, difficulty, q_type, index,
                           existing, knowledge_point=None, bank_material='',
                           points=None):
        prompt = (
            f'Exam topic: {topic}（{difficulty}）. Create ONE {q_type} question '
            f'(#{index + 1}). Return JSON ONLY:\n{_TYPE_CONTRACTS[q_type]}')
        if points is not None:
            prompt += (
                f'\nThis question MUST be worth exactly {points} points — '
                f'set the "points" field to {points}.')
        if knowledge_point:
            prompt += (
                f'\nTarget knowledge point (the question MUST test exactly '
                f'this): {knowledge_point["title"]}'
                f' — {knowledge_point.get("description", "")}')
        if bank_material:
            prompt += (
                f'\n\nReference questions from the course question bank '
                f'(ground your question in these — reuse their STYLE and '
                f'coverage, but do NOT copy them verbatim):\n{bank_material}')
        prompt += _already_generated_context(existing)

        # 代码题/简答题的 JSON 体积远大于选择/判断（solution_code + test_cases
        # 或 rubric + sample_answer）；worker 默认 max_tokens=1200 会被输出
        # 预算截断 → harness 拿不到文本 → 之前直接返回 {} 静默丢题。
        # 2026-12-17 实测：要求 5 编程题只出 1 题，其余 4 题静默消失。
        max_tokens = self.params['max_tokens']
        if q_type == 'code':
            max_tokens = max(max_tokens, self.params.get('code_max_tokens', 8000))
        elif q_type == 'essay':
            max_tokens = max(max_tokens, self.params.get('essay_max_tokens', 1600))

        # 调用失败（空响应/JSON 截断）重试一次再放弃——绝不能静默少题：
        # 规范模式下教师显式配置的数量必须满足。
        attempts = max(1, int(self.params.get('worker_max_attempts', 2)))
        for attempt in range(attempts):
            try:
                result = HarnessCore.call(
                    prompt, role='worker', system_prompt=_QUESTION_SYSTEM,
                    temperature=self.params['temperature'],
                    max_tokens=max_tokens, json_mode=True)
            except Exception as e:
                logger.warning('question %d (%s) failed (attempt %d/%d): %s',
                               index, q_type, attempt + 1, attempts, e)
                continue
            if isinstance(result, list):
                result = result[0] if result else {}
            if isinstance(result, dict) and result:
                return result
            logger.warning('question %d (%s) returned empty (attempt %d/%d)',
                           index, q_type, attempt + 1, attempts)
        return {}

    def _validate_code(self, question) -> tuple[bool, str]:
        if not self.params['validate_code']:
            return True, '跳过沙箱验证（skill 参数）'
        from ..training_agent import validate_exercise
        ok, message, _detail = validate_exercise(
            question.get('solution_code', ''),
            question.get('test_cases', []))
        return ok, message
