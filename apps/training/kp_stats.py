"""知识点级学习行为统计（用户需求 2026-12-03）：点开次数 / 学习时长 /
训练次数 / 训练成果，落库持久化并展示在知识点上。

三个记录点（全部 F() 原子累加，零读改竞争）：
- ``record_open``：学生打开课程单元（其章节下每个知识点 +1 次点开）
- ``record_study_time``：学习心跳，时长按章节知识点数均摊（余数给第一个）
- ``record_practice``：练习判分完成（训练次数 +1，通过时训练成果 +1）
"""

from django.db.models import F
from django.utils import timezone


def _upsert_rows(student, kp_ids):
    """Ensure stat rows exist for (student, kp) pairs; returns the pairs."""
    from .models import KnowledgePointStats

    existing = set(KnowledgePointStats.objects.filter(
        student=student, knowledge_point_id__in=kp_ids
    ).values_list('knowledge_point_id', flat=True))
    missing = [kp_id for kp_id in set(kp_ids) if kp_id not in existing]
    KnowledgePointStats.objects.bulk_create([
        KnowledgePointStats(student=student, knowledge_point_id=kp_id)
        for kp_id in missing
    ], ignore_conflicts=True)
    return kp_ids


def record_open(student, kp_ids) -> None:
    """点开次数 +1（打开课程单元时调用；无知识点则无操作）。"""
    if not kp_ids:
        return
    from .models import KnowledgePointStats

    kp_ids = _upsert_rows(student, kp_ids)
    KnowledgePointStats.objects.filter(
        student=student, knowledge_point_id__in=kp_ids
    ).update(open_count=F('open_count') + 1,
             last_activity_at=timezone.now())


def record_study_time(student, kp_ids, seconds) -> None:
    """学习时长按章节知识点数均摊累加（心跳时调用）。"""
    if not kp_ids or seconds <= 0:
        return
    from .models import KnowledgePointStats

    kp_ids = _upsert_rows(student, kp_ids)
    share, remainder = divmod(int(seconds), len(kp_ids))
    for index, kp_id in enumerate(kp_ids):
        KnowledgePointStats.objects.filter(
            student=student, knowledge_point_id=kp_id
        ).update(total_study_seconds=F('total_study_seconds') + share,
                 last_activity_at=timezone.now())
    if remainder:
        KnowledgePointStats.objects.filter(
            student=student, knowledge_point_id=kp_ids[0]
        ).update(total_study_seconds=F('total_study_seconds') + remainder)


def record_practice(student, kp_ids, passed: bool) -> None:
    """训练次数 +1；通过时训练成果 +1（练习判分完成后调用）。"""
    if not kp_ids:
        return
    from .models import KnowledgePointStats

    kp_ids = _upsert_rows(student, kp_ids)
    updates = {'practice_count': F('practice_count') + 1,
               'last_activity_at': timezone.now()}
    if passed:
        updates['practice_passed'] = F('practice_passed') + 1
    KnowledgePointStats.objects.filter(
        student=student, knowledge_point_id__in=kp_ids
    ).update(**updates)


def stats_map(student, kp_ids) -> dict:
    """{kp_id: {open_count, total_study_seconds, practice_count,
    practice_passed}}——只含已存在的行，未产生记录的知识点不出现。"""
    from .models import KnowledgePointStats

    rows = KnowledgePointStats.objects.filter(
        student=student, knowledge_point_id__in=kp_ids)
    return {
        row.knowledge_point_id: {
            'open_count': row.open_count,
            'total_study_seconds': row.total_study_seconds,
            'practice_count': row.practice_count,
            'practice_passed': row.practice_passed,
        }
        for row in rows
    }
