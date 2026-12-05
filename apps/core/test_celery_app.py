"""Celery app wiring tests (评审 P1-6：主进程任务注册表)。"""

from django.test import SimpleTestCase


class CeleryAutodiscoverTests(SimpleTestCase):
    def test_main_process_registry_contains_project_tasks(self):
        """worker 主进程必须持有任务注册表——发现延迟到 worker_process_init
        会让生产 worker 把所有任务当 unregistered 丢弃（评审 P1-6）。"""
        from config.celery import _autodiscover, app

        _autodiscover()  # what worker_init runs in the MAIN process
        names = set(app.tasks)
        for expected in (
                'apps.learning.tasks.generate_lesson_cells_task',
                'apps.learning.tasks.render_cell_manim_task',
                'apps.examination.tasks.generate_exam_questions_task',
                'apps.training.tasks.grade_submission_task',
                'apps.video_generator.tasks.render_video_task',
        ):
            self.assertIn(expected, names)

    def test_autodiscover_is_idempotent(self):
        from config.celery import _autodiscover, app

        _autodiscover()
        before = set(app.tasks)
        _autodiscover()
        self.assertEqual(set(app.tasks), before)
