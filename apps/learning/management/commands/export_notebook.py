"""
Export a lesson's cells to JSON (cell-payload format), Markdown, Jupyter
notebook (.ipynb), PDF (reportlab 纯文本排版) or PDF via Prince
(``pdf-prince``：HTML 渲染 + Prince 引擎，保留 Markdown 排版/CJK/表格，
适合正式交付文档).

Usage:
    python manage.py export_notebook --lesson-id 1 --format json [--output path]
    python manage.py export_notebook --lesson-id 1 --format pdf-prince --output 讲义.pdf

Prince 引擎：需本机安装 https://www.princexml.com/ 并将 `prince` 加入 PATH
（**Windows 可执行文件名是 `prince.exe` 而非 `princexml`**——后者是 2011
年前的旧名）；也可用环境变量 `PRINCE_BIN` 指定完整命令（含参数）。
"""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from io import BytesIO

from django.core.management.base import BaseCommand, CommandError

from apps.learning.models import Lesson


def _cells_to_payloads(cells) -> list:
    payloads = []
    for cell in cells:
        if cell.cell_type == 'text':
            payloads.append({'cell_type': 'text', 'data': {
                'markdown': cell.data.get('markdown', '')}})
        elif cell.cell_type == 'code':
            payloads.append({'cell_type': 'code', 'data': {
                'source': cell.data.get('source', ''),
                'output': cell.data.get('output', ''),
                'execution_count': cell.data.get('execution_count', 0)}})
    return payloads


def _to_ipynb(lesson, cells) -> str:
    nb_cells = []
    for cell in cells:
        if cell.cell_type == 'text':
            nb_cells.append({
                'cell_type': 'markdown',
                'metadata': {},
                'source': cell.data.get('markdown', '').splitlines(keepends=True),
            })
        elif cell.cell_type == 'code':
            nb_cells.append({
                'cell_type': 'code',
                'metadata': {},
                'execution_count': cell.data.get('execution_count') or None,
                'source': cell.data.get('source', '').splitlines(keepends=True),
                'outputs': [],
            })
    notebook = {
        'nbformat': 4,
        'nbformat_minor': 5,
        'metadata': {'language_info': {'name': 'python'}},
        'cells': nb_cells,
    }
    return json.dumps(notebook, ensure_ascii=False, indent=1)


def _to_pdf_bytes(lesson, cells) -> bytes:
    """Plain-layout PDF: text cells as CJK paragraphs, code cells in blocks."""
    import re

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 60

    c.setFont('STSong-Light', 20)
    c.drawString(50, y, lesson.title)
    y -= 30

    def new_page():
        nonlocal y
        c.showPage()
        y = height - 60

    for cell in cells:
        if y < 80:
            new_page()
        if cell.cell_type == 'text':
            c.setFont('STSong-Light', 11)
            for line in cell.data.get('markdown', '').split('\n'):
                line = re.sub(r'[#*`>]', '', line).strip()
                if not line:
                    y -= 6
                    continue
                # simple wrapping at ~90 CJK chars
                while line:
                    chunk, line = line[:88], line[88:]
                    c.drawString(50, y, chunk)
                    y -= 16
                    if y < 60:
                        new_page()
            y -= 10
        elif cell.cell_type == 'code':
            c.setFont('Courier', 9)
            for line in cell.data.get('source', '').split('\n'):
                if not line:
                    y -= 5
                    continue
                c.drawString(50, y, line[:100])
                y -= 12
                if y < 60:
                    new_page()
            y -= 8
    c.save()
    return buf.getvalue()


def _lesson_html(lesson, cells) -> str:
    """Full HTML document for Prince: Markdown 排版 + 代码块 + 图片 + 打印样式."""
    import html
    import markdown as markdown_lib

    body_parts = []
    for cell in cells:
        if cell.cell_type == 'text':
            rendered = markdown_lib.markdown(
                cell.data.get('markdown', ''),
                extensions=['fenced_code', 'tables'])
            body_parts.append(f'<div class="text-cell">{rendered}</div>')
        elif cell.cell_type == 'code':
            source = html.escape(cell.data.get('source', ''))
            body_parts.append(
                f'<div class="code-cell"><pre><code>{source}</code></pre></div>')
            output = cell.data.get('output', '')
            if output:
                body_parts.append(
                    f'<div class="output"><pre>{html.escape(output)}</pre></div>')
        elif cell.cell_type == 'image':
            url = html.escape(cell.data.get('url', ''), quote=True)
            caption = html.escape(cell.data.get('caption', ''))
            if url:
                body_parts.append(
                    f'<div class="image-cell"><img src="{url}">'
                    f'{"<p class=caption>" + caption + "</p>" if caption else ""}'
                    f'</div>')
        elif cell.cell_type in ('video', 'manim'):
            url = html.escape(cell.data.get('url', ''))
            body_parts.append(
                f'<div class="media-cell">（视频单元格：{url or "未渲染"}）</div>')
    body = '\n'.join(body_parts) or '<p>（无内容）</p>'
    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>{html.escape(lesson.title)}</title>
<style>
@page {{ size: A4; margin: 2cm; @bottom-center {{
    content: counter(page) " / " counter(pages);
    font-size: 9pt; color: #888; }} }}
body {{ font-family: "SimSun", "Songti SC", serif; font-size: 11pt;
       line-height: 1.7; color: #222; }}
h1.title {{ font-size: 20pt; border-bottom: 2px solid #444;
           padding-bottom: 8px; margin-bottom: 4px; }}
p.chapter {{ color: #666; margin-top: 0; }}
h1, h2, h3, h4 {{ page-break-after: avoid; }}
.text-cell h1 {{ font-size: 15pt; }} .text-cell h2 {{ font-size: 13pt; }}
.text-cell table {{ border-collapse: collapse; }}
.text-cell th, .text-cell td {{ border: 1px solid #999; padding: 4px 8px; }}
.code-cell pre, .output pre {{ font-family: "Consolas", "Courier New", monospace;
    font-size: 9pt; background: #f5f5f5; border: 1px solid #ddd;
    padding: 8px; white-space: pre-wrap; word-break: break-all;
    page-break-inside: avoid; }}
.output pre {{ background: #f0f8f0; }}
.image-cell img {{ max-width: 100%; }}
.image-cell .caption, .media-cell {{ color: #666; font-size: 9.5pt; }}
.media-cell {{ border: 1px dashed #bbb; padding: 8px; }}
</style>
</head>
<body>
<h1 class="title">{html.escape(lesson.title)}</h1>
<p class="chapter">{html.escape(lesson.chapter.title)} · 课程《{html.escape(lesson.chapter.course.title)}》</p>
{body}
</body>
</html>"""


def _prince_binary() -> list | None:
    """Prince 可执行文件，返回 argv 前缀列表（支持 PRINCE_BIN 带参数）。

    注意：Windows 上的命令是 ``prince.exe``（旧名 princexml 已废弃）。
    """
    env = os.environ.get('PRINCE_BIN', '').strip()
    if env:
        return shlex.split(env)
    found = shutil.which('prince')
    if found:
        return [found]
    candidates = [
        r'C:\Program Files\Prince\engine\bin\prince.exe',
        r'C:\Program Files (x86)\Prince\engine\bin\prince.exe',
        '/usr/bin/prince', '/usr/local/bin/prince',
    ]
    for path in candidates:
        if os.path.isfile(path):
            return [path]
    return None


def _to_pdf_prince(lesson, cells, output_path: str) -> None:
    """HTML → Prince → PDF（保留 Markdown/CJK 排版；失败给出明确指引）。"""
    binary = _prince_binary()
    if binary is None:
        raise CommandError(
            '未找到 Prince 引擎。请安装 https://www.princexml.com/ 并把 '
            '`prince`（Windows 下为 prince.exe，不是 princexml）加入 PATH；'
            '或设置环境变量 PRINCE_BIN 指定完整命令。临时可用 --format pdf '
            '（reportlab 纯文本排版）。')
    html_doc = _lesson_html(lesson, cells)
    with tempfile.NamedTemporaryFile(
            'w', suffix='.html', encoding='utf-8', delete=False) as fh:
        fh.write(html_doc)
        html_path = fh.name
    try:
        proc = subprocess.run(
            binary + [html_path, '-o', output_path],
            capture_output=True, text=True, errors='replace', timeout=600)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or '').strip().splitlines()
            raise CommandError(
                'Prince 渲染失败：' + ' / '.join(detail[-3:]))
    except subprocess.TimeoutExpired as exc:
        raise CommandError('Prince 渲染超时（10 分钟）') from exc
    finally:
        os.unlink(html_path)


class Command(BaseCommand):
    help = 'Export a lesson to JSON / Markdown / ipynb / PDF / PDF(Prince)'

    def add_arguments(self, parser):
        parser.add_argument('--lesson-id', type=int, required=True)
        parser.add_argument('--format',
                            choices=['json', 'md', 'ipynb', 'pdf', 'pdf-prince'],
                            default='json')
        parser.add_argument('--output', type=str, default='',
                            help='Output file path (default: print to stdout)')

    def handle(self, *args, **options):
        lesson = Lesson.objects.filter(pk=options['lesson_id']).first()
        if lesson is None:
            raise CommandError(f'Lesson not found: {options["lesson_id"]}')

        cells = list(lesson.cells.all().order_by('order'))
        fmt = options['format']

        if fmt == 'json':
            output = json.dumps({
                'lesson_title': lesson.title,
                'chapter': lesson.chapter.title,
                'cells': _cells_to_payloads(cells),
            }, ensure_ascii=False, indent=2)
            mode = 'w'
        elif fmt == 'md':
            lines = [f'# {lesson.title}', '']
            for cell in cells:
                if cell.cell_type == 'text':
                    lines.append(cell.data.get('markdown', ''))
                    lines.append('')
                elif cell.cell_type == 'code':
                    lines.append('```python')
                    lines.append(cell.data.get('source', ''))
                    lines.append('```')
                    lines.append('')
            output = '\n'.join(lines)
            mode = 'w'
        elif fmt == 'ipynb':
            output = _to_ipynb(lesson, cells)
            mode = 'w'
        elif fmt == 'pdf-prince':
            if not options['output']:
                raise CommandError('pdf-prince 导出必须指定 --output 文件路径')
            _to_pdf_prince(lesson, cells, options['output'])
            self.stdout.write(self.style.SUCCESS(
                f'Exported to {options["output"]} (Prince)'))
            return
        else:  # pdf
            output = _to_pdf_bytes(lesson, cells)
            mode = 'wb'

        if options['output']:
            with open(options['output'], mode, encoding=None if mode == 'wb' else 'utf-8') as f:
                f.write(output)
            self.stdout.write(self.style.SUCCESS(f'Exported to {options["output"]}'))
        else:
            if mode == 'wb':
                raise CommandError('PDF 导出必须指定 --output 文件路径')
            self.stdout.write(output)
