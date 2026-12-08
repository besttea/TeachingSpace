"""Export local courses into a portable seed package (seed_data/).

用户需求（2026-12-08）：「本地部署的课程可以推送到分支里，别人可以从
网上下载部署」——本命令把已发布课程（章节/单元/单元格/知识点/前置关系）
序列化为 JSON，并把单元格引用的本地媒体文件（图片/视频）复制进
``seed_data/media/``。配合 ``load_course_data`` 即可在一台全新部署上
重建课程。

用法：
    python manage.py export_course_data --settings=config.settings.development
    python manage.py export_course_data --output /tmp/seed --settings=...
    python manage.py export_course_data --courses slug1,slug2 --settings=...
"""

import json
import os
import shutil

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.learning.models import Course, Lesson


def _media_rel(url: str) -> str:
    """'/media/x.png' -> 'x.png'; non-media URLs -> ''."""
    prefix = settings.MEDIA_URL
    if not url or not url.startswith(prefix):
        return ''
    return url[len(prefix):].lstrip('/')


def _copy_media(rel: str, out_root: str) -> bool:
    src = os.path.join(settings.MEDIA_ROOT, rel.replace('/', os.sep))
    if not os.path.isfile(src):
        return False
    dst = os.path.join(out_root, 'media', rel.replace('/', os.sep))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    return True


class Command(BaseCommand):
    help = 'Export published courses + media into a portable seed package'

    def add_arguments(self, parser):
        parser.add_argument('--output', default='seed_data',
                            help='输出目录（默认 seed_data/）')
        parser.add_argument('--courses', default='',
                            help='逗号分隔的课程 slug（默认：全部已发布且有内容的课程）')

    def handle(self, *args, **options):
        out_root = options['output']
        courses_dir = os.path.join(out_root, 'courses')
        os.makedirs(courses_dir, exist_ok=True)

        qs = Course.objects.filter(is_published=True).order_by('id')
        if options['courses']:
            slugs = [s.strip() for s in options['courses'].split(',') if s.strip()]
            qs = qs.filter(slug__in=slugs)

        media_bytes = 0
        exported = 0
        for course in qs:
            lessons = (Lesson.objects
                       .filter(chapter__course=course, status='published')
                       .select_related('chapter').order_by('chapter__order', 'order'))
            if not lessons.exists():
                self.stdout.write(self.style.WARNING(
                    f'跳过空课程 {course.slug}（无已发布单元）'))
                continue

            payload = {
                'version': 1,
                'course': {
                    'title': course.title,
                    'slug': course.slug,
                    'description': course.description,
                    'difficulty_level': course.difficulty_level,
                    'estimated_duration_hours': course.estimated_duration_hours,
                    'is_published': True,
                    'thumbnail': course.thumbnail.name if course.thumbnail else '',
                },
                'chapters': [],
                'knowledge_points': [],
            }
            chapter_map = {}
            for lesson in lessons:
                chapter = lesson.chapter
                entry = chapter_map.get(chapter.id)
                if entry is None:
                    entry = {
                        'title': chapter.title,
                        'description': chapter.description,
                        'order': chapter.order,
                        'lessons': [],
                    }
                    chapter_map[chapter.id] = entry
                    payload['chapters'].append(entry)
                cells = []
                for cell in lesson.cells.order_by('order'):
                    cells.append({'cell_type': cell.cell_type, 'data': cell.data})
                    if cell.cell_type in ('image', 'video', 'manim'):
                        rel = _media_rel((cell.data or {}).get('url', ''))
                        if rel:
                            src = os.path.join(
                                settings.MEDIA_ROOT, rel.replace('/', os.sep))
                            if os.path.isfile(src):
                                if _copy_media(rel, out_root):
                                    media_bytes += os.path.getsize(src)
                entry['lessons'].append({
                    'title': lesson.title,
                    'slug': lesson.slug,
                    'description': lesson.description,
                    'status': 'published',
                    'order': lesson.order,
                    'duration_minutes': lesson.duration_minutes,
                    'cells': cells,
                })

            kp_by_id = {kp.id: kp for kp in course.knowledge_points.all()}
            for kp in course.knowledge_points.order_by('order', 'id'):
                prereq_titles = sorted(
                    kp_by_id[p].title for p in kp.prerequisites.values_list(
                        'id', flat=True) if p in kp_by_id)
                payload['knowledge_points'].append({
                    'title': kp.title,
                    'description': kp.description,
                    'difficulty': kp.difficulty,
                    'order': kp.order,
                    'chapter_title': kp.chapter.title if kp.chapter else '',
                    'prerequisites': prereq_titles,
                })

            if course.thumbnail:
                rel = course.thumbnail.name
                if _copy_media(rel, out_root):
                    src = os.path.join(settings.MEDIA_ROOT, rel.replace('/', os.sep))
                    media_bytes += os.path.getsize(src)

            with open(os.path.join(courses_dir, f'{course.slug}.json'), 'w',
                      encoding='utf-8') as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
            exported += 1
            self.stdout.write(self.style.SUCCESS(
                f'{course.slug}: {len(payload["chapters"])} 章 / '
                f'{lessons.count()} 单元 / {len(payload["knowledge_points"])} 知识点'))

        self.stdout.write(self.style.SUCCESS(
            f'完成：导出 {exported} 门课程 -> {out_root}'
            f'（媒体 {media_bytes / 1e6:.1f} MB）'))
