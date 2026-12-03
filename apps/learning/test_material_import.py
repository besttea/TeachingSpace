"""Tests for the course-create material upload flow (新建课程文件上传).

.dox 教学大纲 → 章节骨架；.ipynb 讲义 → 章节+单元+单元格；.ppt.slides.txt
课件 → 按章节/小节分组建单元；上传素材接入接地链（find_related_sections
支持 upload:<path> 来源）。
"""

import io
import json
import tempfile
import zipfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.chat.notebook_tools import find_related_sections
from .models import Cell, Course

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx_bytes(paragraphs, tables):
    """Build a minimal .docx in memory (no python-docx dependency)."""

    def p(t):
        return f'<w:p><w:r><w:t xml:space="preserve">{t}</w:t></w:r></w:p>'

    body = "".join(p(t) for t in paragraphs)
    for rows in tables:
        trs = "".join(
            "<w:tr>" + "".join(
                f'<w:tc><w:p><w:r><w:t xml:space="preserve">{c}'
                f'</w:t></w:r></w:p></w:tc>'
                for c in row
            ) + "</w:tr>"
            for row in rows
        )
        body += f"<w:tbl>{trs}</w:tbl>"
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}"><w:body>{body}</w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class MaterialUploadCourseCreateTests(TestCase):
    """新建课程文件上传：按类型（大纲/讲义/课件）自动建课。

    上传落盘到临时 MEDIA_ROOT，不污染真实 media/ 目录。
    """

    def setUp(self):
        self.instructor = User.objects.create_user(
            username="up_teacher", email="ut@example.com",
            password="StrongPass123!", user_type="instructor")
        self.client.force_login(self.instructor)

    @staticmethod
    def _upload(name, content):
        return SimpleUploadedFile(
            name, content, content_type="application/octet-stream")

    def test_outline_docx_upload_builds_chapter_skeleton(self):
        docx = _docx_bytes(
            paragraphs=[
                "「工程结构软件及应用」课程教学大纲",
                "课程名称：工程结构软件及应用",
                "课程编号：A252018",
                "2.课程教学内容及要求",
            ],
            tables=[[
                ["序号", "教学内容及重点、难点", "学生学习预期",
                 "教学方式", "学时", "支撑课程教学目标"],
                ["1", "内容：计算机辅助设计历史及CAD与CAE的概念。重点：理解CAD。",
                 "预期1.1", "课堂授课", "2", "目标1"],
                ["2", "内容：PKPM砼框架结构建模。重点：掌握建模。",
                 "预期2.1", "上机指导", "4", "目标1目标2"],
            ]],
        )
        response = self.client.post(
            reverse("learning:instructor-course-create"),
            {"difficulty": "beginner",
             "material_file": self._upload("大纲.docx", docx)})
        self.assertEqual(response.status_code, 302)
        course = Course.objects.get(title="工程结构软件及应用")
        self.assertTrue(course.uploaded_material.startswith("uploads/materials/"))
        chapters = list(course.chapters.order_by("order"))
        self.assertEqual(len(chapters), 2)
        self.assertEqual(
            chapters[0].title, "第1章 计算机辅助设计历史及CAD与CAE的概念")
        self.assertIn("预期1.1", chapters[0].description)
        self.assertIn("目标1目标2", chapters[1].description)
        # 素材建课跳过 AI 大纲设计，直接落到课程管理页
        self.assertIn(course.slug, response["Location"])

    def test_ipynb_upload_imports_chapters_lessons_cells(self):
        nb = {
            "nbformat": 4, "nbformat_minor": 5,
            "cells": [
                {"cell_type": "markdown",
                 "source": ["# 第一章 基础\n本课程介绍基础。"]},
                {"cell_type": "markdown",
                 "source": ["## 1.1 数字常量\n整数与浮点数。"]},
                {"cell_type": "code", "source": ["print(1 + 2)"],
                 "outputs": [{"output_type": "stream",
                              "name": "stdout", "text": ["3\n"]}],
                 "execution_count": 1},
            ],
        }
        response = self.client.post(
            reverse("learning:instructor-course-create"),
            {"title": "讲义课",
             "material_file": self._upload(
                 "讲义.ipynb", json.dumps(nb).encode("utf-8"))})
        self.assertEqual(response.status_code, 302)
        course = Course.objects.get(title="讲义课")
        self.assertTrue(course.uploaded_material.endswith(".ipynb"))
        self.assertEqual(course.chapters.count(), 1)
        chapter = course.chapters.get()
        self.assertEqual(chapter.title, "第一章 基础")
        lessons = list(chapter.lessons.order_by("order"))
        self.assertEqual(
            [les.title for les in lessons], ["导论", "1.1 数字常量"])
        self.assertEqual(lessons[0].status, "draft")
        cells = Cell.objects.filter(lesson=lessons[1]).order_by("order")
        self.assertEqual(cells.count(), 2)  # text + code
        self.assertEqual(cells[1].cell_type, "code")
        self.assertEqual(cells[1].data["output"], "3\n")

    def test_slides_txt_upload_groups_by_headings(self):
        slides = (
            "幻灯片 1\n第一章 概述\n钢结构应用\n\n"
            "幻灯片 2\n1.1 受弯构件\n截面特性\n\n"
            "幻灯片 3\n连续讲解页\n更多内容\n\n"
            "幻灯片 4\n1.2 受压构件\n稳定问题\n"
        )
        response = self.client.post(
            reverse("learning:instructor-course-create"),
            {"title": "课件课",
             "material_file": self._upload(
                 "01.ppt.slides.txt", slides.encode("utf-8"))})
        self.assertEqual(response.status_code, 302)
        course = Course.objects.get(title="课件课")
        self.assertEqual(course.chapters.count(), 1)
        chapter = course.chapters.get()
        self.assertEqual(chapter.title, "第一章 概述")
        lessons = list(chapter.lessons.order_by("order"))
        self.assertEqual(
            [les.title for les in lessons],
            ["导论", "1.1 受弯构件", "1.2 受压构件"])
        # 节标题页自身内容成为该单元第一个单元格；无标题页追加进当前单元
        l1_cells = list(lessons[1].cells.order_by("order"))
        self.assertEqual(len(l1_cells), 2)
        self.assertIn("截面特性", l1_cells[0].data["markdown"])
        self.assertIn("连续讲解页", l1_cells[1].data["markdown"])

    def test_unsupported_type_rejected(self):
        response = self.client.post(
            reverse("learning:instructor-course-create"),
            {"title": "坏课",
             "material_file": self._upload("notes.pdf", b"%PDF-1.4")})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Course.objects.filter(title="坏课").exists())

    def test_student_cannot_upload(self):
        student = User.objects.create_user(
            username="up_student", email="s2@example.com",
            password="StrongPass123!", user_type="student")
        self.client.force_login(student)
        docx = _docx_bytes(paragraphs=["标题"], tables=[])
        response = self.client.post(
            reverse("learning:instructor-course-create"),
            {"title": "x", "material_file": self._upload("o.docx", docx)})
        self.assertEqual(response.status_code, 403)

    def test_no_file_keeps_existing_behavior(self):
        response = self.client.post(
            reverse("learning:instructor-course-create"),
            {"title": "普通课", "description": "d", "difficulty": "beginner"})
        self.assertEqual(response.status_code, 302)
        course = Course.objects.get(title="普通课")
        self.assertEqual(course.uploaded_material, "")
        self.assertEqual(course.chapters.count(), 0)


class UploadedMaterialGroundingTests(TestCase):
    """上传素材接入接地链：find_related_sections 支持 upload:<path> 来源。"""

    def test_outline_upload_grounds_ai_generation(self):
        header = ["序号", "教学内容及重点、难点", "学生学习预期",
                  "教学方式", "学时", "支撑课程教学目标"]
        docx = _docx_bytes(
            paragraphs=[
                "「工程软件及应用」课程教学大纲",
                "课程名称：工程软件及应用",
                "2.课程教学内容及要求",
            ],
            tables=[[
                header,
                ["1", "内容：PKPM进行砼框架结构建模分析与设计。",
                 "预期", "上机", "4", "目标1"],
            ]],
        )
        media = tempfile.mkdtemp()
        upload_dir = Path(media) / "uploads" / "materials"
        upload_dir.mkdir(parents=True)
        (upload_dir / "x.docx").write_bytes(docx)

        with override_settings(MEDIA_ROOT=media):
            material = find_related_sections(
                "PKPM 框架",
                source_notebook="upload:uploads/materials/x.docx")
        self.assertIn("砼框架结构建模", material)
        self.assertIn("upload:", material)  # 素材来源标签

    def test_traversal_source_ignored(self):
        with override_settings(MEDIA_ROOT=tempfile.mkdtemp()):
            self.assertEqual(
                find_related_sections(
                    "PKPM", source_notebook="upload:../../etc/passwd"),
                "")
