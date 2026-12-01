"""QuestionGradeSkill — AI quality review of exam questions (plan v3 1.4).

The grader role finally guards generated content: checks wording ambiguity,
answer uniqueness, and difficulty-label reasonableness, and returns a score
+ verdict (优/良/需修改) with concrete issues/suggestions. Never raises —
a model failure yields a neutral "needs_review" result instead of an error.
"""

import logging

from ..harness import HarnessCore
from ..skill_config import skill_params
from .base import Skill

logger = logging.getLogger(__name__)

_SYSTEM = 'You are a rigorous exam-quality reviewer. Return JSON only.'

_CONTRACT = (
    '{"score": 78, "verdict": "优|良|需修改", '
    '"issues": ["问题1", "问题2"], "suggestions": ["建议1", "建议2"]}')

_VERDICTS = ('优', '良', '需修改')


class QuestionGradeSkill(Skill):
    name = 'question_quality'
    description = 'AI 题目质量评估（grader 角色）：检查表述歧义/答案唯一性/难度标注，输出分数与修改建议'

    def __init__(self):
        self.params = skill_params(self.name)

    def run(self, question: dict) -> dict:
        """``question`` = ``question_ai.question_to_dict`` payload →
        {'score': int, 'verdict': str, 'issues': [...], 'suggestions': [...]}."""
        return self.grade(question)

    def grade(self, question: dict) -> dict:
        """Grade one question. Never raises."""
        params = self.params
        try:
            import json as _json
            payload = _json.dumps(question, ensure_ascii=False, indent=1)
        except (TypeError, ValueError):
            payload = str(question)

        prompt = (
            f'请评估下面这道考试题的质量（表述是否歧义、答案是否唯一、难度标注'
            f'是否合理、分值与难度是否匹配）。\n\n'
            f'{payload}\n\n'
            f'评分规则：90+ 可直接使用；70-89 可小幅修改后使用；<70 建议修改。'
            f'verdict 对应：优（≥90）/ 良（70-89）/ 需修改（<70）。\n\n'
            f'Return JSON ONLY:\n{_CONTRACT}')

        neutral = {'score': None, 'verdict': '', 'issues': [], 'suggestions': []}
        try:
            result = HarnessCore.call(
                prompt, role='grader', system_prompt=_SYSTEM,
                temperature=params['temperature'],
                max_tokens=params['max_tokens'], json_mode=True)
        except Exception as e:
            logger.warning('question grading failed: %s', e)
            return neutral
        if not isinstance(result, dict):
            return neutral

        score = None
        try:
            score = int(result.get('score'))
        except (TypeError, ValueError):
            pass
        verdict = str(result.get('verdict', '')).strip()
        if verdict not in _VERDICTS:
            verdict = ''
        issues = [str(i).strip() for i in result.get('issues', [])
                  if isinstance(i, str) and i.strip()][:5]
        suggestions = [str(s).strip() for s in result.get('suggestions', [])
                       if isinstance(s, str) and s.strip()][:5]
        return {'score': score, 'verdict': verdict,
                'issues': issues, 'suggestions': suggestions}
