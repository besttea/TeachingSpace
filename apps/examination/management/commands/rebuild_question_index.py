"""Rebuild the QKV question index (plan v4 Phase 1).

Idempotent full resync: drops and recreates every index row, then refreshes
answer statistics. The signal layer keeps the index fresh in normal
operation; this command is the repair/backfill path (new deployments,
missed signals, schema changes).

Usage:
    python manage.py rebuild_question_index --settings=config.settings.development
"""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = '全量重建考题 QKV 索引（QuestionIndex）'

    def handle(self, *args, **options):
        from apps.examination.models import Question, QuestionIndex
        from apps.examination.signals import (
            refresh_answer_stats, sync_question_index_row)

        QuestionIndex.objects.all().delete()
        questions = Question.objects.select_related('exam__course')
        synced = 0
        stats_ok = 0
        for question in questions:
            if sync_question_index_row(question):
                synced += 1
            if refresh_answer_stats(question.id):
                stats_ok += 1

        self.stdout.write(self.style.SUCCESS(
            f'重建完成：{synced}/{questions.count()} 行索引，'
            f'{stats_ok} 题统计已刷新'))
