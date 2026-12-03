"""Tests for the cell split/merge feature (拆分合并功能)."""

import json

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from .models import Cell, Chapter, Course, Lesson


class CellSplitMergeTests(TestCase):
    """单元格拆分与合并。"""

    def setUp(self):
        self.instructor = User.objects.create_user(
            username="sm_teacher", email="st@example.com",
            password="StrongPass123!", user_type="instructor")
        self.student = User.objects.create_user(
            username="sm_student", email="ss@example.com",
            password="StrongPass123!", user_type="student")
        course = Course.objects.create(
            title="拆分合并课", description="x", instructor=self.instructor)
        chapter = Chapter.objects.create(course=course, title="Ch", order=0)
        self.lesson = Lesson.objects.create(
            chapter=chapter, title="L", status="draft", order=0)
        self.cells = [
            Cell.objects.create(
                lesson=self.lesson, cell_type="text", order=i,
                data={"markdown": f"段落{i}", "rendered_html": f"<p>{i}</p>"})
            for i in range(4)
        ]
        self.client.force_login(self.instructor)

    def _post(self, url, payload):
        return self.client.post(url, data=json.dumps(payload),
                                content_type="application/json")

    # ---- split ----

    def test_split_text_cell_at_position(self):
        cell = self.cells[0]
        cell.data = {"markdown": "# 标题\n\n第一段内容", "rendered_html": ""}
        cell.save()
        response = self._post(
            reverse("learning:cell-split", args=[cell.pk]), {"position": 5})
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertTrue(body["success"])
        cell.refresh_from_db()
        new_cell = Cell.objects.get(pk=body["cell"]["id"])
        self.assertEqual(cell.data["markdown"], "# 标题\n")
        self.assertEqual(new_cell.data["markdown"], "\n第一段内容")
        self.assertEqual(new_cell.order, cell.order + 1)
        self.assertEqual(new_cell.cell_type, "text")
        # successors shifted by one; orders stay contiguous
        orders = list(Cell.objects.filter(
            lesson=self.lesson).order_by("order").values_list("order", flat=True))
        self.assertEqual(orders, list(range(len(orders))))
        # version snapshot preserved
        self.assertTrue(cell.versions.filter(
            change_description="拆分单元格").exists())
        # rendered_html regenerated for both halves
        self.assertIn("<h1>", cell.data["rendered_html"])
        self.assertTrue(new_cell.data["rendered_html"].strip())

    def test_split_snaps_to_line_boundary(self):
        cell = self.cells[0]
        cell.data = {"markdown": "aaa\nbbb", "rendered_html": ""}
        cell.save()
        response = self._post(
            reverse("learning:cell-split", args=[cell.pk]), {"position": 4})
        self.assertEqual(response.status_code, 200)
        cell.refresh_from_db()
        self.assertEqual(cell.data["markdown"], "aaa\n")

    def test_split_code_cell_resets_output(self):
        code = Cell.objects.create(
            lesson=self.lesson, cell_type="code", order=99,
            data={"source": "print(1)\nprint(2)", "output": "1\n2",
                  "execution_count": 3})
        response = self._post(
            reverse("learning:cell-split", args=[code.pk]), {"position": 9})
        self.assertEqual(response.status_code, 200)
        code.refresh_from_db()
        body = json.loads(response.content)
        new_cell = Cell.objects.get(pk=body["cell"]["id"])
        self.assertEqual(code.data["output"], "")
        self.assertEqual(code.data["execution_count"], 0)
        self.assertEqual(new_cell.data["source"], "print(2)")

    def test_split_edge_position_rejected(self):
        cell = self.cells[0]
        cell.data = {"markdown": "只有一段", "rendered_html": ""}
        cell.save()
        for bad in (0, 4):
            response = self._post(
                reverse("learning:cell-split", args=[cell.pk]),
                {"position": bad})
            self.assertEqual(response.status_code, 400)
            self.assertIn("两侧都要有内容",
                          json.loads(response.content)["error"])

    def test_split_image_cell_rejected(self):
        img = Cell.objects.create(
            lesson=self.lesson, cell_type="image", order=99,
            data={"url": "x", "caption": "", "alt_text": ""})
        response = self._post(
            reverse("learning:cell-split", args=[img.pk]), {"position": 1})
        self.assertEqual(response.status_code, 400)

    def test_student_cannot_split(self):
        self.client.force_login(self.student)
        response = self._post(
            reverse("learning:cell-split", args=[self.cells[0].pk]),
            {"position": 2})
        self.assertEqual(response.status_code, 403)

    # ---- merge ----

    def _merge(self, ids):
        return self._post(reverse("learning:cell-merge"), {"cell_ids": ids})

    def test_merge_text_cells_joins_markdown(self):
        response = self._merge([self.cells[0].pk, self.cells[1].pk])
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertTrue(body["success"])
        merged = Cell.objects.get(pk=self.cells[0].pk)
        self.assertEqual(merged.cell_type, "text")
        self.assertEqual(merged.data["markdown"], "段落0\n\n段落1")
        self.assertFalse(Cell.objects.filter(pk=self.cells[1].pk).exists())
        orders = list(Cell.objects.filter(
            lesson=self.lesson).order_by("order").values_list("order", flat=True))
        self.assertEqual(orders, list(range(len(orders))))
        self.assertTrue(merged.versions.filter(
            change_description="合并 2 个单元格").exists())

    def test_merge_code_cells_joins_source(self):
        c1 = Cell.objects.create(
            lesson=self.lesson, cell_type="code", order=99,
            data={"source": "a = 1", "output": "x", "execution_count": 1})
        c2 = Cell.objects.create(
            lesson=self.lesson, cell_type="code", order=100,
            data={"source": "print(a)", "output": "1", "execution_count": 2})
        response = self._merge([c1.pk, c2.pk])
        self.assertEqual(response.status_code, 200)
        merged = Cell.objects.get(pk=c1.pk)
        self.assertEqual(merged.cell_type, "code")
        self.assertEqual(merged.data["source"], "a = 1\n\nprint(a)")
        self.assertEqual(merged.data["output"], "")  # 输出重置
        self.assertEqual(merged.data["execution_count"], 0)

    def test_merge_mixed_becomes_text_with_code_fence(self):
        t = Cell.objects.create(
            lesson=self.lesson, cell_type="text", order=5,
            data={"markdown": "请看代码", "rendered_html": ""})
        c = Cell.objects.create(
            lesson=self.lesson, cell_type="code", order=6,
            data={"source": "print(1)", "output": "", "execution_count": 0})
        response = self._merge([t.pk, c.pk])
        self.assertEqual(response.status_code, 200)
        merged = Cell.objects.get(pk=t.pk)
        self.assertEqual(merged.cell_type, "text")
        self.assertIn("```python\nprint(1)\n```", merged.data["markdown"])

    def test_merge_non_adjacent_rejected(self):
        response = self._merge([self.cells[0].pk, self.cells[2].pk])
        self.assertEqual(response.status_code, 400)
        self.assertIn("相邻", json.loads(response.content)["error"])

    def test_merge_image_rejected(self):
        img = Cell.objects.create(
            lesson=self.lesson, cell_type="image", order=4,  # adjacent to cells[3]
            data={"url": "x", "caption": "", "alt_text": ""})
        response = self._merge([self.cells[3].pk, img.pk])
        self.assertEqual(response.status_code, 400)
        self.assertIn("不支持合并", json.loads(response.content)["error"])

    def test_merge_single_cell_rejected(self):
        response = self._merge([self.cells[0].pk])
        self.assertEqual(response.status_code, 400)

    def test_student_cannot_merge(self):
        self.client.force_login(self.student)
        response = self._merge([self.cells[0].pk, self.cells[1].pk])
        self.assertEqual(response.status_code, 403)

    def test_editor_renders_merge_split_controls(self):
        """编辑器页面包含合并勾选与光标处拆分控件。"""
        response = self.client.get(
            reverse("learning:lesson-edit", args=[self.lesson.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "merge-check")
        self.assertContains(response, "光标处拆分")
        self.assertContains(response, "/learning/api/cells/merge/")
        self.assertContains(response, "合并所选（按当前顺序）")
