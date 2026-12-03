"""
Tool definitions that let the project's AI (chat assistant, and future
agents) use the notebook-reader capability: listing ClassLib materials,
reading a notebook's structure, or fetching one section's content.

These are the in-app counterpart of the Claude Code skill
``.claude/skills/notebook-reader``: both sit on top of the shared parser
``apps.core.notebook_parser``.

Safety model: tools are fixed server-side functions. The model only picks a
tool name + arguments from the schemas in ``TOOL_SCHEMAS``; execution stays
in our code with:

- filename whitelisting (must be an actual file inside ClassLib — no path
  traversal, no arbitrary files),
- size-capped results,
- noise cells (symbol tables, README pages, !pip cells, TOC links) excluded.
"""

import json
import logging
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.conf import settings

from apps.core.notebook_parser import NotebookDoc, parse_material

logger = logging.getLogger(__name__)

#: Max chars of tool result content handed back to the model.
MAX_RESULT_CHARS = 8000
#: Max chars of a single cell's source inside a section result.
MAX_CELL_CHARS = 1500

TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "name": "list_notebooks",
        "description": (
            "列出可用的教学资料：① ClassLib 素材（notebook 与 PPT 课件转文本）；"
            "② 平台课程库中已发布的课程（含各课程单元结构概览）。当学生问"
            "'有什么资料/课程'或不确定该查哪份资料时，先调用此工具。"
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_notebook_digest",
        "description": (
            "查看指定 ClassLib 素材的结构摘要：章节、各小节标题与要点、单元格统计、噪音提示。"
            "回答'这本 notebook 讲什么/包含哪些内容'类问题时调用。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "notebook 文件名，例如 第一课_基本数据结构.ipynb（先用 list_notebooks 获取准确文件名）",
                }
            },
            "required": ["filename"],
        },
    },
    {
        "name": "get_notebook_section",
        "description": (
            "读取指定 notebook 中某一节的完整内容：文本讲解、代码单元格及其历史执行输出。"
            "回答具体知识点问题（如'1.2 节讲了哪些数据类型'、'这个例子的运行结果是什么'）"
            "时必须先调用此工具，基于返回的真实内容回答，不要凭记忆编造。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "notebook 文件名，例如 第一课_基本数据结构.ipynb",
                },
                "section": {
                    "type": "string",
                    "description": "节编号或标题，例如 '1.2' 或 '标准数据类型'；'导论' 表示正式小节之前的内容",
                },
            },
            "required": ["filename", "section"],
        },
    },
    {
        "name": "get_course_digest",
        "description": (
            "查看平台课程库中一门已发布课程的结构摘要：简介、章节与课程单元列表"
            "（含每单元的单元格统计）。回答'这门课讲什么/包含哪些内容'类问题时调用。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "course": {
                    "type": "string",
                    "description": "课程标题，例如 离散微分几何（先用 list_notebooks 获取准确课程名）",
                },
            },
            "required": ["course"],
        },
    },
    {
        "name": "get_course_section",
        "description": (
            "读取平台课程库中一门已发布课程的某一课程单元的完整内容：文本讲解与代码示例。"
            "回答该课程的具体知识点问题（如'这门课的 XX 单元讲了什么'）时必须先调用此工具，"
            "基于返回的真实内容回答，不要凭记忆编造。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "course": {
                    "type": "string",
                    "description": "课程标题，例如 离散微分几何（先用 list_notebooks 获取准确课程名）",
                },
                "lesson": {
                    "type": "string",
                    "description": "课程单元编号或标题，例如 '3' 或 '曲面上的曲率'",
                },
            },
            "required": ["course", "lesson"],
        },
    },
]


# ---------------------------------------------------------------------------
# Tool executors
# ---------------------------------------------------------------------------


def _classlib_dir() -> str:
    return os.path.join(settings.BASE_DIR, "ClassLib")


def _iter_classlib_notebooks():
    """Yield (display_name, full_path) for every readable material under
    ClassLib/: ``.ipynb`` notebooks and PowerPoint-derived ``.slides.txt``
    companions (written by ``scripts/convert_classlib_ppts.ps1``).

    ClassLib is organized as <category>/<file> (categories make it easy to
    add new material series); display_name is the path relative to ClassLib
    with forward slashes — e.g. 'Python基础程序设计/第一课.ipynb', and for
    slide text the backing .ppt name is shown: '钢结构/01.ppt'.
    """
    classlib_dir = _classlib_dir()
    if not os.path.isdir(classlib_dir):
        return
    for root, dirs, files in os.walk(classlib_dir):
        dirs.sort()
        for filename in sorted(files):
            if filename.endswith(".ipynb"):
                display_rel = filename
            elif filename.endswith(".slides.txt"):
                # display under its .ppt/.pptx name — the material identity
                display_rel = filename[: -len(".slides.txt")]
            else:
                continue
            full_path = os.path.join(root, filename)
            rel_dir = os.path.relpath(root, classlib_dir).replace(os.sep, "/")
            display = f"{rel_dir}/{display_rel}" if rel_dir != "." else display_rel
            yield display, full_path


def _resolve_notebook(filename: str) -> Optional[str]:
    """Whitelist-resolve a material name inside ClassLib.

    Accepts ``.ipynb`` names, and ``.ppt``/``.pptx`` names backed by a
    ``.slides.txt`` companion; a bare basename (unique match required) or a
    category-relative display name like 'Python基础程序设计/第一课.ipynb'
    or '钢结构/01.ppt'. Rejects anything that is not an actual material
    inside ClassLib (blocks ``../`` traversal and arbitrary file reads).
    """
    if not filename:
        return None
    if filename.endswith(".slides.txt"):
        filename = filename[: -len(".slides.txt")]
    elif not filename.endswith((".ipynb", ".ppt", ".pptx")):
        return None
    normalized = filename.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None

    classlib_dir = _classlib_dir()
    candidates = {display: path for display, path in _iter_classlib_notebooks()}
    if len(parts) == 1:
        matches = [path for display, path in candidates.items()
                   if display.rsplit("/", 1)[-1] == parts[0]]
        if len(matches) != 1:
            return None  # ambiguous or missing — caller reports not found
        path = matches[0]
    else:
        path = candidates.get("/".join(parts))
        if path is None:
            return None

    # Defense in depth: the resolved path must really live under ClassLib.
    try:
        if os.path.realpath(path).startswith(os.path.realpath(classlib_dir)):
            return path
    except OSError:
        pass
    return None


def _section_error(doc: NotebookDoc, section: str) -> Dict[str, Any]:
    return {
        "error": f"未找到节 '{section}'",
        "available_sections": [s.label for s in doc.sections],
    }


def _platform_courses():
    """Published platform courses (the in-app course library) — the DB
    counterpart of ClassLib materials. Drafts are never exposed: the chat
    assistant serves students, who must not see unpublished content.

    Defensive: DB-unavailable contexts (SimpleTestCase, mid-migrate) return
    [] — material listing must never fail because of the course table."""
    from apps.learning.models import Course

    try:
        return list(Course.objects.filter(is_published=True)
                    .prefetch_related('chapters__lessons__cells')
                    .order_by('-created_at'))
    except Exception as e:  # pragma: no cover — no DB in SimpleTestCase
        logger.warning('platform course listing unavailable: %s', e)
        return []


def _course_lessons(course) -> list:
    """Ordered (chapter, lesson) rows for a course (prefetch-friendly)."""
    rows = []
    for chapter in course.chapters.order_by('order', 'id'):
        for lesson in chapter.lessons.order_by('order', 'id'):
            rows.append((chapter, lesson))
    return rows


def _resolve_course(name: str):
    """Resolve a published course by title (exact) or slug; accepts the
    '平台课程/<title>' display prefix from list_notebooks. None when not
    found or unpublished (assistant must never read drafts)."""
    from apps.learning.models import Course

    if not name:
        return None
    key = name.strip()
    if key.startswith('平台课程/'):
        key = key[len('平台课程/'):].strip()
    course = (Course.objects.filter(is_published=True, title=key)
              .prefetch_related('chapters__lessons__cells').first()
              or Course.objects.filter(is_published=True, slug=key)
              .prefetch_related('chapters__lessons__cells').first())
    return course


def list_platform_courses() -> list:
    """Published courses with their lesson overviews (assistant-facing)."""
    courses = []
    for course in _platform_courses():
        lessons = _course_lessons(course)
        cell_stats = {'markdown': 0, 'code': 0}
        for _chapter, lesson in lessons:
            for cell in lesson.cells.all():
                cell_stats[cell.cell_type] = cell_stats.get(cell.cell_type, 0) + 1
        courses.append({
            'filename': f'平台课程/{course.title}',
            'title': course.title,
            'kind': 'course',
            'stats': {
                'total': len(lessons),
                'markdown': cell_stats['markdown'],
                'code': cell_stats['code'],
                'with_output': 0,
                'noise': 0,
            },
            'sections': [
                f'{index}. {lesson.title}（{chapter.title}）'
                for index, (chapter, lesson) in enumerate(lessons, start=1)
            ][:50],
        })
    return courses


def get_course_digest(course: str) -> Dict[str, Any]:
    course_obj = _resolve_course(course)
    if course_obj is None:
        return {"error": f"找不到已发布课程：{course}（先用 list_notebooks 查询可用的课程名；草稿课程不对外）"}
    lessons = _course_lessons(course_obj)
    lines = [
        f"# {course_obj.title} — 平台课程结构摘要",
        f"共 {len(lessons)} 个课程单元",
    ]
    if course_obj.description:
        lines.append(f"课程简介：{course_obj.description}")
    lines.append("")
    lines.append("## 课程单元")
    for index, (chapter, lesson) in enumerate(lessons, start=1):
        stats = {'markdown': 0, 'code': 0}
        for cell in lesson.cells.all():
            stats[cell.cell_type] = stats.get(cell.cell_type, 0) + 1
        lines.append(
            f"- **{index}. {lesson.title}**（{chapter.title}）"
            f" | {stats['markdown']} 文本, {stats['code']} 代码")
        if lesson.description:
            lines.append(f"    说明: {lesson.description}")
    # 工程案例（申报书批次③·D1）：助手可见案例清单
    cases = list(course_obj.engineering_cases.all()[:20])
    if cases:
        lines.append("")
        lines.append("## 工程案例")
        for case in cases:
            lines.append(f"- {case.title}：{case.description}")
    return {"digest": "\n".join(lines)[:MAX_RESULT_CHARS]}


def get_course_section(course: str, lesson: str) -> Dict[str, Any]:
    course_obj = _resolve_course(course)
    if course_obj is None:
        return {"error": f"找不到已发布课程：{course}（先用 list_notebooks 查询可用的课程名；草稿课程不对外）"}
    lessons = _course_lessons(course_obj)
    target = None
    for index, (chapter, lesson_obj) in enumerate(lessons, start=1):
        if (str(index) == str(lesson).strip()
                or lesson_obj.title == lesson.strip()
                or lesson.strip() in lesson_obj.title):
            target = (chapter, lesson_obj, index)
            break
    if target is None:
        return {
            "error": f"未找到课程单元 '{lesson}'",
            "available_sections": [
                f'{i}. {lsn.title}' for i, (_c, lsn) in enumerate(lessons, start=1)
            ][:50],
        }
    chapter, lesson_obj, index = target
    parts = [f"单元：{index}. {lesson_obj.title}（章节：{chapter.title}）"]
    for cell in lesson_obj.cells.order_by('order'):
        if cell.cell_type == 'text':
            markdown = (cell.data or {}).get('markdown', '') or ''
            parts.append(f"[讲解]\n{markdown[:MAX_CELL_CHARS]}")
        elif cell.cell_type == 'code':
            source = (cell.data or {}).get('source', '') or ''
            parts.append(f"[代码示例]\n{source[:MAX_CELL_CHARS]}")
        else:
            caption = (cell.data or {}).get('caption', '') or ''
            if caption:
                parts.append(f"[{cell.cell_type}]\n{caption[:MAX_CELL_CHARS]}")
    return {"section": "\n\n".join(parts)[:MAX_RESULT_CHARS]}


def list_notebooks() -> Dict[str, Any]:
    """List ClassLib materials (notebooks + PPT-derived slide text) with a
    per-material section overview, PLUS the published platform courses."""
    notebooks = []
    for display, full_path in _iter_classlib_notebooks():
        try:
            doc = parse_material(full_path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        notebooks.append(
            {
                "filename": display,
                "title": doc.title,
                "kind": "slides" if full_path.endswith(".slides.txt") else "notebook",
                "stats": doc.stats(),
                "sections": [s.label for s in doc.sections],
            }
        )
    return {"notebooks": notebooks, "courses": list_platform_courses()}


def get_notebook_digest(filename: str) -> Dict[str, Any]:
    path = _resolve_notebook(filename)
    if path is None:
        return {"error": f"找不到素材：{filename}（先用 list_notebooks 查询可用的文件名）"}
    doc = parse_material(path)
    digest = doc.to_digest()
    return {"digest": digest[:MAX_RESULT_CHARS]}


def _render_section(target) -> str:
    """Render one section's cells (source + output) as compact text."""
    parts = [f"节：{target.label}（共 {len(target.cells)} 个单元格）"]
    for cell in target.cells:
        if cell.is_noise:
            continue
        kind = "代码" if cell.cell_type == "code" else "讲解"
        header = f"[单元格 {cell.index} | {kind}"
        if cell.cell_type == "code" and cell.execution_count:
            header += f" | 执行次数 {cell.execution_count}"
        header += "]"
        body = cell.source[:MAX_CELL_CHARS]
        if cell.cell_type == "code" and cell.output:
            body += f"\n输出:\n{cell.output[:MAX_CELL_CHARS]}"
        if cell.cell_type == "code" and cell.error:
            body += f"\n报错:\n{cell.error[:MAX_CELL_CHARS]}"
        parts.append(f"{header}\n{body}")
    return "\n\n".join(parts)


def _section_content(doc: NotebookDoc, section: str) -> Optional[str]:
    """Resolve one section of ``doc`` by number/title/label and render it."""
    target = None
    for s in doc.sections:
        if s.number == section or s.title == section or s.label == section:
            target = s
            break
    if target is None:
        # allow loose title matching, e.g. section="标准数据类型" for "1.2 标准数据类型"
        for s in doc.sections:
            if section and (section in s.title or section in s.label):
                target = s
                break
    if target is None:
        return None
    return _render_section(target)


def get_notebook_section(filename: str, section: str) -> Dict[str, Any]:
    path = _resolve_notebook(filename)
    if path is None:
        return {"error": f"找不到素材：{filename}（先用 list_notebooks 查询可用的文件名）"}
    doc = parse_material(path)
    content = _section_content(doc, section)
    if content is None:
        return _section_error(doc, section)
    return {"section": content[:MAX_RESULT_CHARS]}


def course_source(course) -> str:
    """Grounding source for a course: the pinned ClassLib material first,
    an instructor-uploaded material second (as ``upload:<path>``),
    ``''`` = auto-match across the whole ClassLib library."""
    if getattr(course, 'classlib_source', ''):
        return course.classlib_source
    if getattr(course, 'uploaded_material', ''):
        return f"upload:{course.uploaded_material}"
    return ''


def find_related_sections(query: str, max_sections: int = 3,
                          max_chars: int = MAX_RESULT_CHARS,
                          source_notebook: Optional[str] = None) -> str:
    """Scan ClassLib notebooks (or an uploaded material) for sections related
    to ``query``.

    Used to auto-ground AI course generation in existing teaching material:
    returns the combined content of the best-matching sections ('' when
    nothing matches). Matching is a simple title/text overlap — good enough
    for Chinese teaching topics; deterministic and free.

    ``source_notebook`` pins the material source (a course's
    ``classlib_source``): only that notebook is scanned, which makes the
    grounding deterministic instead of best-effort across the library. An
    unresolvable name (deleted/renamed notebook) logs a warning and falls
    back to the full scan — never an error.

    A ``upload:<media-relative-path>`` value (a course's
    ``uploaded_material``) pins grounding to an instructor-uploaded file
    instead: .docx 大纲 (teaching rows become pseudo-sections via
    ``OutlineDoc.to_sections``), .ipynb 讲义 or a .slides.txt companion are
    all parsed with the shared parser. Path traversal is refused; an
    unreadable upload falls back to the full ClassLib scan.
    """
    if not query:
        return ''

    classlib_dir = _classlib_dir()
    if not os.path.isdir(classlib_dir):
        return ''

    # [(display, path, sections|None)] — sections None = parse lazily below.
    materials = None
    if source_notebook:
        if source_notebook.startswith('upload:'):
            rel = source_notebook[len('upload:'):]
            root = Path(settings.MEDIA_ROOT).resolve()
            abs_path = (root / rel.replace('/', os.sep)).resolve()
            if str(abs_path).startswith(str(root)) and abs_path.is_file():
                try:
                    doc = parse_material(str(abs_path))
                    sections = (doc.sections if isinstance(doc, NotebookDoc)
                                else doc.to_sections())
                    materials = [(f'upload:{rel}', str(abs_path), sections)]
                except (OSError, ValueError, json.JSONDecodeError,
                        zipfile.BadZipFile):
                    materials = None
            if materials is None:
                logger.warning(
                    'find_related_sections: upload source %r not readable — '
                    'falling back to a full ClassLib scan', source_notebook)
        else:
            path = _resolve_notebook(source_notebook)
            if path is None:
                logger.warning(
                    'find_related_sections: source_notebook %r not resolvable — '
                    'falling back to a full ClassLib scan', source_notebook)
            else:
                display = os.path.relpath(path, classlib_dir).replace(os.sep, '/')
                materials = [(display, path, None)]

    tokens = [t for t in re.split(r'[\s，,、。;；:：/\\|]+', query) if len(t) >= 2]
    candidates = []  # (score, label, content)

    scan = materials if materials is not None else (
        (display, path, None) for display, path in _iter_classlib_notebooks())
    for display, full_path, sections in scan:
        if sections is None:
            try:
                doc = parse_material(full_path)
                sections = (doc.sections if isinstance(doc, NotebookDoc)
                            else doc.to_sections())
            except (OSError, ValueError, json.JSONDecodeError,
                    zipfile.BadZipFile):
                continue
        for section in sections:
            if section.number == '':  # intro sections carry no topic
                continue
            score = 0
            if query in section.label or section.label in query:
                score += 5
            for token in tokens:
                if token in section.title:
                    score += 3
                elif section.title in token:
                    score += 2
            if score <= 0:
                # Title-only matching misses slide decks whose first line is
                # a chapter banner ("第 4 章 …") while the topic lives in the
                # body. Conservative body fallback, ranked below any title
                # hit: exact phrase +2, or every token present +1.
                body = "\n".join(c.source for c in section.cells)
                if query in body:
                    score += 2
                elif len(tokens) >= 2 and all(t in body for t in tokens):
                    score += 1
            if score <= 0:
                continue
            content = _render_section(section) or ''
            candidates.append((score, f'{display} · {section.label}', content))

    candidates.sort(key=lambda item: item[0], reverse=True)
    picked = candidates[:max_sections]
    if not picked:
        return ''

    parts = []
    for _score, label, content in picked:
        parts.append(f'【素材：{label}】\n{content}')
    return ('\n\n'.join(parts))[:max_chars]


TOOL_EXECUTORS = {
    "list_notebooks": list_notebooks,
    "get_notebook_digest": get_notebook_digest,
    "get_notebook_section": get_notebook_section,
    "get_course_digest": get_course_digest,
    "get_course_section": get_course_section,
}


def execute_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch a tool call coming from the model. Unknown tools → error."""
    executor = TOOL_EXECUTORS.get(name)
    if executor is None:
        return {"error": f"未知工具：{name}"}
    try:
        return executor(**arguments)
    except TypeError:
        return {"error": f"工具 {name} 的参数有误：{arguments}"}
