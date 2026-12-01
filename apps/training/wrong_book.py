"""Wrong-question book (plan v3 2.3): collects a student's failed exercise
submissions and wrong exam answers, grouped by course → knowledge point.

Pure query layer — no new models. Archive state (标记已掌握) lives in
``User.preferences['wrong_book_archived']`` as a list of keys ('ex:<id>' /
'ans:<id>'), so toggling needs no migration and stays per-user.

Collection rules (mirroring mastery.py):
- exercises: the LATEST submission per exercise counts; a later passed
  attempt clears the entry (失败后再做对 = 已解决，不再算错题)
- exams: submitted attempts only, answers with is_correct=False (未评分的
  简答题 is_correct=None 不收集——无法判定对错)
"""

from collections import OrderedDict

ARCHIVE_KEY = 'wrong_book_archived'


def archived_keys(user) -> set:
    prefs = getattr(user, 'preferences', None) or {}
    return set(prefs.get(ARCHIVE_KEY, []) or [])


def set_archived(user, key: str, archived: bool):
    """Toggle one 'ex:<id>'/'ans:<id>' key in the user's archive set."""
    keys = archived_keys(user)
    if archived:
        keys.add(key)
    else:
        keys.discard(key)
    prefs = dict(getattr(user, 'preferences', None) or {})
    prefs[ARCHIVE_KEY] = sorted(keys)
    user.preferences = prefs
    user.save(update_fields=['preferences'])


def wrong_exercises(student) -> list:
    """Failed-latest submissions, newest first, each with its KPs."""
    from apps.training.models import Exercise, Submission

    subs = (Submission.objects.filter(student=student)
            .select_related('exercise__course')
            .order_by('exercise_id', '-submitted_at', '-id'))
    latest = {}
    for sub in subs:
        latest.setdefault(sub.exercise_id, sub)
    wrong = [sub for sub in latest.values() if sub.status != 'passed']

    kp_map = {}
    if wrong:
        exercises = (Exercise.objects
                     .filter(id__in=[s.exercise_id for s in wrong])
                     .prefetch_related('knowledge_points'))
        kp_map = {e.id: list(e.knowledge_points.all()) for e in exercises}

    return [
        {
            'key': f'ex:{sub.exercise_id}',
            'kind': 'exercise',
            'exercise': sub.exercise,
            'submission': sub,
            'kps': kp_map.get(sub.exercise_id, []),
            'when': sub.submitted_at,
        }
        for sub in sorted(wrong, key=lambda s: s.submitted_at, reverse=True)
    ]


def wrong_exam_answers(student) -> list:
    """Wrong (is_correct=False) answers in submitted attempts, newest first."""
    from apps.examination.models import ExamAnswer

    rows = (ExamAnswer.objects
            .filter(student_exam__student=student,
                    student_exam__is_submitted=True,
                    is_correct=False)
            .select_related('student_exam__exam', 'question')
            .prefetch_related('question__knowledge_points')
            .order_by('-student_exam__end_time', '-id'))
    return [
        {
            'key': f'ans:{ans.id}',
            'kind': 'exam',
            'answer': ans,
            'question': ans.question,
            'exam': ans.student_exam.exam,
            'attempt_id': ans.student_exam_id,
            'kps': list(ans.question.knowledge_points.all()),
            'when': ans.student_exam.end_time or ans.student_exam.start_time,
        }
        for ans in rows
    ]


def _item_course(item) -> object:
    """The course an item belongs to (exercise.course, exam.course, first
    KP's course, else None)."""
    if item['kind'] == 'exercise':
        return item['exercise'].course
    course = getattr(item['exam'], 'course', None)
    if course is not None:
        return course
    if item['kps']:
        return item['kps'][0].course
    return None


def _review_links(items) -> dict:
    """key → (url, label) for the course lesson to review, resolved through
    the item's knowledge points (KP → chapter → first published lesson).
    Fallback: no link when the KP chain has no chapter or published lesson."""
    from django.urls import reverse
    from apps.learning.models import KnowledgePoint, Lesson

    kp_ids = {kp.id for item in items for kp in item['kps']}
    if not kp_ids:
        return {}

    kps = KnowledgePoint.objects.filter(id__in=kp_ids).select_related('chapter')
    chapter_ids = {kp.chapter_id for kp in kps if kp.chapter_id}
    lessons = {}
    if chapter_ids:
        for lesson in (Lesson.objects
                       .filter(chapter_id__in=chapter_ids, status='published')
                       .order_by('chapter_id', 'order')):
            lessons.setdefault(lesson.chapter_id, lesson)
    kp_lesson = {kp.id: lessons.get(kp.chapter_id)
                 for kp in kps if kp.chapter_id}

    links = {}
    for item in items:
        for kp in item['kps']:
            lesson = kp_lesson.get(kp.id)
            if lesson is not None:
                links[item['key']] = (
                    reverse('learning:lesson-detail', args=[lesson.id]),
                    f'复习「{lesson.title}」')
                break
    return links


def wrong_book(student):
    """Grouped wrong-book view model::

        {
          'groups': [{'course': Course|None,
                      'kp_groups': [{'kp': KP|None, 'items': [...]}, ...]}],
          'archived': [...],   # flat list of archived items
        }

    Active items are grouped by course (None course → 独立练习 group), then
    by knowledge point (no KP → 未绑定知识点 group); archived items are a
    flat newest-first list shown collapsed on the page. Every item carries
    a ``review_link`` (T46) — the course lesson to review via its KP's
    chapter, when resolvable.
    """
    all_items = wrong_exercises(student) + wrong_exam_answers(student)
    archived = archived_keys(student)
    active = [item for item in all_items if item['key'] not in archived]
    done = [item for item in all_items if item['key'] in archived]

    review = _review_links(active + done)
    for item in active + done:
        item['review_link'] = review.get(item['key'])

    course_map = OrderedDict()
    for item in active:
        course = _item_course(item)
        key = course.id if course is not None else None
        if key not in course_map:
            course_map[key] = {'course': course, 'kp_groups': OrderedDict()}
        kp_map = course_map[key]['kp_groups']
        for kp in item['kps']:
            kp_map.setdefault(kp.id, {'kp': kp, 'items': []})['items'].append(item)
        if not item['kps']:
            kp_map.setdefault(None, {'kp': None, 'items': []})['items'].append(item)

    groups = [
        {'course': g['course'],
         'kp_groups': list(g['kp_groups'].values())}
        for g in course_map.values()
    ]
    return {'groups': groups, 'archived': done,
            'active_count': len(active), 'archived_count': len(done)}


def own_item_key(student, key: str) -> bool:
    """Ownership check for the archive toggle endpoint: the key must
    reference an item that really belongs to this student."""
    from apps.training.models import Submission
    from apps.examination.models import ExamAnswer

    try:
        if key.startswith('ex:'):
            exercise_id = int(key[3:])
            return Submission.objects.filter(
                student=student, exercise_id=exercise_id).exists()
        if key.startswith('ans:'):
            ans_id = int(key[4:])
            return ExamAnswer.objects.filter(
                id=ans_id, student_exam__student=student).exists()
    except (ValueError, TypeError):
        return False
    return False
