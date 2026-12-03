"""Classroom learning dashboard (申报书 P0·B2): per-course 班级学情 —
student × knowledge-point mastery matrix, per-student mastered ratio and
a warning list for the instructor (teaching-decision support).

Pure query layer; instructor-facing (computed only for course managers).
"""

WARN_RATIO = 30  # 掌握率低于 30% 进入预警名单


def class_mastery(course, max_kps: int = 12) -> dict:
    """{kps: [KnowledgePoint], rows: [{student, states {kp_id: state},
    mastered, total, ratio, warned}], warned: [rows]}"""
    from apps.learning.models import Enrollment
    from apps.training.mastery import kp_mastery

    kps = list(course.knowledge_points.order_by('order', 'id')[:max_kps])
    students = [e.student for e in Enrollment.objects.filter(
        course=course, is_active=True).select_related('student')]

    rows = []
    for student in students:
        mastery = {r['kp'].id: r['state'] for r in kp_mastery(student, course)}
        states = {kp.id: mastery.get(kp.id, '未开始') for kp in kps}
        mastered = sum(1 for state in states.values() if state == '已掌握')
        ratio = round(mastered * 100 / len(kps)) if kps else 0
        rows.append({
            'student': student,
            'states': states,
            'mastered': mastered,
            'total': len(kps),
            'ratio': ratio,
            'warned': ratio < WARN_RATIO,
        })
    rows.sort(key=lambda r: (r['ratio'], r['student'].username))
    return {
        'kps': kps,
        'rows': rows,
        'warned': [r for r in rows if r['warned']],
    }
