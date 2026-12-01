"""Per-knowledge-point score analysis for one exam attempt (plan v3 4.1).

Pure query layer — maps a submitted attempt's graded answers onto the
knowledge points bound to its questions, so both the student results page
and the instructor review console can show WHICH knowledge points scored
low, not just per-question scores.

Scoring rule: an answer counts when its correctness is known
(``is_correct`` not None — ungraded essays stay "pending" and are excluded
from the ratio). Score = correct / graded, worst-first ordering.
"""

from collections import defaultdict

STATE_WEAK = '需加强'
STATE_OK = '良好'
STATE_SOLID = '扎实'


def exam_kp_analysis(student_exam) -> dict:
    """Return:
        {
          'rows': [{'kp': KP, 'correct': int, 'graded': int, 'pending': int,
                    'score': int|None, 'state': str, 'state_badge': str}],
          'unbound': {'graded': int, 'correct': int, 'pending': int},
        }
    ``rows`` excludes the unbound pseudo-group (kept separate so the
    template can label it honestly)."""
    from apps.examination.models import ExamAnswer

    answers = (ExamAnswer.objects
               .filter(student_exam=student_exam)
               .select_related('question')
               .prefetch_related('question__knowledge_points'))

    by_kp = defaultdict(lambda: {'correct': 0, 'graded': 0, 'pending': 0})
    unbound = {'correct': 0, 'graded': 0, 'pending': 0}

    for ans in answers:
        kps = list(ans.question.knowledge_points.all())
        bucket = by_kp if kps else None
        if bucket is None:
            if ans.is_correct is None:
                unbound['pending'] += 1
            else:
                unbound['graded'] += 1
                unbound['correct'] += int(ans.is_correct)
            continue
        for kp in kps:
            row = by_kp[kp.id]
            row['kp'] = kp
            if ans.is_correct is None:
                row['pending'] += 1
            else:
                row['graded'] += 1
                row['correct'] += int(ans.is_correct)

    rows = []
    for row in by_kp.values():
        graded = row['graded']
        score = round(row['correct'] * 100 / graded) if graded else None
        if score is None:
            state, badge = '待评分', 'bg-secondary'
        elif score < 60:
            state, badge = STATE_WEAK, 'bg-danger'
        elif score < 85:
            state, badge = STATE_OK, 'bg-warning text-dark'
        else:
            state, badge = STATE_SOLID, 'bg-success'
        rows.append({
            'kp': row['kp'],
            'correct': row['correct'],
            'graded': graded,
            'pending': row['pending'],
            'score': score,
            'state': state,
            'state_badge': badge,
        })
    # worst-first — the instructor/student sees weaknesses at the top
    rows.sort(key=lambda r: (r['score'] is None, r['score'] or 0))
    return {'rows': rows, 'unbound': unbound}
