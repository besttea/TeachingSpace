"""Unit tests for the teaching-material parsers: .slides.txt (PowerPoint text
extraction companions, written by scripts/convert_classlib_ppts.ps1) and
.docx course outlines (教学大纲, parsed with stdlib zipfile+ElementTree)."""

import io
import json
import tempfile
import zipfile
from pathlib import Path
from unittest import TestCase

from apps.core.notebook_parser import (
    OutlineDoc,
    parse_material,
    parse_outline_docx,
    parse_slides_txt,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def _docx_items(items: list) -> Path:
    """Build a minimal .docx from interleaved ("p", text) / ("tbl", rows) items."""

    def p(text: str) -> str:
        return f'<w:p><w:r><w:t xml:space="preserve">{_esc(text)}</w:t></w:r></w:p>'

    body = ""
    for kind, payload in items:
        if kind == "p":
            body += p(payload)
        else:
            trs = "".join(
                "<w:tr>"
                + "".join(
                    f'<w:tc><w:p><w:r><w:t xml:space="preserve">{_esc(c)}</w:t></w:r></w:p></w:tc>'
                    for c in row
                )
                + "</w:tr>"
                for row in payload
            )
            body += f"<w:tbl>{trs}</w:tbl>"
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}"><w:body>{body}</w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    path = Path(tempfile.mkdtemp()) / "outline.docx"
    path.write_bytes(buf.getvalue())
    return path


class SlidesTxtParserTests(TestCase):
    """parse_slides_txt: slide → section mapping, notes, noise flags."""

    def test_slides_become_sections_with_numbers_and_titles(self):
        path = _write(
            Path(tempfile.mkdtemp()) / "01.ppt.slides.txt",
            "幻灯片 1\n钢结构的应用\n钢材轻质高强\n\n"
            "幻灯片 2\n第二章 构件\n1.1 受弯构件\n",
        )
        doc = parse_slides_txt(path)
        self.assertEqual(doc.title, "01.ppt")
        self.assertEqual(doc.nbformat, "slides")
        self.assertEqual([s.number for s in doc.sections], ["1", "2"])
        self.assertEqual(doc.sections[0].title, "钢结构的应用")
        self.assertEqual(doc.sections[1].title, "第二章 构件")
        self.assertEqual(len(doc.cells), 2)
        self.assertEqual(doc.cells[0].cell_type, "markdown")

    def test_notes_appended_to_slide_body(self):
        path = _write(
            Path(tempfile.mkdtemp()) / "02.ppt.slides.txt",
            "幻灯片 1\n标题\n正文\n[备注]\n演讲要点\n\n幻灯片 2\n仅正文\n",
        )
        doc = parse_slides_txt(path)
        self.assertIn("[备注]\n演讲要点", doc.sections[0].cells[0].source)
        self.assertNotIn("备注", doc.sections[1].cells[0].source)

    def test_empty_and_symbol_only_slides_flagged_noise(self):
        path = _write(
            Path(tempfile.mkdtemp()) / "03.ppt.slides.txt",
            "幻灯片 1\n\n幻灯片 2\n$x = \\frac{1}{2}$\n",
        )
        doc = parse_slides_txt(path)
        self.assertEqual(len(doc.sections), 2)
        self.assertTrue(doc.sections[0].cells[0].is_noise)
        self.assertTrue(doc.sections[0].cells[0].flags.get("is_empty"))
        self.assertTrue(doc.sections[1].cells[0].is_noise)
        self.assertTrue(doc.sections[1].cells[0].flags.get("is_symbol_table"))

    def test_missing_headers_yields_empty_doc(self):
        path = _write(Path(tempfile.mkdtemp()) / "04.ppt.slides.txt", "no headers here\n")
        doc = parse_slides_txt(path)
        self.assertEqual(doc.sections, [])


class ParseMaterialDispatchTests(TestCase):
    """parse_material dispatches by suffix and rejects unknown types."""

    def test_dispatch_by_suffix(self):
        d = Path(tempfile.mkdtemp())
        ipynb = _write(d / "a.ipynb", json.dumps({
            "nbformat": 4, "nbformat_minor": 5,
            "cells": [{"cell_type": "markdown", "source": ["# 标题"]}],
        }))
        slides = _write(d / "b.ppt.slides.txt", "幻灯片 1\n标题\n")
        self.assertTrue(parse_material(ipynb).nbformat.startswith("4"))
        self.assertEqual(parse_material(slides).nbformat, "slides")
        self.assertEqual(parse_material(slides).sections[0].number, "1")

    def test_unknown_type_raises(self):
        d = Path(tempfile.mkdtemp())
        bad = _write(d / "c.pptx", "whatever")
        with self.assertRaises(ValueError):
            parse_material(bad)


class OutlineDocxParserTests(TestCase):
    """parse_outline_docx: 教学大纲 metadata, section tables, knowledge graph."""

    def test_meta_textbooks_and_goal_support(self):
        path = _docx_items(
            [
                ("p", "「工程结构软件及应用」课程教学大纲"),
                ("p", "课程名称：工程结构软件及应用"),
                ("p", "课程编号：A252018"),
                ("p", "总学时/课内实践学时：：40/20"),
                ("p", "课程性质：选修课程"),
                ("p", "议教材及参考书："),
                ("p", "《PKPM系列软件用户手册》"),
                ("p", "课程教学目标"),
                ("p", "课程概述段落"),
                ("p", "本课程教学目标及对毕业要求指标点的支撑关系见下表："),
                (
                    "tbl",
                    [
                        ["序号", "课程教学目标", "支撑毕业要求指标点"],
                        ["", "", "指标点", "指标点内容"],
                        ["1", "目标一全文", "2.4", "指标点描述"],
                    ],
                ),
            ]
        )
        doc = parse_outline_docx(path)
        self.assertEqual(doc.title, "「工程结构软件及应用」课程教学大纲")
        self.assertEqual(doc.meta["课程编号"], "A252018")
        self.assertEqual(doc.meta["总学时/课内实践学时"], "40/20")
        self.assertEqual(doc.textbooks, ["《PKPM系列软件用户手册》"])
        self.assertEqual(doc.goals, ["课程概述段落"])
        self.assertEqual(len(doc.goal_support), 1)
        self.assertEqual(doc.goal_support[0]["indicator"], "2.4")
        self.assertEqual(doc.goal_support[0]["goal"], "目标一全文")

    def test_teaching_practice_hours_and_ideology_tables(self):
        header = ["序号", "教学内容及重点、难点", "学生学习预期", "教学方式", "学时", "支撑课程教学目标"]
        path = _docx_items(
            [
                ("p", "2.课程教学内容及要求"),
                ("tbl", [header, ["1", "内容：CAD概念", "预期1.1", "课堂授课", "2", "目标1"]]),
                ("p", "3.课内实践教学内容及要求"),
                ("tbl", [header, ["1", "内容：框架设计", "预期2.1", "上机实验", "4", "目标1目标2"]]),
                ("p", "4.学时分配"),
                ("tbl", [["章 节", "学 时 分 配", "合 计"], ["第一章", "2", "", "2"]]),
                ("p", "课程思政教学设计"),
                (
                    "tbl",
                    [
                        ["序号", "课程思政教学目标", "授课章节", "课程思政融入点"],
                        ["1", "爱国主义教育", "第1章", "融入点"],
                    ],
                ),
                ("p", "6.考核方式及成绩评定"),
                ("p", "（1）考核方式"),
                ("p", "考核方式为报告"),
                ("tbl", [["序号", "课程目标", "考核方式及成绩比例（%）"], ["1", "目标1", "10", "20", "30"]]),
                ("tbl", [["序号", "考核环节", "目标分值", "考核（评价）要求"], ["1", "平时", "100", "要求"]]),
            ]
        )
        doc = parse_outline_docx(path)
        self.assertEqual(len(doc.teaching), 1)
        self.assertEqual(doc.teaching[0].hours, "2")
        self.assertEqual(doc.teaching[0].objectives, "目标1")
        self.assertEqual(len(doc.practice), 1)
        self.assertEqual(doc.practice[0].methods, "上机实验")
        self.assertEqual(
            doc.hours_table, [["章 节", "学 时 分 配", "合 计"], ["第一章", "2", "", "2"]]
        )
        self.assertEqual(doc.ideology, [["1", "爱国主义教育", "第1章", "融入点"]])
        self.assertIn("考核方式为报告", doc.assessment_text)
        self.assertEqual(len(doc.assessment_tables), 2)

    def test_knowledge_graph_blocks_and_signature_excluded(self):
        path = _docx_items(
            [
                ("p", "8.课程知识图谱"),
                ("p", "混凝土框架结构"),
                ("p", "1. **设计软件**"),
                ("p", "- ETABS"),
                ("p", "- SAP2000"),
                ("p", "2. **设计原则**"),
                ("p", "- 安全性"),
                ("p", "剪力墙结构"),
                ("p", "1. **设计软件**"),
                ("p", "- SkyCiv"),
                ("p", "制定者：曾珂"),
                ("p", "制定日期：2024年10月10日"),
            ]
        )
        doc = parse_outline_docx(path)
        self.assertEqual(
            [s["name"] for s in doc.kg_structures], ["混凝土框架结构", "剪力墙结构"]
        )
        self.assertEqual(doc.kg_structures[0]["blocks"][0]["title"], "设计软件")
        self.assertEqual(doc.kg_structures[0]["blocks"][0]["items"], ["ETABS", "SAP2000"])
        self.assertEqual(doc.kg_structures[0]["blocks"][1]["title"], "设计原则")
        self.assertEqual(doc.kg_structures[1]["blocks"][0]["items"], ["SkyCiv"])

    def test_digest_contains_chapters_and_hours(self):
        header = ["序号", "教学内容及重点、难点", "学生学习预期", "教学方式", "学时", "支撑课程教学目标"]
        path = _docx_items(
            [
                ("p", "2.课程教学内容及要求"),
                ("tbl", [header, ["1", "内容：CAD概念", "", "课堂授课", "2", "目标1"]]),
                ("p", "4.学时分配"),
                ("tbl", [["章 节", "学 时 分 配", "合 计"], ["第一章", "2", "", "2"]]),
            ]
        )
        digest = parse_outline_docx(path).to_digest()
        self.assertIn("课程教学内容及要求（1 章）", digest)
        self.assertIn("第1章 | 学时 2", digest)
        self.assertIn("学时分配", digest)

    def test_corrupt_docx_raises(self):
        bad = _write(Path(tempfile.mkdtemp()) / "bad.docx", "not a zip")
        with self.assertRaises((zipfile.BadZipFile, ValueError)):
            parse_outline_docx(bad)

    def test_dispatch_docx(self):
        path = _docx_items([("p", "课程名称：测试")])
        doc = parse_material(path)
        self.assertIsInstance(doc, OutlineDoc)
        self.assertEqual(doc.meta["课程名称"], "测试")
