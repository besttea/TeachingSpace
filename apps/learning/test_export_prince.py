"""Prince PDF export tests (export_notebook --format pdf-prince).

Windows 上的可执行文件是 prince.exe（旧名 princexml 已废弃，用户反馈）；
测试用 PRINCE_BIN 指向伪脚本，不依赖本机是否安装 Prince。
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.accounts.models import User
from apps.learning.models import Cell, Chapter, Course, Lesson


def _make_lesson():
    instructor = User.objects.create_user(
        username="prince_teacher", email="pt@example.com",
        password="StrongPass123!", user_type="instructor")
    course = Course.objects.create(
        title="Prince 课程", slug="prince-course",
        instructor=instructor, difficulty_level="beginner")
    chapter = Chapter.objects.create(course=course, title="第1章", order=0)
    lesson = Lesson.objects.create(
        chapter=chapter, title="1.1 导出测试", order=0, status="published")
    Cell.objects.create(lesson=lesson, cell_type="text", order=0, data={
        "markdown": "# 标题\n\n正文**加粗**。"})
    Cell.objects.create(lesson=lesson, cell_type="code", order=1, data={
        "source": "print('<x>')", "output": "<x>", "execution_count": 1})
    return lesson


class PrinceExportTests(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.lesson = _make_lesson()
        self.out_dir = Path(tempfile.mkdtemp(prefix="prince-test-"))

    def _fake_prince(self):
        """PRINCE_BIN 指向的伪脚本：记录 argv 并创建输出文件。"""
        fake = self.out_dir / "fake_prince.py"
        fake.write_text(
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "json.dump(args, open(sys.argv[-1].replace('.pdf', '.args.json'), "
            "'w'), ensure_ascii=False)\n"
            "open(sys.argv[-1], 'wb').write(b'%PDF-fake')\n",
            encoding="utf-8")
        return fake

    def test_env_bin_discovery(self):
        from apps.learning.management.commands.export_notebook import \
            _prince_binary
        fake = self._fake_prince()
        with mock.patch.dict(os.environ, {
                "PRINCE_BIN": f'"{sys.executable}" "{fake}"'}):
            argv = _prince_binary()
        self.assertEqual(argv, [sys.executable, str(fake)])

    def test_pdf_prince_invokes_prince_and_writes_output(self):
        fake = self._fake_prince()
        output = self.out_dir / "out.pdf"
        with mock.patch.dict(os.environ, {
                "PRINCE_BIN": f'"{sys.executable}" "{fake}"'}):
            call_command("export_notebook", lesson_id=self.lesson.id,
                         format="pdf-prince", output=str(output),
                         verbosity=0)
        self.assertTrue(output.exists())
        args_file = self.out_dir / "out.args.json"
        self.assertTrue(args_file.exists())
        args = json.loads(args_file.read_text(encoding="utf-8"))
        # prince 收到：输入 html、-o、输出路径
        self.assertEqual(args[-1], str(output))
        self.assertIn("-o", args)
        html_path = args[0]
        self.assertTrue(html_path.endswith(".html"))

    def test_missing_prince_raises_helpful_error(self):
        with mock.patch(
                "apps.learning.management.commands.export_notebook."
                "shutil.which", return_value=None), \
             mock.patch(
                 "apps.learning.management.commands.export_notebook."
                 "os.path.isfile", return_value=False), \
             mock.patch.dict(os.environ, {"PRINCE_BIN": ""}, clear=False):
            with self.assertRaises(CommandError) as ctx:
                call_command("export_notebook", lesson_id=self.lesson.id,
                             format="pdf-prince",
                             output=str(self.out_dir / "x.pdf"), verbosity=0)
        message = str(ctx.exception)
        self.assertIn("Prince", message)
        self.assertIn("prince.exe", message)  # 提示正确命令名（非 princexml）

    def test_html_renders_markdown_and_escapes_code(self):
        from apps.learning.management.commands.export_notebook import \
            _lesson_html
        cells = list(self.lesson.cells.order_by("order"))
        html_doc = _lesson_html(self.lesson, cells)
        self.assertIn("<h1>标题</h1>", html_doc)      # markdown 渲染
        self.assertIn("<strong>加粗</strong>", html_doc)
        self.assertIn("print(&#x27;&lt;x&gt;&#x27;)", html_doc)  # 代码转义
        self.assertIn("1.1 导出测试", html_doc)         # 标题入文档
