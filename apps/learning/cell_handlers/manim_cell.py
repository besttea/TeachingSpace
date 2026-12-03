from .base import BaseCellHandler


class ManimCellHandler(BaseCellHandler):
    """Manim 动画单元格：自写/粘贴 Manim 程序（script），本地渲染为视频。

    data 结构：
    - ``script``: Manim 场景程序（可手写，也可 AI 生成）
    - ``url``: 渲染产物的播放地址（渲染前为空）
    - ``caption``: 说明文字
    """

    def validate(self, data):
        if not isinstance(data, dict):
            raise ValueError("Manim cell data must be a dict")
        return True

    def process(self, data):
        data.setdefault('script', '')
        data.setdefault('url', '')
        data.setdefault('caption', '')
        return data
