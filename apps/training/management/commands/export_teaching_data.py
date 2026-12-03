"""Export anonymized teaching-experiment data for research papers
(申报书批次②·G1): per-student aggregates + submission/attempt rows.

Anonymization (default on): usernames are replaced with a stable SHA1
hash — the dataset supports papers without exposing personal data.
Student-level only (instructors/staff excluded from the student rows).

Usage:
    python manage.py export_teaching_data --output teaching_data
        # writes teaching_data/students.csv, submissions.csv, attempts.csv
"""

import csv
import hashlib
import os

from django.core.management.base import BaseCommand
from django.db.models import Sum


def _anon(username: str) -> str:
    return hashlib.sha1(username.encode('utf-8')).hexdigest()[:12]


class Command(BaseCommand):
    help = '导出脱敏教学实验数据（CSV，支撑研究文章）'

    def add_arguments(self, parser):
        parser.add_argument('--output', default='teaching_data',
                            help='输出目录（默认 teaching_data/）')
        parser.add_argument('--no-anonymize', action='store_true',
                            help='保留原始用户名（默认脱敏）')

    def handle(self, *args, **options):
        from apps.accounts.models import User
        from apps.examination.models import StudentExam
        from apps.learning.models import Enrollment, LessonProgress
        from apps.training.mastery import kp_mastery
        from apps.training.models import Submission

        out_dir = options['output']
        os.makedirs(out_dir, exist_ok=True)
        anonymize = not options['no_anonymize']

        def label(user):
            return _anon(user.username) if anonymize else user.username

        students = User.objects.filter(user_type='student')

        # ---- students.csv: one aggregate row per student ----
        with open(os.path.join(out_dir, 'students.csv'), 'w',
                  newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow([
                'user', 'courses_enrolled', 'total_submissions',
                'passed_submissions', 'pass_rate_pct', 'exams_taken',
                'exams_passed', 'mastered_kps', 'total_kps',
                'mastered_ratio_pct', 'study_seconds'])
            for student in students:
                subs = Submission.objects.filter(student=student)
                attempts = StudentExam.objects.filter(
                    student=student, is_submitted=True)
                study = LessonProgress.objects.filter(
                    enrollment__student=student).aggregate(
                        total=Sum('time_spent_seconds'))
                mastered = 0
                total_kps = 0
                for enrollment in Enrollment.objects.filter(
                        student=student, is_active=True).select_related('course'):
                    for row in kp_mastery(student, enrollment.course):
                        total_kps += 1
                        if row['state'] == '已掌握':
                            mastered += 1
                writer.writerow([
                    label(student),
                    Enrollment.objects.filter(student=student,
                                              is_active=True).count(),
                    subs.count(),
                    subs.filter(status='passed').count(),
                    round(subs.filter(status='passed').count() * 100 / subs.count())
                    if subs.count() else '',
                    attempts.count(),
                    sum(1 for a in attempts if a.is_passing()),
                    mastered, total_kps,
                    round(mastered * 100 / total_kps) if total_kps else '',
                    study['total'] or 0,
                ])

        # ---- submissions.csv ----
        with open(os.path.join(out_dir, 'submissions.csv'), 'w',
                  newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow(['user', 'exercise_id', 'status', 'points',
                             'submitted_at'])
            for sub in Submission.objects.select_related(
                    'student', 'exercise').order_by('submitted_at'):
                writer.writerow([label(sub.student), sub.exercise_id,
                                 sub.status, sub.points_awarded,
                                 sub.submitted_at.isoformat()])

        # ---- attempts.csv ----
        with open(os.path.join(out_dir, 'attempts.csv'), 'w',
                  newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow(['user', 'exam_id', 'score', 'passed',
                             'submitted_at'])
            for attempt in StudentExam.objects.filter(
                    is_submitted=True).select_related('student', 'exam'):
                writer.writerow([label(attempt.student), attempt.exam_id,
                                 attempt.score,
                                 attempt.is_passing(),
                                 (attempt.end_time or attempt.start_time)
                                 .isoformat()])

        self.stdout.write(self.style.SUCCESS(
            f'导出完成（脱敏={anonymize}）：{out_dir}/students.csv · '
            f'submissions.csv · attempts.csv'))
