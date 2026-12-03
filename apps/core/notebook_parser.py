"""
Standalone teaching-material parser — pure stdlib, no Django dependency.

Serves as the single source of truth for understanding ClassLib materials
across the project:

1. Jupyter notebooks (.ipynb) via :func:`parse_notebook`.
2. PowerPoint-derived slide text (``.slides.txt`` companions written by
   ``scripts/convert_classlib_ppts.ps1``) via :func:`parse_slides_txt` —
   each slide becomes a section, speaker notes are appended to the cell.
3. Course outlines (教学大纲, .docx) via :func:`parse_outline_docx` — course
   metadata, teaching goals, chapter content tables, practice/实验 tables,
   hour allocation, 课程思政, assessment rules and the embedded knowledge
   graph, all structured for course generation.
4. :func:`parse_material` dispatches to the right parser by file suffix.

Consumers:
1. Claude Code skills ``.claude/skills/notebook-reader`` (notebooks/slides) and
   ``.claude/skills/outline-reader`` (教学大纲) run the CLI to get an
   AI-friendly digest of material before generating 教案 / courses / lessons.
2. Management commands ``import_notebook`` / ``load_notebook_data`` use it to
   extract cells, sections and code outputs for the database.

Conventions understood by this parser (see the skill for details):
- Chapter headings: ``# 第X章 ...`` or ``<h1>第X章</h1>`` (Chinese numerals OK)
- Lesson/section headings: ``X.Y 标题`` (e.g. ``## 1.1 数字常量``)
- Subsection headings: ``X.Y.Z`` (e.g. ``### 1.5.1 ...``) — stay inside a lesson
- Noise cells are *flagged*, not dropped: LaTeX symbol tables, pasted
  extension README pages, ``!pip install`` setup cells, TOC/back-link cells,
  and a stray ``###`` line left at the top of some code cells.

CLI:
    python apps/core/notebook_parser.py <file.ipynb|file.ppt.slides.txt|file.docx>
        [--format digest|json|sections|cells]   # 大纲(.docx)仅支持 digest|json
        [--max-output N]        # truncate per-cell output text (default 2000)
        [--include-noise]       # keep noise cells in cells/sections output
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

# ---------------------------------------------------------------------------
# Detection helpers
# ---------------------------------------------------------------------------

_CHAPTER_RE = re.compile(r"^第\s*[0-9一二三四五六七八九十百]+\s*章")
_SECTION_RE = re.compile(r"^(\d+)\.(\d+)\s+(.+)")
_SUBSECTION_RE = re.compile(r"^\d+\.\d+\.\d+")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_HTML_HEADING_RE = re.compile(r"<h([1-6])[^>]*>(.*?)</h\1>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MATH_BLOCK_RE = re.compile(r"\$\$.*?\$\$", re.DOTALL)
_MATH_INLINE_RE = re.compile(r"\$[^$\n]+\$")
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(#[^)]*\)")
_README_NOISE_RE = re.compile(
    r"Project Details|Publisher|Download Extension|Works with|Released on"
    r"|Report Abuse|Last Commit|No Pull Requests|Open Issues|Repository"
    r"|Homepage|License|Changelog|Categories|Tags|keybindings"
)
_STRIP_CODE_ARTIFACT_RE = re.compile(r"^\s*#{1,6}\s*$")

_CJK_RE = re.compile(r"[一-鿿]")


def _join_source(source) -> str:
    if isinstance(source, list):
        return "".join(source)
    return source or ""


def _strip_code_artifact(source: str) -> str:
    """Drop stray bare-``###`` lines left at the top of some code cells."""
    lines = source.split("\n")
    while lines and _STRIP_CODE_ARTIFACT_RE.match(lines[0]):
        lines.pop(0)
    return "\n".join(lines)


def _math_stripped(text: str) -> str:
    """Text with $$...$$ blocks and $...$ spans removed (for noise sniffing)."""
    text = _MATH_BLOCK_RE.sub(" ", text)
    text = _MATH_INLINE_RE.sub(" ", text)
    return text


def _alnum_count(text: str) -> int:
    return sum(c.isalnum() for c in text)


def _extract_output(outputs: list, max_chars: int) -> tuple[str, str]:
    """Return (output_text, error_text) from a code cell's outputs."""
    out_parts: list[str] = []
    err_parts: list[str] = []
    total = 0
    for output in outputs or []:
        if output.get("output_type") == "stream":
            text = _join_source(output.get("text"))
            if output.get("name") == "stderr":
                err_parts.append(text)
            else:
                out_parts.append(text)
        elif output.get("output_type") == "error":
            err_parts.append(
                f"{output.get('ename', 'Error')}: {output.get('evalue', '')}"
            )
        elif "data" in output and "text/plain" in output["data"]:
            out_parts.append(_join_source(output["data"]["text/plain"]))
        if out_parts or err_parts:
            total = sum(len(p) for p in out_parts) + sum(len(p) for p in err_parts)
            if total >= max_chars:
                break
    output_text = "\n".join(p for p in out_parts if p.strip())
    error_text = "\n".join(p for p in err_parts if p.strip())
    if len(output_text) > max_chars:
        output_text = output_text[:max_chars] + "\n…(输出已截断)"
    return output_text, error_text


def _classify_noise(source: str) -> dict[str, bool]:
    """Flag cell types that should be skipped when generating content."""
    residual = _math_stripped(source)
    stripped = _HTML_TAG_RE.sub(" ", residual)
    stripped = _MD_LINK_RE.sub(" ", stripped).strip()
    cjk = len(_CJK_RE.findall(stripped))
    flags = {
        "is_symbol_table": bool(re.search(_MATH_INLINE_RE, source) or _MATH_BLOCK_RE.search(source))
        and cjk < 10
        and _alnum_count(stripped) < 40,
        "is_readme_noise": len(_README_NOISE_RE.findall(source)) >= 3,
        "is_toc": len(_MD_LINK_RE.findall(source)) >= 3 or (bool(_MD_LINK_RE.search(source)) and not stripped),
        "is_setup": False,
        # truly empty, or a stray bare-``###`` marker cell
        "is_empty": not source.strip()
        or bool(_STRIP_CODE_ARTIFACT_RE.match(source.strip())),
    }
    return flags


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class CellItem:
    index: int
    cell_type: str
    source: str
    output: str = ""
    error: str = ""
    execution_count: int = 0
    headings: list[tuple[int, str]] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)

    @property
    def first_heading(self) -> tuple[int, str] | None:
        return self.headings[0] if self.headings else None

    @property
    def is_noise(self) -> bool:
        return any(
            self.flags.get(k)
            for k in ("is_symbol_table", "is_readme_noise", "is_toc", "is_setup", "is_empty")
        )

    def to_dict(self, max_output: int | None = None) -> dict:
        output = self.output
        if max_output is not None and len(output) > max_output:
            output = output[:max_output] + "\n…(输出已截断)"
        return {
            "index": self.index,
            "cell_type": self.cell_type,
            "source": self.source,
            "output": output,
            "error": self.error,
            "execution_count": self.execution_count,
            "headings": [{"level": level, "text": text} for level, text in self.headings],
            "flags": self.flags,
        }


@dataclass
class Section:
    number: str  # "1.1" or "" for intro sections
    title: str
    cells: list[CellItem] = field(default_factory=list)
    chapter: str = ""

    @property
    def label(self) -> str:
        return f"{self.number} {self.title}".strip() if self.number else self.title

    @property
    def cell_range(self) -> tuple[int, int] | None:
        if not self.cells:
            return None
        return self.cells[0].index, self.cells[-1].index

    def stats(self) -> dict[str, int]:
        md = sum(1 for c in self.cells if c.cell_type == "markdown")
        code = sum(1 for c in self.cells if c.cell_type == "code")
        return {"markdown": md, "code": code, "total": len(self.cells)}


@dataclass
class NotebookDoc:
    path: str
    nbformat: str = ""
    title: str = ""
    chapters: list[str] = field(default_factory=list)
    cells: list[CellItem] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)

    def __post_init__(self):
        if not self.title:
            self.title = Path(self.path).stem

    # -- derived views -------------------------------------------------------

    def stats(self) -> dict[str, int]:
        md = sum(1 for c in self.cells if c.cell_type == "markdown")
        code = sum(1 for c in self.cells if c.cell_type == "code")
        return {
            "total": len(self.cells),
            "markdown": md,
            "code": code,
            "with_output": sum(1 for c in self.cells if c.output),
            "noise": sum(1 for c in self.cells if c.is_noise),
        }

    def noise_cells(self) -> list[CellItem]:
        return [c for c in self.cells if c.is_noise]

    def to_digest(self, max_output: int = 2000) -> str:
        """Compact structural digest for AI consumption."""
        s = self.stats()
        lines = [
            f"# {self.title} — 结构摘要",
            f"nbformat {self.nbformat} | 共 {s['total']} 个单元格 "
            f"({s['markdown']} 文本, {s['code']} 代码, {s['with_output']} 个有输出)",
            "",
        ]
        if self.chapters:
            lines.append(f"章节: {', '.join(self.chapters)}")
            lines.append("")
        lines.append("## 内容结构")
        for sec in self.sections:
            stats = sec.stats()
            rng = sec.cell_range
            rng_txt = f"单元格 {rng[0]}-{rng[1]}" if rng else "无内容"
            lines.append(
                f"- **{sec.label}** | {rng_txt} | {stats['markdown']} 文本, {stats['code']} 代码"
            )
            summary = self._section_summary(sec)
            if summary:
                lines.append(f"    要点: {summary}")
        lines.append("")
        noise = self.noise_cells()
        if noise:
            lines.append("## 噪音/跳过提示（生成教案或课程内容时跳过）")
            lines.extend(f"- 单元格 {c.index}: {self._noise_reason(c)}" for c in noise)
            lines.append("")
        lines.append(
            "提示: 使用 --format json 查看任意单元格的完整内容；"
            "代码单元格的 output 字段是可信的执行结果，可用作习题答案的基准。"
        )
        return "\n".join(lines)

    def _section_summary(self, sec: Section, limit: int = 120) -> str:
        for c in sec.cells:
            if c.cell_type != "markdown" or c.is_noise:
                continue
            text = _HTML_TAG_RE.sub(" ", c.source)
            text = _MATH_INLINE_RE.sub(" ", text)
            # drop heading lines — the section label already carries the title
            text = re.sub(r"(?m)^\s*#{1,6}\s+.*$", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
            if len(text) > 6:  # skip pure heading cells
                return text[:limit] + ("…" if len(text) > limit else "")
        return ""

    @staticmethod
    def _noise_reason(c: CellItem) -> str:
        if c.flags.get("is_symbol_table"):
            return "LaTeX 符号表"
        if c.flags.get("is_readme_noise"):
            return "粘贴的插件 README 页面"
        if c.flags.get("is_toc"):
            return "目录/跳转链接"
        if c.flags.get("is_setup"):
            return "环境安装命令 (!pip)"
        if c.flags.get("is_empty"):
            return "空单元格"
        return "噪音"

    def to_cell_payloads(self, include_noise: bool = True) -> list[dict]:
        """Cells in the learning app's ``Cell`` data format.

        {'cell_type': 'text', 'data': {'markdown': ...}} or
        {'cell_type': 'code', 'data': {'source': ..., 'output': ...}}.
        """
        payloads = []
        for c in self.cells:
            if not include_noise and c.is_noise:
                continue
            payload = cell_payload(c)
            if payload:
                payloads.append(payload)
        return payloads

    def to_json(self, max_output: int = 2000) -> dict:
        return {
            "path": self.path,
            "title": self.title,
            "nbformat": self.nbformat,
            "chapters": self.chapters,
            "stats": self.stats(),
            "sections": [
                {
                    "number": sec.number,
                    "title": sec.title,
                    "chapter": sec.chapter,
                    "cell_range": list(sec.cell_range) if sec.cell_range else None,
                    "cells": [c.to_dict(max_output) for c in sec.cells],
                }
                for sec in self.sections
            ],
        }


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _cell_headings(cell: dict) -> list[tuple[int, str]]:
    """Collect markdown / HTML headings in one cell, in source order."""
    headings: list[tuple[int, str]] = []
    if cell.get("cell_type") != "markdown":
        return headings
    text = _join_source(cell.get("source"))
    lines = text.split("\n")
    for line in lines:
        m = _MD_HEADING_RE.match(line.strip())
        if m:
            headings.append((len(m.group(1)), m.group(2).strip()))
        else:
            for hm in _HTML_HEADING_RE.finditer(line):
                headings.append((int(hm.group(1)), _HTML_TAG_RE.sub("", hm.group(2)).strip()))
    return headings


def cell_payload(c: CellItem) -> dict | None:
    """Map one parsed cell to the learning app's ``Cell`` data format.

    Returns None for cells that should never be imported (empty/stray
    marker cells). Noise cells are the caller's choice via ``include_noise``.
    """
    if c.flags.get("is_empty"):
        return None
    if c.cell_type == "markdown":
        return {"cell_type": "text", "data": {"markdown": c.source}}
    if c.cell_type == "code":
        return {
            "cell_type": "code",
            "data": {
                "source": c.source,
                "output": c.output,
                "execution_count": c.execution_count or 0,
                "status": "success" if c.output and not c.error else "pending",
            },
        }
    return None


def parse_notebook(path: str | Path, max_output: int = 2000) -> NotebookDoc:
    """Parse an .ipynb file into a :class:`NotebookDoc`."""
    path = str(path)
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if "cells" not in raw:
        raise ValueError(f"{path}: not a valid .ipynb file (missing 'cells')")

    doc = NotebookDoc(
        path=path,
        nbformat=f"{raw.get('nbformat', '')}.{raw.get('nbformat_minor', '')}",
    )
    for i, cell in enumerate(raw.get("cells", [])):
        cell_type = cell.get("cell_type", "markdown")
        source = _join_source(cell.get("source"))
        output, error = ("", "")
        if cell_type == "code":
            source = _strip_code_artifact(source)
            output, error = _extract_output(cell.get("outputs", []), max_output)
        flags = _classify_noise(source)
        if cell_type == "code" and source.lstrip().startswith("!"):
            flags["is_setup"] = True
        doc.cells.append(
            CellItem(
                index=i,
                cell_type=cell_type,
                source=source,
                output=output,
                error=error,
                execution_count=cell.get("execution_count") or 0,
                headings=_cell_headings(cell),
                flags=flags,
            )
        )

    doc.chapters, doc.sections = _build_structure(doc.cells)
    for cell in doc.cells:
        if cell.first_heading and _CHAPTER_RE.match(cell.first_heading[1]):
            doc.title = cell.first_heading[1].strip()
            break
    return doc


def _build_structure(
    cells: list[CellItem],
) -> tuple[list[str], list[Section]]:
    """Split cells into chapters and lesson-level sections.

    A chapter heading starts a new chapter AND a new intro section; a
    ``X.Y`` heading starts a new lesson section; ``X.Y.Z`` headings stay
    inside the current lesson.
    """
    chapters: list[str] = []
    sections: list[Section] = []
    current_chapter = ""
    current: Section | None = None

    def start_section(number: str, title: str):
        nonlocal current
        current = Section(number=number, title=title, chapter=current_chapter)
        sections.append(current)

    start_section("", "导论")
    for cell in cells:
        heading = cell.first_heading
        if heading:
            level, text = heading
            if _CHAPTER_RE.match(text):
                chapter_title = text.strip()
                if chapter_title not in chapters:
                    chapters.append(chapter_title)
                current_chapter = chapter_title
                # a chapter heading opens a new intro section (cells before
                # the first X.Y heading belong to the chapter intro)
                start_section("", "导论")
            elif _SECTION_RE.match(text) and not _SUBSECTION_RE.match(text):
                m = _SECTION_RE.match(text)
                start_section(f"{m.group(1)}.{m.group(2)}", m.group(3).strip())
        assert current is not None
        current.cells.append(cell)

    # Drop trailing empty sections
    sections = [s for s in sections if s.cells]
    return chapters, sections


# ---------------------------------------------------------------------------
# PowerPoint-derived slide-text materials (.slides.txt)
# ---------------------------------------------------------------------------

_SLIDE_RE = re.compile(r"^幻灯片\s*(\d+)\s*$")
_NOTES_RE = re.compile(r"^\[备注\]\s*$")
_SLIDES_SUFFIX = ".slides.txt"


def parse_slides_txt(path: str | Path, max_output: int = 2000) -> NotebookDoc:
    """Parse a ``.slides.txt`` companion (PowerPoint text extraction) into a
    :class:`NotebookDoc`.

    Layout (written by ``scripts/convert_classlib_ppts.ps1``)::

        幻灯片 1
        <slide text lines>
        [备注]
        <speaker notes, when present>

    Each slide becomes one :class:`Section` (number = slide index) holding a
    single markdown cell; speaker notes are appended to the cell. Empty and
    symbol-only slides are *flagged* (noise), not dropped — same policy as
    notebook noise cells.
    """
    path = str(path)
    text = Path(path).read_text(encoding="utf-8")

    slides: list[tuple[str, str, str]] = []  # (number, title, body)
    number = ""
    title = ""
    lines: list[str] = []

    def flush() -> None:
        nonlocal number, title
        if number:
            slides.append((number, title, "\n".join(lines).strip()))
            number = ""
            title = ""
            lines.clear()

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        m = _SLIDE_RE.match(line)
        if m:
            flush()
            number = m.group(1)
            title = ""
            lines = []
            continue
        if not number:
            continue
        if _NOTES_RE.match(line):
            lines.append(line)
            continue
        if not title and line.strip():
            title = line.strip()
            lines.append(line)
        elif lines and line.strip():
            lines.append(line)
        elif lines:
            lines.append(line)  # keep blank lines inside the slide body
    flush()

    doc = NotebookDoc(
        path=path,
        nbformat="slides",
        title=re.sub(r"\.slides\.txt$", "", Path(path).name),
    )
    for i, (num, slide_title, body) in enumerate(slides):
        flags = _classify_noise(body)
        cell = CellItem(index=i, cell_type="markdown", source=body, flags=flags)
        doc.cells.append(cell)
        doc.sections.append(
            Section(number=num, title=slide_title or f"幻灯片 {num}", cells=[cell])
        )
    return doc


# ---------------------------------------------------------------------------
# Course outline materials (教学大纲, .docx)
# ---------------------------------------------------------------------------

_DOCX_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

_OUTLINE_SECTIONS: tuple[tuple[str, re.Pattern], ...] = (
    ("teaching", re.compile(r"^\d+\s*[.、]\s*课程教学内容及要求")),
    ("practice", re.compile(r"^\d+\s*[.、]\s*课内实践教学内容及要求")),
    ("hours", re.compile(r"^\d+\s*[.、]\s*学时分配")),
    ("ideology", re.compile(r"^课程思政教学设计")),
    ("assessment", re.compile(r"^\d+\s*[.、]\s*考核方式及成绩评定")),
    ("reform", re.compile(r"^\d+\s*[.、]\s*课程改革标识简要说明")),
    ("knowledge_graph", re.compile(r"^\d+\s*[.、]\s*课程知识图谱")),
    ("goals", re.compile(r"^(?:[0-9一二三四五六七八九十]+\s*[.、]\s*)?课程教学目标$")),
)

_OUTLINE_KV_RE = re.compile(r"^(.{1,20}?)[：:]\s*(.*)$")
_OUTLINE_SUB_RE = re.compile(r"^\s*(\d+)\s*[.、]\s*\*{1,2}(.+?)\*{1,2}\s*$")
_OUTLINE_BULLET_RE = re.compile(r"^\s*[-•]\s+(.+)$")


def _outline_section_for(text: str) -> str | None:
    for name, pattern in _OUTLINE_SECTIONS:
        if pattern.match(text):
            return name
    return None


def _docx_ptext(p, w: str) -> str:
    return "".join(t.text or "" for t in p.iter(f"{w}t"))


def _docx_cell_text(tc, w: str) -> str:
    return "\n".join(_docx_ptext(p, w) for p in tc.iter(f"{w}p"))


def _outline_cells(rows: list[list[str]]) -> list[list[str]]:
    return [[re.sub(r"\s+", " ", c).strip() for c in row] for row in rows]


def _outline_teaching_rows(rows: list[list[str]]) -> list["OutlineRow"]:
    """Rows of the 教学内容/实践教学内容 tables (序号|内容|预期|方式|学时|目标)."""
    out: list[OutlineRow] = []
    for cells in _outline_cells(rows):
        if not any(cells) or not cells[0]:
            continue
        if cells[0] == "序号" and len(cells) >= 6:
            continue
        if len(cells) >= 6:
            out.append(
                OutlineRow(
                    index=cells[0], content=cells[1], expectations=cells[2],
                    methods=cells[3], hours=cells[4], objectives=cells[5],
                )
            )
        elif len(cells) >= 2:
            out.append(
                OutlineRow(index=cells[0], content=" ".join(cells[1:]))
            )
    return out


def _outline_support_rows(rows: list[list[str]]) -> list[dict]:
    """Rows of the 教学目标↔毕业要求支撑表 (序号|目标|指标点|指标点内容)."""
    out: list[dict] = []
    for cells in _outline_cells(rows):
        if not any(cells) or cells[0] in ("序号", ""):
            continue
        if len(cells) >= 4:
            out.append(
                {
                    "index": cells[0],
                    "goal": cells[1],
                    "indicator": cells[2],
                    "indicator_text": cells[3],
                }
            )
        elif len(cells) >= 2:
            out.append(
                {"index": cells[0], "goal": cells[1], "indicator": "", "indicator_text": ""}
            )
    return out


def _outline_plain_rows(rows: list[list[str]]) -> list[list[str]]:
    """Generic table: normalized cells, header (序号) and empty rows dropped."""
    out: list[list[str]] = []
    for cells in _outline_cells(rows):
        if not any(cells):
            continue
        if cells[0] == "序号":
            continue
        out.append(cells)
    return out


def _outline_reform_rows(rows: list[list[str]]) -> list[list[str]]:
    """Rows of the 课程改革标识 table (header row has no 序号 column)."""
    out: list[list[str]] = []
    for cells in _outline_cells(rows):
        if not any(cells):
            continue
        if cells[0] == "学科交叉课程":
            continue
        if len(cells) >= 3 and "名称" in cells[1] and "方式" in cells[2]:
            continue
        out.append(cells)
    return out


@dataclass
class OutlineRow:
    """One chapter (教学内容表) or practice item (课内实践表) row."""

    index: str
    content: str = ""
    expectations: str = ""
    methods: str = ""
    hours: str = ""
    objectives: str = ""

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "content": self.content,
            "expectations": self.expectations,
            "methods": self.methods,
            "hours": self.hours,
            "objectives": self.objectives,
        }


@dataclass
class OutlineDoc:
    """Structured course outline (教学大纲) for AI-driven course generation."""

    path: str
    title: str = ""
    meta: dict = field(default_factory=dict)
    textbooks: list[str] = field(default_factory=list)
    goals: list[str] = field(default_factory=list)
    goal_support: list[dict] = field(default_factory=list)
    teaching: list[OutlineRow] = field(default_factory=list)
    practice: list[OutlineRow] = field(default_factory=list)
    hours_table: list[list[str]] = field(default_factory=list)
    ideology: list[list[str]] = field(default_factory=list)
    assessment_text: list[str] = field(default_factory=list)
    assessment_tables: list[list[list[str]]] = field(default_factory=list)
    reform: list[list[str]] = field(default_factory=list)
    kg_structures: list[dict] = field(default_factory=list)  # {name, blocks}

    def __post_init__(self):
        if not self.title:
            self.title = Path(self.path).stem

    # -- derived views -------------------------------------------------------

    def _excerpt(self, text: str, limit: int) -> str:
        text = re.sub(r"\s+", " ", text).strip()
        return text[:limit] + ("…" if len(text) > limit else "")

    def to_digest(self, max_output: int = 2000) -> str:
        """Compact outline digest for AI consumption (course generation)."""
        lines = [f"# {self.title} — 教学大纲摘要", ""]
        meta_items = []
        for key in ("课程编号", "学分", "总学时", "课程性质", "课程类型", "适应对象"):
            if self.meta.get(key):
                meta_items.append(f"{key} {self.meta[key]}")
        if meta_items:
            lines.append("课程信息: " + " | ".join(meta_items))
        if self.meta.get("先修课程"):
            lines.append("先修课程: " + self.meta["先修课程"])
        if self.meta.get("课程改革标识"):
            lines.append("课程改革标识: " + self._excerpt(self.meta["课程改革标识"], 120))
        if self.textbooks:
            lines.append("教材及参考书: " + "; ".join(self.textbooks))
        lines.append("")

        if self.goals:
            lines.append(f"## 课程概述与教学目标（{len(self.goals)} 段）")
            for goal in self.goals:
                lines.append(f"- {self._excerpt(goal, 90)}")
            for s in self.goal_support:
                indicator = s.get("indicator") or ""
                suffix = f"（支撑毕业要求指标点 {indicator}）" if indicator else ""
                lines.append(f"- 目标{s.get('index', '')}: {self._excerpt(s.get('goal', ''), 90)}{suffix}")
            lines.append("")

        if self.teaching:
            lines.append(f"## 课程教学内容及要求（{len(self.teaching)} 章）")
            for row in self.teaching:
                lines.append(
                    f"- 第{row.index}章 | 学时 {row.hours} | 支撑 {row.objectives or '-'} | {self._excerpt(row.methods, 40)}"
                )
                lines.append(f"    内容: {self._excerpt(row.content, 100)}")
                if row.expectations:
                    lines.append(f"    预期: {self._excerpt(row.expectations, 100)}")
            lines.append("")

        if self.practice:
            lines.append(f"## 课内实践教学内容及要求（{len(self.practice)} 项）")
            for row in self.practice:
                lines.append(
                    f"- 实践{row.index} | 学时 {row.hours} | {self._excerpt(row.methods, 30)} | 支撑 {row.objectives or '-'}"
                )
                lines.append(f"    内容: {self._excerpt(row.content, 100)}")
            lines.append("")

        if self.hours_table:
            lines.append("## 学时分配")
            for row in self.hours_table:
                lines.append("  " + " | ".join(c for c in row if c))
            lines.append("")

        if self.ideology:
            lines.append(f"## 课程思政教学设计（{len(self.ideology)} 条）")
            for row in self.ideology:
                if row:
                    goal = row[1] if len(row) > 1 and row[1] else row[0]
                    chapters = row[2] if len(row) > 2 else "-"
                    lines.append(f"- {goal}: 章节 {chapters}")
            lines.append("")

        if self.assessment_text or self.assessment_tables:
            lines.append("## 考核方式及成绩评定")
            for t in self.assessment_text:
                if "考核方式" in t or "成绩评定" in t:
                    lines.append(t)
            for tbl in self.assessment_tables:
                for row in tbl:
                    lines.append("  " + " | ".join(c for c in row if c))
            lines.append("")

        if self.reform:
            lines.append("## 课程改革标识简要说明")
            for row in self.reform:
                lines.append("  " + " | ".join(c for c in row if c))
            lines.append("")

        if self.kg_structures:
            lines.append(f"## 课程知识图谱（{len(self.kg_structures)} 个结构形式）")
            for struct in self.kg_structures:
                blocks = ", ".join(
                    f"{b['title']}({len(b['items'])})" for b in struct.get("blocks", [])
                )
                lines.append(f"- {struct['name']}: {blocks}")
            lines.append("")

        lines.append(
            "提示: 使用 --format json 查看完整内容。建课时以「课程教学内容及要求」表为章节骨架、"
            "「学时分配」表核定各章学时、知识图谱条目为知识点素材、课程思政表为思政融入点。"
        )
        return "\n".join(lines)

    def to_sections(self) -> list[Section]:
        """Synthesize notebook-style sections from the outline's teaching table.

        One :class:`Section` per chapter row (title = the chapter topic, cells
        = content + expectations) so the grounding chain
        (``find_related_sections``) can treat an uploaded outline exactly like
        a notebook — no special-casing downstream.
        """
        sections: list[Section] = []
        for row in self.teaching:
            title = self._excerpt(row.content, 60) or f"第{row.index}章"
            body = "\n".join(
                part for part in (
                    f"内容：{row.content}",
                    f"学生学习预期：{row.expectations}" if row.expectations else "",
                    f"教学方式：{row.methods}" if row.methods else "",
                    f"支撑课程教学目标：{row.objectives}" if row.objectives else "",
                ) if part
            )
            cell = CellItem(
                index=int(row.index or 0),
                cell_type="markdown",
                source=body,
                flags={},
            )
            sections.append(
                Section(number=row.index, title=title,
                         chapter=f"第{row.index}章", cells=[cell])
            )
        return sections

    def to_json(self, max_output: int = 2000) -> dict:
        return {
            "path": self.path,
            "title": self.title,
            "meta": self.meta,
            "textbooks": self.textbooks,
            "goals": self.goals,
            "goal_support": self.goal_support,
            "teaching": [row.to_dict() for row in self.teaching],
            "practice": [row.to_dict() for row in self.practice],
            "hours_table": self.hours_table,
            "ideology": self.ideology,
            "assessment_text": self.assessment_text,
            "assessment_tables": self.assessment_tables,
            "reform": self.reform,
            "knowledge_graph": self.kg_structures,
        }


def parse_outline_docx(path: str | Path) -> OutlineDoc:
    """Parse a course outline (.docx 教学大纲) into an :class:`OutlineDoc`.

    Word stores the document as ``word/document.xml`` inside a zip; this
    parser walks paragraphs and tables in document order and bucketizes them
    by the outline's own section headings (``2.课程教学内容及要求``,
    ``3.课内实践教学内容及要求``, ``4.学时分配``, ``课程思政教学设计``,
    ``6.考核方式及成绩评定``, ``7.课程改革标识简要说明``, ``8.课程知识图谱``).
    Metadata key-value lines (``课程名称：…`` etc.) before the first section
    are collected into ``meta``/``textbooks``.
    """
    path = str(path)
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    w = f"{{{_DOCX_NS}}}"
    root = ET.fromstring(xml)
    body = root.find(f"{w}body")
    if body is None:
        raise ValueError(f"{path}: not a valid .docx (missing w:body)")

    items: list[tuple[str, object]] = []
    for el in body:
        if el.tag == f"{w}p":
            items.append(("p", _docx_ptext(el, w)))
        elif el.tag == f"{w}tbl":
            rows = [
                [_docx_cell_text(tc, w) for tc in tr.findall(f"{w}tc")]
                for tr in el.findall(f"{w}tr")
            ]
            items.append(("tbl", rows))

    doc = OutlineDoc(path=path)
    section = "meta"
    after_textbooks = False
    for kind, payload in items:
        if kind == "p":
            text = str(payload).strip()
            if not text:
                continue
            new_sec = _outline_section_for(text)
            if new_sec:
                section = new_sec
                after_textbooks = False
                continue
            if section == "meta":
                m = _OUTLINE_KV_RE.match(text)
                key = re.sub(r"\s+", "", m.group(1)) if m else ""
                if key.endswith("教材及参考书"):  # also covers the 议教材 typo variant
                    key = "教材及参考书"
                if key == "教材及参考书":
                    after_textbooks = True
                    value = (m.group(2) or "").lstrip("：: ").strip()
                    if value:
                        doc.textbooks.append(value)
                    continue
                if after_textbooks and not key:
                    doc.textbooks.append(text)
                    continue
                after_textbooks = False
                if key:
                    doc.meta[key] = (m.group(2) or "").lstrip("：: ").strip()
                elif (
                    not doc.title or doc.title == Path(path).stem
                ) and not m and len(text) > 1:
                    doc.title = text
            elif section == "goals":
                if "见下表" in text or "支撑关系" in text:
                    continue
                doc.goals.append(text)
            elif section == "knowledge_graph":
                sub = _OUTLINE_SUB_RE.match(text)
                bullet = _OUTLINE_BULLET_RE.match(text)
                if sub:
                    if doc.kg_structures:
                        doc.kg_structures[-1].setdefault("blocks", []).append(
                            {"title": sub.group(2).strip(), "items": []}
                        )
                elif bullet:
                    if doc.kg_structures and doc.kg_structures[-1].get("blocks"):
                        doc.kg_structures[-1]["blocks"][-1]["items"].append(
                            bullet.group(1).strip()
                        )
                elif len(text) > 1 and not _OUTLINE_KV_RE.match(text):
                    # signature lines (制定者：/课程负责人：/制定日期：) are kv-like
                    doc.kg_structures.append({"name": text, "blocks": []})
            elif section == "assessment":
                doc.assessment_text.append(text)
        else:  # table
            rows = payload
            if section == "goals":
                doc.goal_support = _outline_support_rows(rows)
            elif section == "teaching":
                doc.teaching = _outline_teaching_rows(rows)
            elif section == "practice":
                doc.practice = _outline_teaching_rows(rows)
            elif section == "hours":
                doc.hours_table = _outline_plain_rows(rows)
            elif section == "ideology":
                doc.ideology = _outline_plain_rows(rows)
            elif section == "assessment":
                doc.assessment_tables.append(_outline_plain_rows(rows))
            elif section == "reform":
                doc.reform = _outline_reform_rows(rows)
    return doc


def parse_material(path: str | Path, max_output: int = 2000) -> NotebookDoc | OutlineDoc:
    """Dispatch to the right parser by file suffix.

    ``.ipynb`` → :func:`parse_notebook`; ``.slides.txt`` (PowerPoint text
    extraction written by ``scripts/convert_classlib_ppts.ps1``) →
    :func:`parse_slides_txt`; ``.docx`` (课程教学大纲) →
    :func:`parse_outline_docx`. Anything else raises ``ValueError``.
    """
    p = str(path)
    if p.endswith(".ipynb"):
        return parse_notebook(p, max_output=max_output)
    if p.endswith(_SLIDES_SUFFIX):
        return parse_slides_txt(p, max_output=max_output)
    if p.lower().endswith(".docx"):
        return parse_outline_docx(p)
    raise ValueError(
        f"{p}: unsupported material (expected .ipynb, .slides.txt or .docx)"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to a legacy ANSI codepage (e.g. GBK) for
    # piped stdout; force UTF-8 so Chinese content survives the pipe.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    parser = argparse.ArgumentParser(
        description=(
            "Parse teaching material for AI/content-generation use: Jupyter "
            "notebooks (.ipynb), PowerPoint-derived slide text (.slides.txt) "
            "or course outlines (.docx 教学大纲)."
        )
    )
    parser.add_argument(
        "file", help="path to the .ipynb, .slides.txt or .docx file"
    )
    parser.add_argument(
        "--format",
        choices=["digest", "json", "sections", "cells"],
        default="digest",
        help="output format (default: digest)",
    )
    parser.add_argument(
        "--max-output", type=int, default=2000, help="truncate code output at N chars"
    )
    parser.add_argument(
        "--include-noise",
        action="store_true",
        help="include noise cells in cells/sections output",
    )
    args = parser.parse_args(argv)

    try:
        doc = parse_material(args.file, max_output=args.max_output)
    except (OSError, ValueError, json.JSONDecodeError, zipfile.BadZipFile) as e:
        print(f"解析失败: {e}", file=sys.stderr)
        return 1

    if args.format in ("sections", "cells") and isinstance(doc, OutlineDoc):
        print("解析失败: 教学大纲(.docx)不支持该输出格式（仅 digest/json）", file=sys.stderr)
        return 1

    if args.format == "digest":
        print(doc.to_digest(max_output=args.max_output))
    elif args.format == "json":
        print(json.dumps(doc.to_json(args.max_output), ensure_ascii=False, indent=2))
    elif args.format == "sections":
        assert isinstance(doc, NotebookDoc)
        print(
            json.dumps(
                [
                    {
                        "chapter": s.chapter,
                        "number": s.number,
                        "title": s.title,
                        "cell_range": list(s.cell_range) if s.cell_range else None,
                        "stats": s.stats(),
                        "cells": [c.to_dict(args.max_output) for c in s.cells],
                    }
                    for s in doc.sections
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.format == "cells":
        assert isinstance(doc, NotebookDoc)
        print(
            json.dumps(
                doc.to_cell_payloads(include_noise=args.include_noise),
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
