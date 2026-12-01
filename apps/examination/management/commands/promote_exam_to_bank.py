"""Promote an exam's questions into the reusable question bank.

Idempotent: questions whose fingerprint already exists in the bank are
skipped (their exam copy stays as is). Run after ``rebuild_question_index``
if the index was freshly created.

Usage:
    python manage.py promote_exam_to_bank --exam-id 1 --settings=config.settings.development
"""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = '把一场考试的题目（克隆）存入可复用题库（v4 Phase 2）'

    def add_arguments(self, parser):
        parser.add_argument('--exam-id', type=int, required=True)

    def handle(self, *args, **options):
        from apps.examination.models import Exam, QuestionIndex
        from apps.examination.question_bank import promote_to_bank
        from apps.examination.signals import question_fingerprint

        exam = Exam.objects.filter(pk=options['exam_id']).first()
        if exam is None:
            self.stderr.write(self.style.ERROR('考试不存在'))
            return

        created = 0
        reused = 0
        for question in exam.questions.all():
            already = QuestionIndex.objects.filter(
                fingerprint=question_fingerprint(question),
                question__exam__isnull=True).exists()
            promote_to_bank(question)
            if already:
                reused += 1
            else:
                created += 1

        self.stdout.write(self.style.SUCCESS(
            f'题库同步完成：新增 {created} 道，复用已有 {reused} 道'
            f'（考试「{exam.title}」共 {exam.questions.count()} 题）'))
