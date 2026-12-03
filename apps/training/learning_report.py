"""Student learning report (申报书 P0·B1): one course's 学情报告 —
mastery distribution, wrong-question stats, submission & exam overview,
weak-point diagnosis with concrete correction suggestions.

Pure query layer over the existing signals (mastery / wrong book /
submissions / exam attempts). Deterministic rule-based suggestion copy —
works without any API key.
"""

from collections import Counter


def _suggestion_text(kp, action, wrong_count) -> str:
    """Correction suggestion copy for a weak knowledge point."""
    if action is None:
        return (f'「{kp.title}」目前缺少配套练习与课程单元——'
                f'请向教师反馈，教师可在课程管理页为该知识点出题。')
    if action['kind'] == 'redo':
        return (f'「{kp.title}」有 {wrong_count} 道错题待攻克——'
                f'建议先重做错题，再复习对应课程单元。')
    if action['kind'] == 'practice':
        return f'「{kp.title}」建议通过配套练习巩固（点击「去练习」）。'
    return f'「{kp.title}」建议复习对应课程单元（点击「去学习」）。'


def course_report(student, course) -> dict:
    """Aggregated report for one course. Returns a plain dict for the
    template; empty-ish but well-formed when the student has no signals."""
    from apps.examination.models import StudentExam
    from apps.training.mastery import kp_mastery
    from apps.training.models import Submission
    from apps.training.recommender import (
        _action_for, _chapter_lesson_map, _failed_exercise_ids,
    )
    from apps.training.wrong_book import wrong_book

    mastery = kp_mastery(student, course)
    state_counts = Counter(r['state'] for r in mastery)
    total_kps = len(mastery)
    mastered_ratio = (round(state_counts['已掌握'] * 100 / total_kps)
                      if total_kps else 0)

    # Submission overview (course-scoped exercises)
    submissions = Submission.objects.filter(
        student=student, exercise__course=course)
    submission_stats = {
        'total': submissions.count(),
        'passed': submissions.filter(status='passed').count(),
        'pass_rate': None,
        'recent': list(submissions.select_related('exercise')
                       .order_by('-submitted_at')[:8]),
    }
    if submission_stats['total']:
        submission_stats['pass_rate'] = round(
            submission_stats['passed'] * 100 / submission_stats['total'])

    # Wrong-question stats for this course
    book = wrong_book(student)
    course_wrong = [
        item
        for group in book['groups']
        if group['course'] is not None and group['course'].id == course.id
        for kp_group in group['kp_groups']
        for item in kp_group['items']
    ]
    wrong_stats = {'active': len(course_wrong),
                   'archived': len(book['archived'])}

    # Exam overview (course exams, submitted attempts, latest first)
    attempts = list(StudentExam.objects.filter(
        student=student, exam__course=course, is_submitted=True
    ).select_related('exam').order_by('-end_time')[:5])
    exam_stats = {
        'taken': StudentExam.objects.filter(
            student=student, exam__course=course,
            is_submitted=True).count(),
        'passed': sum(1 for a in attempts if a.is_passing()),
        'recent': attempts,
    }

    # Weak-point diagnosis: 学习中 sorted by score asc (top 5), each with
    # a concrete action + correction suggestion.
    failed_ids = _failed_exercise_ids(student)
    lesson_map = _chapter_lesson_map(course)
    from apps.training.models import Exercise
    kps_with_exercises = {}
    for exercise in Exercise.objects.filter(
            knowledge_points__in=[r['kp'].id for r in mastery]).distinct():
        for kp in exercise.knowledge_points.all():
            kps_with_exercises.setdefault(kp.id, []).append(exercise)

    weak = []
    for row in sorted(
            [r for r in mastery if r['state'] == '学习中'],
            key=lambda r: r['score'] or 0):
        kp = row['kp']
        action = _action_for(kp, failed_ids, lesson_map, kps_with_exercises)
        wrong_count = len([item for item in course_wrong
                           if kp in item['kps']])
        weak.append({
            'kp': kp,
            'score': row['score'],
            'action': action,
            'suggestion': _suggestion_text(kp, action, wrong_count),
        })
        if len(weak) >= 5:
            break

    return {
        'course': course,
        'total_kps': total_kps,
        'state_counts': dict(state_counts),
        'mastered_ratio': mastered_ratio,
        'mastery': mastery,
        'submission_stats': submission_stats,
        'wrong_stats': wrong_stats,
        'exam_stats': exam_stats,
        'weak': weak,
    }
