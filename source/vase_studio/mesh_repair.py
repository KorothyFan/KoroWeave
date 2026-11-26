"""Conservative STL cleanup and open-rim inspection in millimetres.

No hole filling, remeshing or shape reconstruction is performed.  Only an
explicit repair request may weld nearby vertices or trim a nonplanar end rim.
"""
from __future__ import annotations

import numpy as np


def _indexed(tris, tolerance):
    if not np.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("网格焊接容差必须是有限正数")
    points = np.asarray(tris, dtype=np.float64).reshape(-1, 3)
    if not np.isfinite(points).all():
        raise ValueError("网格含非有限坐标，请先修复模型")
    if np.any(np.abs(points) > np.iinfo(np.int64).max * tolerance * .5):
        raise ValueError("网格坐标超出可处理范围，请核对模型单位和坐标")
    keys = np.round(points / tolerance).astype(np.int64)
    _keys, inverse = np.unique(keys, axis=0, return_inverse=True)
    sums = np.zeros((len(_keys), 3), dtype=np.float64)
    np.add.at(sums, inverse, points)
    counts = np.bincount(inverse)
    vertices = sums / counts[:, None]
    return vertices, inverse.reshape(-1, 3)


def _edges(faces):
    directed = np.concatenate((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]))
    keys = np.sort(directed, axis=1)
    edges, inverse, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    face_ids = np.tile(np.arange(len(faces)), 3)
    order = np.argsort(inverse, kind="stable")
    offsets = np.r_[0, np.cumsum(counts)]
    return directed, edges, inverse, counts, face_ids, order, offsets


def _components(n, counts, face_ids, order, offsets):
    parent = np.arange(n)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = int(parent[x])
        return x

    for edge in np.flatnonzero(counts > 1):
        related = face_ids[order[offsets[edge]:offsets[edge + 1]]]
        root = find(int(related[0]))
        for face in related[1:]:
            other = find(int(face))
            if root != other:
                parent[other] = root
    roots = np.array([find(i) for i in range(n)], dtype=np.int64)
    _root, sizes = np.unique(roots, return_counts=True)
    return sorted((int(v) for v in sizes), reverse=True)


def inspect_topology(tris, tolerance=1e-5):
    """Describe edge-connected surfaces and each unbranched boundary loop."""
    vertices, faces = _indexed(tris, tolerance)
    _directed, edges, _inverse, counts, face_ids, order, offsets = _edges(faces)
    boundary = edges[counts == 1]
    adjacency = {}
    for a, b in boundary:
        adjacency.setdefault(int(a), []).append(int(b))
        adjacency.setdefault(int(b), []).append(int(a))
    branch_vertices = sum(len(neighbors) != 2 for neighbors in adjacency.values())
    loops = []
    if not branch_vertices:
        unseen = set(adjacency)
        while unseen:
            start = next(iter(unseen))
            current, previous = start, -1
            route = []
            while current in unseen:
                unseen.remove(current)
                route.append(current)
                neighbors = adjacency[current]
                following = neighbors[0] if neighbors[0] != previous else neighbors[1]
                previous, current = current, following
            if current != start:
                branch_vertices += 1
                continue
            points = vertices[route]
            loops.append({"vertices": len(route), "z_min": float(points[:, 2].min()),
                          "z_max": float(points[:, 2].max()),
                          "perimeter_mm": float(np.linalg.norm(np.roll(points, -1, axis=0) - points, axis=1).sum())})
    loops.sort(key=lambda item: item["z_min"])
    return {"vertices": len(vertices), "faces": len(faces),
            "boundary_edges": int(np.sum(counts == 1)),
            "nonmanifold_edges": int(np.sum(counts > 2)),
            "boundary_branch_vertices": int(branch_vertices),
            "boundary_loops": loops,
            "component_faces": _components(len(faces), counts, face_ids, order, offsets)}


def _consistent_orientation(vertices, faces):
    directed, _edges_unique, _inverse, counts, face_ids, order, offsets = _edges(faces)
    graph = [[] for _ in faces]
    for edge in np.flatnonzero(counts == 2):
        pair = order[offsets[edge]:offsets[edge + 1]]
        f, g = int(face_ids[pair[0]]), int(face_ids[pair[1]])
        same = bool((directed[pair[0], 0] < directed[pair[0], 1]) ==
                    (directed[pair[1], 0] < directed[pair[1], 1]))
        graph[f].append((g, same))
        graph[g].append((f, same))
    parity = np.full(len(faces), -1, dtype=np.int8)
    conflicts = 0
    for start in range(len(faces)):
        if parity[start] >= 0:
            continue
        parity[start] = 0
        pending, component, conflict = [start], [], False
        while pending:
            face = pending.pop()
            component.append(face)
            for neighbor, same in graph[face]:
                wanted = int(parity[face]) ^ int(same)
                if parity[neighbor] < 0:
                    parity[neighbor] = wanted
                    pending.append(neighbor)
                elif parity[neighbor] != wanted:
                    conflict = True
        if conflict:
            parity[component] = 0
            conflicts += 1
            continue
        # A closed component has an unambiguous signed volume. Open surfaces
        # retain their seed side; there is no reliable inside/outside to infer.
        ids = np.asarray(component)
        local = faces[ids].copy()
        flip = parity[ids] == 1
        local[flip] = local[flip][:, [0, 2, 1]]
        local_tri = vertices[local]
        score = float(np.einsum("ij,ij->i", local_tri[:, 0],
                               np.cross(local_tri[:, 1], local_tri[:, 2])).sum())
        component_closed = all(len(graph[i]) == 3 for i in component)
        if component_closed and score < 0:
            parity[ids] = 1 - parity[ids]
    fixed = faces.copy()
    flipped = parity == 1
    fixed[flipped] = fixed[flipped][:, [0, 2, 1]]
    return fixed, int(flipped.sum()), conflicts


def repair_triangles(tris, tolerance=1e-4):
    """Remove invalid/repeated faces, weld a 0.0001 mm grid, orient neighbors."""
    original = np.asarray(tris, dtype=np.float64)
    finite = np.isfinite(original).all(axis=(1, 2))
    tri = original[finite]
    if not len(tri):
        raise ValueError("修复后没有有限坐标的三角面，无法恢复模型")
    original_finite = tri.copy()
    before_vertices = len(np.unique(tri.reshape(-1, 3), axis=0))
    vertices, faces = _indexed(tri, tolerance)
    welded_vertices = max(0, before_vertices - len(vertices))
    tri = vertices[faces]
    area2 = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    good = area2 > max(1e-12, tolerance * tolerance * .01)
    faces = faces[good]
    if not len(faces):
        raise ValueError("修复后只剩退化三角面，无法恢复模型")
    _keys, unique = np.unique(np.sort(faces, axis=1), axis=0, return_index=True)
    duplicate_faces = len(faces) - len(unique)
    faces = faces[np.sort(unique)]
    faces, flipped, conflicts = _consistent_orientation(vertices, faces)
    result = vertices[faces]
    report = {"requested": True, "tolerance_mm": tolerance,
              "input_faces": len(original), "output_faces": len(result),
              "removed_invalid_faces": int((~finite).sum()),
              "removed_degenerate_faces": int((~good).sum()),
              "removed_duplicate_faces": int(duplicate_faces),
              "welded_vertices": int(welded_vertices), "reoriented_faces": flipped,
              "orientation_conflict_components": conflicts,
              "trim_bottom_mm": 0.0, "trim_top_mm": 0.0,
              "holes_filled": 0, "source_file_modified": False,
              "accepted": True, "rolled_back": False, "rollback_reason": ""}
    # Removing one copy of a duplicated internal flap can turn an apparently
    # closed edge into an open/branched boundary. A cleanup attempt is not a
    # repair success unless it avoids introducing new topology defects.
    def quality(value):
        topology = inspect_topology(value)
        return {"boundary_edges": topology["boundary_edges"],
                "nonmanifold_edges": topology["nonmanifold_edges"],
                "boundary_branch_vertices": topology["boundary_branch_vertices"],
                "components": len(topology["component_faces"])}

    before, candidate = quality(original_finite), quality(result)
    report["topology_before"] = before
    report["topology_candidate"] = candidate
    worse = [key for key in before if candidate[key] > before[key]]
    if worse:
        names = {"boundary_edges": "边界边", "nonmanifold_edges": "非流形边",
                 "boundary_branch_vertices": "边界分叉点", "components": "连通分量"}
        report["candidate_cleanup"] = {key: report[key] for key in (
            "output_faces", "removed_degenerate_faces", "removed_duplicate_faces",
            "welded_vertices", "reoriented_faces", "orientation_conflict_components")}
        report.update(accepted=False, rolled_back=True,
                      rollback_reason="清理后新增拓扑缺陷（%s），已保留修复前的有限坐标网格" %
                      "、".join("%s %d→%d" % (names[key], before[key], candidate[key]) for key in worse),
                      output_faces=len(original_finite), removed_degenerate_faces=0,
                      removed_duplicate_faces=0, welded_vertices=0, reoriented_faces=0,
                      orientation_conflict_components=0)
        result = original_finite
    report["topology_after"] = before if report["rolled_back"] else candidate
    return result, report


def clip_height(tris, low, high):
    """Clip to an explicit horizontal interval, leaving both ends uncapped."""
    values = np.asarray(tris, dtype=np.float64)
    keep = np.all(values[:, :, 2] >= low, axis=1) & np.all(values[:, :, 2] <= high, axis=1)
    outside = np.all(values[:, :, 2] < low, axis=1) | np.all(values[:, :, 2] > high, axis=1)
    pieces = [values[keep]]
    for triangle in values[~(keep | outside)]:
        polygon = [point.copy() for point in triangle]
        for plane, lower in ((low, True), (high, False)):
            clipped = []
            if not polygon:
                break
            previous = polygon[-1]
            prev_in = previous[2] >= plane if lower else previous[2] <= plane
            for current in polygon:
                curr_in = current[2] >= plane if lower else current[2] <= plane
                if curr_in != prev_in:
                    factor = (plane - previous[2]) / (current[2] - previous[2])
                    point = previous + factor * (current - previous)
                    point[2] = plane
                    clipped.append(point)
                if curr_in:
                    clipped.append(current)
                previous, prev_in = current, curr_in
            polygon = clipped
        if len(polygon) >= 3:
            fan = np.array([[polygon[0], polygon[i], polygon[i + 1]] for i in range(1, len(polygon) - 1)])
            area = np.linalg.norm(np.cross(fan[:, 1] - fan[:, 0], fan[:, 2] - fan[:, 0]), axis=1)
            pieces.append(fan[area > 1e-12])
    if not any(len(piece) for piece in pieces):
        raise ValueError("端口修复没有保留有效曲面")
    return np.concatenate(pieces)
