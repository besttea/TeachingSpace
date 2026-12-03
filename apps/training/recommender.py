"""Adaptive learning recommendations (申报书 P0·A1): the platform tells the
student WHAT to learn next — knowledge points whose prerequisites are all
mastered, that the student has NOT mastered yet, and that have a concrete
action (redo a failed exercise / practice / review the lesson). Ranked
weakest first.

Pure query layer (mirrors mastery.py). Deterministic rule-based text —
no AI dependency (the suggestion copy is fully testable and works without
any API key; AI polish is a possible later layer).
"""


def _failed_exercise_ids(student) -> set:
    """Exercise ids whose LATEST submission failed (same rule as the
    wrong book)."""
    from apps.training.wrong_book import wrong_exercises
    return {int(item['key'][3:]) for item in wrong_exercises(student)}


def _chapter_lesson_map(course) -> dict:
    """chapter_id → first published lesson (review target, same rule as
    the wrong-book T46 review link)."""
    from apps.learning.models import Lesson
    result = {}
    for lesson in (Lesson.objects
                   .filter(chapter__course=course, status='published')
                   .order_by('chapter_id', 'order')):
        result.setdefault(lesson.chapter_id, lesson)
    return result


def _action_for(kp, failed_ids, lesson_map, exercises_by_kp) -> dict:
    """One concrete action for a knowledge point (or None when the KP has
    no actionable resource — the student can only report it)."""
    from django.urls import reverse

    exercises = exercises_by_kp.get(kp.id, [])
    failed = [e for e in exercises if e.id in failed_ids]
    if failed:
        exercise = failed[0]
        return {'kind': 'redo', 'label': '重做错题',
                'url': reverse('training:exercise-detail',
                               args=[exercise.slug])}
    if exercises:
        return {'kind': 'practice', 'label': '去练习',
                'url': reverse('training:exercise-detail',
                               args=[exercises[0].slug])}
    lesson = lesson_map.get(kp.chapter_id)
    if lesson is not None:
        return {'kind': 'learn', 'label': '去学习',
                'url': reverse('learning:lesson-detail', args=[lesson.id])}
    return None


def learning_suggestions(student, course=None, limit=3) -> list:
    """Recommendation rows for the student (course=None → all active
    enrollments). Each row: {kp, course, state, score, action}.

    Rules: prerequisites all mastered; not yet mastered; an actionable
    resource exists. Ranked weakest first (学习中 before 未开始, lower
    score first)."""
    from apps.learning.models import Enrollment
    from apps.training.mastery import kp_mastery
    from apps.training.models import Exercise

    if course is not None:
        courses = [course]
    else:
        courses = [e.course for e in Enrollment.objects.filter(
            student=student, is_active=True).select_related('course')]

    failed_ids = _failed_exercise_ids(student)
    rows = []
    for course_obj in courses:
        mastery = {r['kp'].id: r for r in kp_mastery(student, course_obj)}
        if not mastery:
            continue
        lesson_map = _chapter_lesson_map(course_obj)
        kps = (course_obj.knowledge_points
               .select_related('chapter')
               .prefetch_related('prerequisites')
               .order_by('order', 'id'))
        exercises_by_kp = {}
        for exercise in Exercise.objects.filter(
                knowledge_points__in=[kp.id for kp in kps]).distinct():
            for kp in exercise.knowledge_points.all():
                exercises_by_kp.setdefault(kp.id, []).append(exercise)

        for kp in kps:
            row = mastery.get(kp.id, {'state': '未开始', 'score': None})
            if row['state'] == '已掌握':
                continue
            if any(mastery.get(p.id, {}).get('state') != '已掌握'
                   for p in kp.prerequisites.all()):
                continue  # 前置未满足
            action = _action_for(kp, failed_ids, lesson_map, exercises_by_kp)
            if action is None:
                continue
            rows.append({'kp': kp, 'course': course_obj,
                         'state': row['state'], 'score': row.get('score'),
                         'action': action})

    rows.sort(key=lambda r: (r['state'] == '未开始',
                             r['score'] if r['score'] is not None else 100))
    return rows[:limit]
