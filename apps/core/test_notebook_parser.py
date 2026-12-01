"""Unit tests for the .slides.txt material parser (PowerPoint text extraction
companions, written by scripts/convert_classlib_ppts.ps1)."""

import json
import tempfile
from pathlib import Path
from unittest import TestCase

from apps.core.notebook_parser import parse_material, parse_slides_txt


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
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
        bad = _write(d / "c.docx", "whatever")
        with self.assertRaises(ValueError):
            parse_material(bad)
