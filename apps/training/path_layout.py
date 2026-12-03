"""Learning-path graph layout (申报书 P2·A2): pluggable layout methods.

用户要求（2026-12-03）：先按**章节建树形**（课程 → 章节 → 知识点），
后续再扩展其他归类方法（分类树 / 随机森林等）——因此布局采用方法注册表：

    layout_path(rows, method='chapter_tree')

每个方法返回统一的图模型：{nodes: [{kind: 'chapter'|'kp', ...}],
edges: [(from_node, to_node)], width, height}，模板只消费该模型，
新增归类方法 = 新增一个布局函数 + 注册，前端零改动。

- ``chapter_tree``（当前默认）：章节为列、知识点挂在其章节列下；
  前置关系箭头可跨列。
- ``level``（保留）：按前置层级分层（左 → 右 DAG），作为备选方法。
"""

from collections import OrderedDict

MAX_PASSES = 50

#: 已注册的布局方法（新增归类方法在此登记）
METHODS = {}


def layout_path(rows, method='chapter_tree') -> dict:
    """Dispatch to the registered layout method."""
    func = METHODS.get(method)
    if func is None:
        raise ValueError(f'未知的路径布局方法: {method}')
    return func(rows)


def _register(name):
    def decorator(func):
        METHODS[name] = func
        return func
    return decorator


@_register('chapter_tree')
def _layout_chapter_tree(rows) -> dict:
    """章节树形：每章一列，列头为章节节点，知识点挂其下；前置箭头可
    跨列连接。"""
    grouped = OrderedDict()
    for row in rows:
        chapter = row['kp'].chapter
        key = chapter.id if chapter is not None else None
        grouped.setdefault(key, {'chapter': chapter, 'rows': []})
        grouped[key]['rows'].append(row)

    nodes = []
    column = 0
    for key, group in grouped.items():
        cx = 90 + column * 200
        chapter = group['chapter']
        nodes.append({'kind': 'chapter', 'chapter': chapter,
                      'label': chapter.title if chapter else '未分章',
                      'x': cx, 'y': 22, 'level': column})
        for index, row in enumerate(group['rows']):
            nodes.append({'kind': 'kp', 'kp': row['kp'], 'state': row['state'],
                          'x': cx, 'y': 62 + index * 56, 'level': column})
        column += 1

    node_map = {n['kp'].id: n for n in nodes if n['kind'] == 'kp'}
    edges = [(node_map[p.id], node_map[row['kp'].id])
             for row in rows for p in row['prereqs'] if p.id in node_map]

    max_rows = max((len(g['rows']) for g in grouped.values()), default=1)
    return {
        'nodes': nodes,
        'edges': edges,
        'width': 90 + len(grouped) * 200,
        'height': 62 + max_rows * 56 + 8,
    }


@_register('level')
def _layout_levels(rows) -> dict:
    """层级 DAG（备选方法）：level = 1 + max(先修 level)，先修在左。"""
    ids = {row['kp'].id: row for row in rows}
    levels = {}
    for _ in range(MAX_PASSES):
        changed = False
        for row in rows:
            prereq_levels = [levels.get(p.id, 0) for p in row['prereqs']
                             if p.id in ids]
            level = 1 + max(prereq_levels) if prereq_levels else 0
            if levels.get(row['kp'].id) != level:
                levels[row['kp'].id] = level
                changed = True
        if not changed:
            break

    per_level = {}
    for row in rows:
        per_level.setdefault(levels[row['kp'].id], []).append(row)

    nodes = []
    for level in sorted(per_level):
        for index, row in enumerate(per_level[level]):
            nodes.append({'kind': 'kp', 'kp': row['kp'], 'state': row['state'],
                          'x': 80 + level * 170, 'y': 28 + index * 56,
                          'level': level})
    node_map = {n['kp'].id: n for n in nodes}
    edges = [(node_map[p.id], node_map[row['kp'].id])
             for row in rows for p in row['prereqs'] if p.id in node_map]

    max_level = max(levels.values(), default=0)
    max_per_level = max((len(v) for v in per_level.values()), default=1)
    return {
        'nodes': nodes,
        'edges': edges,
        'width': 80 + max_level * 170 + 90,
        'height': 28 + max_per_level * 56 + 8,
    }
