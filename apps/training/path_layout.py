"""Learning-path graph layout (申报书 P2·A2): layered DAG layout for the
knowledge-point prerequisite graph — level = 1 + max(prereq levels),
cycle-safe (bounded relaxation). Pure function, testable; the template
renders the returned nodes/edges as SVG."""

MAX_PASSES = 50


def layout_path(rows) -> dict:
    """``rows``: [{kp, state, prereqs}] (the course-detail path rows) →
    {nodes: [{kp, state, x, y, level}], edges: [(from_node, to_node)],
    width, height}. Prerequisite nodes sit LEFT of their dependents."""
    ids = {row['kp'].id: row for row in rows}
    levels = {}

    # Bounded relaxation — safe even if a cycle ever slipped through.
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
            nodes.append({'kp': row['kp'], 'state': row['state'],
                          'x': 30 + level * 190, 'y': 24 + index * 60,
                          'level': level})
    node_map = {n['kp'].id: n for n in nodes}
    edges = [(node_map[p.id], node_map[row['kp'].id])
             for row in rows for p in row['prereqs'] if p.id in node_map]

    max_level = max(levels.values(), default=0)
    max_per_level = max((len(v) for v in per_level.values()), default=1)
    return {
        'nodes': nodes,
        'edges': edges,
        'width': 30 + max_level * 190 + 150,
        'height': 24 + max_per_level * 60,
    }
