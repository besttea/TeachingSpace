"""Course-building material import (新建课程的文件上传流程).

Dispatch by uploaded file type — the app-side mirror of the Claude Code
skills: ``.docx`` 教学大纲 → outline-reader 流程（章节骨架，内容由「AI 生成本章」
补齐）；``.ipynb`` 讲义 → notebook-reader 流程（章节 + 单元 + 单元格直接入库）；
``.ppt``/``.pptx`` 课件 → slides 流程（PowerPoint COM 转文本伴侣后按章节/小节
分组建单元）。全部解析共用 ``apps.core.notebook_parser``，与 AI 侧所见一致。
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from django.conf import settings
from django.utils.text import get_valid_filename

from apps.core.notebook_parser import (
    OutlineDoc,
    Section,
    _CHAPTER_RE,
    _SECTION_RE,
    _SUBSECTION_RE,
    cell_payload,
    parse_material,
    parse_outline_docx,
    parse_slides_txt,
)
from apps.learning.models import Cell, Chapter, Course, Lesson

logger = logging.getLogger(__name__)

UPLOAD_SUBDIR = "uploads/materials"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB

KIND_LABELS = {
    "outline": "教学大纲（outline-reader 流程：按大纲建章节骨架）",
    "notebook": "讲义 Notebook（notebook-reader 流程：章节+单元+单元格）",
    "slides": "PPT 课件（slides 流程：按章节/小节分组建单元）",
}


def detect_kind(filename: str) -> str | None:
    """Map an uploaded filename to a material kind by suffix."""
    lower = filename.lower()
    if lower.endswith(".docx"):
        return "outline"
    if lower.endswith(".ipynb"):
        return "notebook"
    if lower.endswith(".ppt") or lower.endswith(".pptx"):
        return "slides"
    if lower.endswith(".ppt.slides.txt"):
        return "slides"
    return None


def save_upload(file_obj) -> str:
    """Save an uploaded material file under MEDIA_ROOT and return the
    media-relative path (``uploads/materials/<stamp>_<random>_<safe-name>``).

    The random component makes paths unpredictable (评审 P0-3: media 由
    Django 静态提供、无鉴权——至少让文件名不可猜；长期方案是 nginx
    X-Accel-Redirect + 登录校验)。
    """
    if getattr(file_obj, "size", 0) > MAX_UPLOAD_BYTES:
        raise ValueError("素材文件超过 20MB 上限")
    name = get_valid_filename(os.path.basename(file_obj.name))
    if not name:
        raise ValueError("素材文件名无效")
    stamp = time.strftime("%Y%m%d%H%M%S")
    rel_dir = UPLOAD_SUBDIR
    abs_dir = Path(settings.MEDIA_ROOT) / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"{rel_dir}/{stamp}_{secrets.token_hex(8)}_{name}"
    with open(Path(settings.MEDIA_ROOT) / rel_path, "wb") as fh:
        for chunk in file_obj.chunks():
            fh.write(chunk)
    return rel_path


def _media_abs(rel_path: str) -> Path:
    """Resolve a media-relative path, refusing anything outside MEDIA_ROOT."""
    root = Path(settings.MEDIA_ROOT).resolve()
    abs_path = (root / rel_path).resolve()
    if not str(abs_path).startswith(str(root)):
        raise ValueError(f"素材路径越界: {rel_path}")
    return abs_path


def ensure_slides_companion(rel_path: str) -> str:
    """Return the parseable path for an uploaded PPT (companion converted
    on the fly via PowerPoint COM on Windows)."""
    abs_path = _media_abs(rel_path)
    if str(abs_path).endswith(".ppt.slides.txt"):
        return str(abs_path)
    companion = Path(str(abs_path) + ".slides.txt")
    if companion.exists():
        return str(companion)
    if os.name != "nt":
        raise ValueError(
            "PPT 课件需要 PowerPoint 组件转换为文本伴侣文件（仅 Windows 支持）；"
            "可改用其 .ppt.slides.txt 文本伴侣上传")
    script = Path(settings.BASE_DIR) / "scripts" / "convert_classlib_ppts.ps1"
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(script), "-InputFile", str(abs_path)],
            capture_output=True, text=True, errors="replace", timeout=180,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        raise ValueError(f"PPT 转换超时或失败：{e}") from e
    if proc.returncode != 0 or not companion.exists():
        detail = (proc.stdout or "").strip().splitlines()[-3:]
        raise ValueError(
            "PPT 转换失败（需本机安装 PowerPoint）：" + " / ".join(detail))
    return str(companion)


def parse_uploaded(rel_path: str, kind: str):
    """Parse an uploaded material into a NotebookDoc / OutlineDoc."""
    if kind == "outline":
        return parse_outline_docx(str(_media_abs(rel_path)))
    if kind == "notebook":
        return parse_material(str(_media_abs(rel_path)))
    if kind == "slides":
        companion = ensure_slides_companion(rel_path)
        return parse_slides_txt(companion)
    raise ValueError(f"未知素材类型: {kind}")


def build_course_from_material(course: Course, doc, kind: str, user) -> dict:
    """Create chapters/lessons/cells from a parsed material.

    Only builds when the course has no chapters yet (the create flow calls
    this once; re-running on an existing course would duplicate rows).
    Returns a summary dict for the success message.
    """
    if course.chapters.exists():
        raise ValueError("课程已有章节，未执行素材建课（避免重复导入）")
    if kind == "outline":
        return _import_outline(course, doc)
    if kind == "notebook":
        return _import_notebook(course, doc, user)
    if kind == "slides":
        return _import_slides(course, doc, user)
    raise ValueError(f"未知素材类型: {kind}")


# ---------------------------------------------------------------------------
# 大纲流程（outline-reader skill 的应用内版本）
# ---------------------------------------------------------------------------


def _outline_topic(row) -> str:
    """Chapter title from the teaching row: text after 内容： up to the
    first sentence break — mechanical, faithful to the outline."""
    text = re.sub(r"^\s*内容[：:]\s*", "", row.content)
    text = re.split(r"[。；;\n]", text)[0].strip()
    return text[:40] or f"第{row.index}章"


def _import_outline(course: Course, doc: OutlineDoc) -> dict:
    """大纲建课：教学内容表每行 → 一个 Chapter（骨架），无 Lesson——
    单元内容由教师「AI 生成本章」按大纲素材补齐。"""
    chapters_created = 0
    for i, row in enumerate(doc.teaching):
        parts = [
            f"内容：{row.content}",
            f"学生学习预期：{row.expectations}" if row.expectations else "",
            f"教学方式：{row.methods}" if row.methods else "",
            f"支撑课程教学目标：{row.objectives}" if row.objectives else "",
        ]
        Chapter.objects.create(
            course=course,
            title=f"第{row.index}章 {_outline_topic(row)}",
            description="\n".join(p for p in parts if p),
            order=i,
        )
        chapters_created += 1
    return {"kind": "outline", "chapters": chapters_created,
            "lessons": 0, "cells": 0}


# ---------------------------------------------------------------------------
# 讲义流程（notebook-reader skill 的应用内版本）
# ---------------------------------------------------------------------------


def _import_notebook(course: Course, doc, user) -> dict:
    """讲义建课：第X章 标题 → Chapter，X.Y 节 → Lesson（单元格直接入库，
    噪音单元格剔除；全部为草稿状态，教师审核后发布）。"""
    chapters: list[Chapter] = []
    order_by_chapter: dict[int, int] = {}

    def chapter_for(title: str) -> Chapter:
        for ch in chapters:
            if ch.title == title:
                return ch
        ch = Chapter.objects.create(
            course=course, title=title, order=len(chapters))
        chapters.append(ch)
        order_by_chapter[ch.pk] = 0
        return ch

    intro_chapter: Chapter | None = None
    lessons_created = cells_created = 0
    for section in doc.sections:
        if section.chapter:
            chapter = chapter_for(section.chapter)
        else:
            if intro_chapter is None:
                intro_chapter = chapter_for("课程导论")
            chapter = intro_chapter
        lesson_title = section.label if section.number else "导论"
        order = order_by_chapter[chapter.pk]
        order_by_chapter[chapter.pk] = order + 1
        lesson = Lesson.objects.create(
            chapter=chapter, title=lesson_title, description="",
            status="draft", order=order, created_by=user,
        )
        cell_order = 0
        for item in section.cells:
            if item.is_noise:
                continue
            payload = cell_payload(item)
            if payload is None:
                continue
            Cell.objects.create(
                lesson=lesson, cell_type=payload["cell_type"],
                order=cell_order, data=payload["data"], created_by=user,
            )
            cell_order += 1
        lessons_created += 1
        cells_created += cell_order
    return {"kind": "notebook", "chapters": len(chapters),
            "lessons": lessons_created, "cells": cells_created}


# ---------------------------------------------------------------------------
# 课件流程（slides 解析的应用内版本）
# ---------------------------------------------------------------------------


def _slide_markdown(section: Section) -> str:
    body = section.cells[0].source if section.cells else ""
    # the parser keeps the title as the first body line — drop the duplicate
    lines = body.split("\n")
    if lines and lines[0].strip() == section.title.strip():
        lines = lines[1:]
    return f"### 幻灯片 {section.number}：{section.title}\n\n" + "\n".join(lines)


def _import_slides(course: Course, doc, user) -> dict:
    """课件建课：幻灯片按 第X章 / X.Y 标题分组——章 → Chapter，节 → Lesson，
    其余幻灯片依次追加为当前 Lesson 的文本单元格。"""
    chapters: list[Chapter] = []
    current_chapter: Chapter | None = None
    current_lesson: Lesson | None = None
    order_by_chapter: dict[int, int] = {}
    cells_created = 0

    def chapter_for(title: str) -> Chapter:
        ch = Chapter.objects.create(
            course=course, title=title, order=len(chapters))
        chapters.append(ch)
        order_by_chapter[ch.pk] = 0
        return ch

    def lesson_for(title: str) -> Lesson:
        order = order_by_chapter[current_chapter.pk]
        order_by_chapter[current_chapter.pk] = order + 1
        return Lesson.objects.create(
            chapter=current_chapter, title=title, description="",
            status="draft", order=order, created_by=user,
        )

    def add_slide(lesson: Lesson, section: Section) -> None:
        nonlocal cells_created
        Cell.objects.create(
            lesson=lesson, cell_type="text",
            order=lesson.cells.count(),
            data={"markdown": _slide_markdown(section)},
            created_by=user,
        )
        cells_created += 1

    for section in doc.sections:
        title = section.title.strip()
        if _CHAPTER_RE.match(title):
            # chapter banner slide: its own content opens a 导论 lesson
            current_chapter = chapter_for(title)
            current_lesson = lesson_for("导论")
            add_slide(current_lesson, section)
            continue
        if _SECTION_RE.match(title) and not _SUBSECTION_RE.match(title):
            # section heading slide: its own content is the lesson's first cell
            if current_chapter is None:
                current_chapter = chapter_for("课程导论")
            current_lesson = lesson_for(title)
            add_slide(current_lesson, section)
            continue
        if current_chapter is None:
            current_chapter = chapter_for("课程导论")
        if current_lesson is None:
            current_lesson = lesson_for("课件讲义")
        add_slide(current_lesson, section)
    return {"kind": "slides", "chapters": len(chapters),
            "lessons": Lesson.objects.filter(chapter__course=course).count(),
            "cells": cells_created}
