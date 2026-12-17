"""Load the portable course seed package (seed_data/) into a fresh
deployment — the download-and-deploy path for shared courses.

用户需求（2026-12-08）：别人 clone 仓库后跑本命令即可获得课程内容。

约定：
- 数据源：``seed_data/courses/*.json``（由 ``export_course_data`` 生成）；
- 幂等：按 slug 匹配已有课程，重跑会**清空重建**章节/单元/单元格/知识点
  （与 load_notebook_data 语义一致，注意会覆盖本地对同 slug 课程的修改）；
- **绝不创建用户**：课程挂在 ``--instructor`` 指定的既有用户名下
  （默认第一个超级用户；找不到即报错退出）；
- 媒体：``seed_data/media/`` 下的文件复制进 MEDIA_ROOT（目标已存在则跳过）。
"""

import json
import os
import shutil

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.accounts.models import User
from apps.learning.models import Cell, Chapter, Course, KnowledgePoint, Lesson


def _restore_media(rel: str, seed_root: str) -> bool:
    if not rel:
        return False
    dst = os.path.join(settings.MEDIA_ROOT, rel.replace('/', os.sep))
    if os.path.exists(dst):
        return False  # 已存在，不覆盖
    src = os.path.join(seed_root, 'media', rel.replace('/', os.sep))
    if not os.path.isfile(src):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    return True


class Command(BaseCommand):
    help = '从 seed_data 数据包加载共享课程（幂等：按 slug 清空重建）'

    def add_arguments(self, parser):
        parser.add_argument('--dir', default='seed_data/courses',
                            help='课程 JSON 目录（默认 seed_data/courses）')
        parser.add_argument('--instructor', default='',
                            help='课程挂靠的既有教师用户名（默认第一个超级用户）')

    def handle(self, *args, **options):
        courses_dir = options['dir']
        # seed 根目录 = courses/ 的上一级（默认 seed_data/，与 export 的
        # --output 目录对应；media 子目录与 courses/ 平级）
        abs_dir = os.path.abspath(courses_dir)
        seed_root = (os.path.dirname(abs_dir)
                     if os.path.basename(abs_dir) == 'courses' else abs_dir)
        files = sorted(
            f for f in os.listdir(courses_dir) if f.endswith('.json'))
        if not files:
            self.stdout.write(self.style.WARNING(f'{courses_dir} 下没有课程 JSON'))
            return

        instructor = self._resolve_instructor(options['instructor'])
        if instructor is None:
            self.stdout.write(self.style.ERROR(
                '找不到可挂靠的教师账号：请先用 --instructor 指定一个既有教师'
                '（本命令绝不创建用户，也不会写死密码）'))
            return

        for filename in files:
            with open(os.path.join(courses_dir, filename), encoding='utf-8') as fh:
                payload = json.load(fh)
            self._load_course(payload, instructor, seed_root, courses_dir)

    def _resolve_instructor(self, username):
        if username:
            return User.objects.filter(
                username=username, is_active=True).first()
        return (User.objects.filter(is_superuser=True, is_active=True).first()
                or User.objects.filter(
                    user_type='instructor', is_active=True).first())

    def _load_course(self, payload, instructor, seed_root, courses_dir):
        meta = payload['course']
        with transaction.atomic():
            course, created = Course.objects.update_or_create(
                slug=meta['slug'],
                defaults={
                    'title': meta['title'],
                    'description': meta.get('description', ''),
                    'difficulty_level': meta.get(
                        'difficulty_level', 'beginner'),
                    'estimated_duration_hours': meta.get(
                        'estimated_duration_hours', 10),
                    'is_published': bool(meta.get('is_published', True)),
                    'instructor': instructor,
                })
            if not created:
                # 幂等重建：清掉旧结构（含级联的单元/单元格）与知识点
                course.chapters.all().delete()
                course.knowledge_points.all().delete()

            chapter_by_title = {}
            for ch in payload.get('chapters', []):
                chapter = Chapter.objects.create(
                    course=course, title=ch['title'],
                    description=ch.get('description', ''),
                    order=ch.get('order', 0))
                chapter_by_title[ch['title']] = chapter
                for lesson in ch.get('lessons', []):
                    lesson_obj = Lesson.objects.create(
                        chapter=chapter, title=lesson['title'],
                        slug=lesson.get('slug', '') or None,
                        description=lesson.get('description', ''),
                        status=lesson.get('status', 'published'),
                        order=lesson.get('order', 0),
                        duration_minutes=lesson.get('duration_minutes', 15),
                        created_by=instructor)
                    for order, cell in enumerate(lesson.get('cells', [])):
                        data = dict(cell.get('data') or {})
                        if cell['cell_type'] in ('image', 'video', 'manim'):
                            rel = self._media_rel((data or {}).get('url', ''))
                            _restore_media(rel, seed_root)
                        Cell.objects.create(
                            lesson=lesson_obj, cell_type=cell['cell_type'],
                            order=order, data=data, created_by=instructor)

            kp_by_title = {}
            for kp in payload.get('knowledge_points', []):
                chapter = chapter_by_title.get(kp.get('chapter_title', ''))
                kp_by_title[kp['title']] = KnowledgePoint.objects.create(
                    course=course, chapter=chapter, title=kp['title'],
                    description=kp.get('description', ''),
                    difficulty=kp.get('difficulty', 'beginner'),
                    order=kp.get('order', 0), created_by=instructor)
            # 第二遍：按标题回连前置关系（导出时即按标题存储）
            from apps.learning.models import prereq_would_cycle
            for kp in payload.get('knowledge_points', []):
                prereq = kp_by_title.get(kp['title'])
                if not prereq:
                    continue
                for title in kp.get('prerequisites', []):
                    target = kp_by_title.get(title)
                    if target and not prereq_would_cycle(prereq.id, target.id):
                        prereq.prerequisites.add(target)

            thumb = meta.get('thumbnail', '')
            if thumb:
                _restore_media(thumb, seed_root)
                course.thumbnail.name = thumb
                course.save(update_fields=['thumbnail', 'updated_at'])

        self.stdout.write(self.style.SUCCESS(
            f'{meta["slug"]}: {"新建" if created else "重建"} '
            f'{len(payload.get("chapters", []))} 章 / '
            f'{sum(len(ch.get("lessons", [])) for ch in payload.get("chapters", []))} 单元 / '
            f'{len(payload.get("knowledge_points", []))} 知识点'))

    @staticmethod
    def _media_rel(url: str) -> str:
        prefix = settings.MEDIA_URL
        if not url or not url.startswith(prefix):
            return ''
        return url[len(prefix):].lstrip('/')
