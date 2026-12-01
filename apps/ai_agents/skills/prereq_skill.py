"""PrereqSkill — suggest prerequisite pairs among a course's knowledge
points (plan v3 1.3). The instructor reviews each suggestion and applies
it manually — this skill only PROPOSES, it never writes the M2M.

One planner-role call per course. Defensive parsing: invalid ids, self
pairs and duplicates are dropped silently; a broken model response yields
an empty pair list, never an exception.
"""

import logging

from ..harness import HarnessCore
from ..skill_config import skill_params
from .base import Skill

logger = logging.getLogger(__name__)

_SYSTEM = 'You are an expert curriculum designer. Return JSON only.'

_CONTRACT = (
    '{"pairs": [{"after": 3, "before": 1}]}'
    '  // after=需要先修的学习点编号；before=其先修知识点编号')


class PrereqSkill(Skill):
    name = 'prereq_suggestion'
    description = 'AI 建议知识点前置关系：输出 (知识点, 先修知识点) 对，教师人工确认后应用'

    def __init__(self):
        self.params = skill_params(self.name)

    def run(self, kps: list) -> dict:
        """``kps``: [{id, title, description, chapter_title}] →
        {'pairs': [[after_id, before_id], ...]} (validated, deduped)."""
        pairs = self.suggest(kps)
        return {'pairs': pairs, 'pair_count': len(pairs)}

    def suggest(self, kps: list) -> list:
        """Propose prerequisite pairs. Never raises."""
        params = self.params
        valid_ids = {int(kp['id']) for kp in kps if isinstance(kp.get('id'), (int, float))}
        if len(valid_ids) < params['min_kps']:
            return []

        lines = []
        for kp in kps:
            if not isinstance(kp, dict):
                continue
            try:
                kp_id = int(kp.get('id'))
            except (TypeError, ValueError):
                continue
            chapter = kp.get('chapter_title') or ''
            description = (kp.get('description') or '').strip()[:120]
            lines.append(
                f'#{kp_id} 「{kp.get("title", "")}」'
                f'（{"章节 " + chapter if chapter else "无章节"}；'
                f'{description or "无描述"}）')
        numbered = '\n'.join(lines)

        prompt = (
            f'以下是一门课程的知识点清单（编号 #id）。请分析它们之间的先后依赖'
            f'关系，指出哪些知识点必须先于另一些学习（如「变量」先于「循环」）。\n\n'
            f'{numbered}\n\n'
            f'要求：只输出学习顺序明确成立的依赖对（不超过 {params["max_pairs"]} 对）；'
            f'不输出并列/无关的点；before 必须是 after 的直接先修。\n\n'
            f'Return JSON ONLY:\n{_CONTRACT}')

        try:
            result = HarnessCore.call(
                prompt, role='planner', system_prompt=_SYSTEM,
                temperature=params['temperature'],
                max_tokens=params['max_tokens'], json_mode=True)
        except Exception as e:
            logger.warning('prereq suggestion failed: %s', e)
            return []
        if not isinstance(result, dict):
            return []
        raw_pairs = result.get('pairs', [])
        if not isinstance(raw_pairs, list):
            return []

        pairs = []
        seen = set()
        for pair in raw_pairs:
            if not isinstance(pair, dict):
                continue
            try:
                after = int(pair.get('after'))
                before = int(pair.get('before'))
            except (TypeError, ValueError):
                continue
            if after not in valid_ids or before not in valid_ids:
                continue
            if after == before:
                continue
            key = (after, before)
            if key in seen or (before, after) in seen:
                continue
            seen.add(key)
            pairs.append([after, before])
            if len(pairs) >= params['max_pairs']:
                break
        return pairs
