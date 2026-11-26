# -*- coding: utf-8 -*-
"""平面切片：三角面 - 水平面求交 -> 线段 -> 缝合为闭合环；等弧长重采样。"""

from __future__ import annotations

import numpy as np


# ----------------------------------------------------------------------------
# 切片求交
# ----------------------------------------------------------------------------
def slice_segments(tri: np.ndarray, z: float):
    """返回落在 z 平面上的线段端点 (A[K,2], B[K,2])。

    采用 (z_i >= z) 布尔符号法，顶点正好落在平面上时归入“正”侧，
    这样水平面与退化三角面都不会产生多余的线。
    """
    P = tri
    D = P[:, :, 2] - z
    pos = D >= 0.0
    c = np.stack([
        pos[:, 0] != pos[:, 1],
        pos[:, 1] != pos[:, 2],
        pos[:, 2] != pos[:, 0],
    ], axis=1)  # 每条边是否跨越平面

    rows, cols = np.nonzero(c)
    if len(rows) == 0:
        return np.zeros((0, 2)), np.zeros((0, 2))
    cnt = np.bincount(rows, minlength=len(P))
    sel = cnt[rows] == 2
    rows, cols = rows[sel], cols[sel]
    if len(rows) == 0:
        return np.zeros((0, 2)), np.zeros((0, 2))

    rr = rows.reshape(-1, 2)[:, 0]
    cc = cols.reshape(-1, 2)
    jj = (cc + 1) % 3

    pi = P[rr[:, None], cc]           # (K,2,3)
    pj = P[rr[:, None], jj]
    di = D[rr[:, None], cc]
    dj = D[rr[:, None], jj]
    with np.errstate(divide="ignore", invalid="ignore"):
        s = di / (di - dj)
    pts = pi + s[:, :, None] * (pj - pi)
    return pts[:, 0, :2], pts[:, 1, :2]


def _dedupe_segments(A: np.ndarray, B: np.ndarray, tol: int = 4):
    """去掉重复与反向重复的线段（退化情况：切片平面正好经过一条网格边）。"""
    if len(A) == 0:
        return A, B
    ra = np.round(A, tol)
    rb = np.round(B, tol)
    first = (ra[:, 0] < rb[:, 0]) | ((ra[:, 0] == rb[:, 0]) & (ra[:, 1] < rb[:, 1]))
    k1 = np.where(first[:, None], np.hstack([ra, rb]), np.hstack([rb, ra]))
    k2 = np.where(first[:, None], np.hstack([rb, ra]), np.hstack([ra, rb]))
    ka = np.ascontiguousarray(k1)
    kb = np.ascontiguousarray(k2)
    # 用结构化比较去重：保留第一次出现（k1 为主键）
    order = np.lexsort((ka[:, 3], ka[:, 2], ka[:, 1], ka[:, 0]))
    ka = ka[order]
    kb = kb[order]
    keep = np.ones(len(ka), dtype=bool)
    same = np.all(ka[1:] == ka[:-1], axis=1)
    keep[1:] = ~same
    o2 = order[keep]
    a = np.where(first[o2, None], ra[o2], rb[o2])
    b = np.where(first[o2, None], rb[o2], ra[o2])
    return a, b


def stitch_loops(A: np.ndarray, B: np.ndarray, tol: int = 4):
    """把线段缝合成闭合环。返回 (loops, open_count)。

    loops: list[np.ndarray (N,2)]
    """
    if len(A) == 0:
        return [], 0
    ra = np.round(A, tol)
    rb = np.round(B, tol)
    n = len(ra)

    def key(p):
        return (float(p[0]), float(p[1]))

    ka = [key(p) for p in ra]
    kb = [key(p) for p in rb]

    adj = {}
    for i in range(n):
        if ka[i] == kb[i]:
            continue
        adj.setdefault(ka[i], []).append(i)
        adj.setdefault(kb[i], []).append(i)

    used = np.zeros(n, dtype=bool)
    loops = []
    open_count = 0
    for i in range(n):
        if used[i] or ka[i] == kb[i]:
            used[i] = True
            continue
        used[i] = True
        pts = [ra[i], rb[i]]
        cur = kb[i]
        start = ka[i]
        closed = False
        guard = 0
        while guard <= n + 4:
            guard += 1
            nxt = -1
            for j in adj.get(cur, ()):
                if not used[j]:
                    nxt = j
                    break
            if nxt < 0:
                break
            used[nxt] = True
            if ka[nxt] == cur:
                cur = kb[nxt]
                pts.append(rb[nxt])
            else:
                cur = ka[nxt]
                pts.append(ra[nxt])
            if cur == start:
                closed = True
                break
        if closed and len(pts) >= 4:
            loops.append(np.array(pts[:-1], dtype=np.float64))
        else:
            open_count += 1
    return loops, open_count


def signed_area(P: np.ndarray) -> float:
    x, y = P[:, 0], P[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def polygon_perimeter(P: np.ndarray) -> float:
    q = np.roll(P, -1, axis=0)
    return float(np.sum(np.hypot(q[:, 0] - P[:, 0], q[:, 1] - P[:, 1])))


def slice_loops(tri: np.ndarray, z: float, min_area: float = 0.05):
    """切一层，返回 (loops, open_count)。

    loops: list[dict(pts=Nx2, area=float, perimeter=float, ccw=bool)]
    面积小于 min_area 的碎片会被丢弃。
    """
    A, B = slice_segments(tri, z)
    A, B = _dedupe_segments(A, B)
    raw, open_count = stitch_loops(A, B)
    out = []
    for P in raw:
        a = signed_area(P)
        if abs(a) < min_area:
            continue
        out.append({
            "pts": P,
            "area": abs(a),
            "perimeter": polygon_perimeter(P),
            "ccw": a > 0,
        })
    out.sort(key=lambda d: d["area"], reverse=True)
    return out, open_count


def polygon_relation(first, second, tol=1e-7):
    """Return separate/contains/inside/intersecting for two closed polygons.

    Containment is strict: touching or crossing boundaries must never be used
    as evidence for a printable inner wall. Test edges as well as vertices so
    that an inner chord leaving a concave outer polygon is not misclassified.
    """
    first = np.asarray(first, dtype=np.float64)
    second = np.asarray(second, dtype=np.float64)
    if len(first) < 3 or len(second) < 3:
        return "intersecting"
    lo_a, hi_a = first.min(axis=0), first.max(axis=0)
    lo_b, hi_b = second.min(axis=0), second.max(axis=0)
    if np.any(hi_a < lo_b - tol) or np.any(hi_b < lo_a - tol):
        return "separate"
    a, b = first, np.roll(first, -1, axis=0)
    c, d = second, np.roll(second, -1, axis=0)
    c_lo, c_hi = np.minimum(c, d), np.maximum(c, d)
    # Bounded batches keep memory proportional to the polygon size, rather
    # than allocating all NxM coordinate products for detailed STL sections.
    for start in range(0, len(a), 64):
        aa, bb = a[start:start+64], b[start:start+64]
        overlap = np.all(np.minimum(aa, bb)[:, None] <= c_hi[None] + tol, axis=2)
        overlap &= np.all(c_lo[None] <= np.maximum(aa, bb)[:, None] + tol, axis=2)
        ia, ib = np.nonzero(overlap)
        if not len(ia):
            continue
        pa, pb, pc, pd = aa[ia], bb[ia], c[ib], d[ib]
        ab, cd = pb-pa, pd-pc
        cross = lambda x, y: x[:, 0]*y[:, 1] - x[:, 1]*y[:, 0]
        o1, o2 = cross(ab, pc-pa), cross(ab, pd-pa)
        o3, o4 = cross(cd, pa-pc), cross(cd, pb-pc)
        eps_ab = tol*np.maximum(np.linalg.norm(ab, axis=1), tol)
        eps_cd = tol*np.maximum(np.linalg.norm(cd, axis=1), tol)
        split_ab = ((o1 >= -eps_ab) & (o2 <= eps_ab)) | ((o2 >= -eps_ab) & (o1 <= eps_ab))
        split_cd = ((o3 >= -eps_cd) & (o4 <= eps_cd)) | ((o4 >= -eps_cd) & (o3 <= eps_cd))
        if np.any(split_ab & split_cd):
            return "intersecting"

    def contains_point(polygon, point):
        following = np.roll(polygon, -1, axis=0)
        x, y = point
        crosses = (polygon[:, 1] > y) != (following[:, 1] > y)
        active = np.flatnonzero(crosses)
        if not len(active):
            return False
        aa, bb = polygon[active], following[active]
        intersections = aa[:, 0] + (y-aa[:, 1])*(bb[:, 0]-aa[:, 0])/(bb[:, 1]-aa[:, 1])
        return bool(np.count_nonzero(x < intersections) % 2)

    if contains_point(first, second[0]):
        return "contains"
    if contains_point(second, first[0]):
        return "inside"
    return "separate"


def classify_loop_relations(loops):
    """Classify actual nesting, never equate the second-largest loop to a hole."""
    count = len(loops)
    parents = [[] for _ in loops]
    intersecting = False
    for i in range(count):
        for j in range(i+1, count):
            relation = polygon_relation(loops[i]["pts"], loops[j]["pts"])
            if relation == "contains":
                parents[j].append(i)
            elif relation == "inside":
                parents[i].append(j)
            elif relation == "intersecting":
                intersecting = True
    outer = [i for i, enclosing in enumerate(parents) if len(enclosing) % 2 == 0]
    inner = [i for i, enclosing in enumerate(parents) if len(enclosing) % 2 == 1]
    nested_pair = count == 2 and len(outer) == 1 and len(inner) == 1 and not intersecting
    return {"outer_indices": outer, "inner_indices": inner,
            "n_outer": len(outer), "nested_pair": nested_pair,
            "intersecting": intersecting,
            "relation": ("intersecting" if intersecting else
                         "empty" if count == 0 else
                         "single" if count == 1 else
                         "nested_pair" if nested_pair else
                         "multiple_outer" if len(outer) > 1 else "multiple_holes")}


# ----------------------------------------------------------------------------
# 等弧长重采样 + 外法线
# ----------------------------------------------------------------------------
def resample_closed(P: np.ndarray, step: float = 0.5, min_pts: int = 96, max_pts: int = 1600):
    """把闭合折线按等弧长重采样。返回 (Q[N,2], normals[N,2], length, spacing)。

    要求 P 为逆时针（CCW）；此时法线 (dy,-dx) 指向外侧。
    """
    nxt = np.roll(P, -1, axis=0)
    seg = np.hypot(nxt[:, 0] - P[:, 0], nxt[:, 1] - P[:, 1])
    L = float(seg.sum())
    if L <= 1e-9:
        raise ValueError("轮廓长度为 0，无法重采样")
    count = int(np.clip(round(L / step), min_pts, max_pts))
    sp = L / count
    s = np.concatenate([[0.0], np.cumsum(seg)])
    t = np.arange(count) * sp
    idx = np.searchsorted(s, t, side="right") - 1
    idx = np.clip(idx, 0, len(seg) - 1)
    frac = (t - s[idx]) / np.maximum(seg[idx], 1e-12)
    Q = P[idx] + (nxt[idx] - P[idx]) * frac[:, None]
    tan = np.roll(Q, -1, axis=0) - np.roll(Q, 1, axis=0)
    tn = np.hypot(tan[:, 0], tan[:, 1])
    tn[tn < 1e-12] = 1.0
    nrm = np.stack([tan[:, 1] / tn, -tan[:, 0] / tn], axis=1)
    return Q, nrm, L, sp


def rotate_to_seam(Q: np.ndarray, nrm: np.ndarray):
    """把起点旋转到 +X 方向（相对质心），保证每层接缝位置一致。"""
    c = Q.mean(axis=0)
    ang = np.arctan2(Q[:, 1] - c[1], Q[:, 0] - c[0])
    k = int(np.argmin(np.abs(ang)))
    return np.roll(Q, -k, axis=0), np.roll(nrm, -k, axis=0)


def offset_inward(Q: np.ndarray, nrm: np.ndarray, d: float):
    return Q - nrm * d


# ----------------------------------------------------------------------------
# 自交检测
# ----------------------------------------------------------------------------
def self_intersects(P: np.ndarray, tol: float = 1e-7) -> bool:
    """闭合折线是否交叉、重叠或有非相邻接触；tol 的单位为 mm。

    正常相邻边共享的端点不算自交。重复的连续点和显式闭合终点会
    被移除；相邻边原路折返造成的重叠仍算自交。
    """
    P = np.asarray(P, dtype=np.float64)
    if P.ndim != 2 or P.shape[1] != 2 or not np.isfinite(P).all():
        raise ValueError("自交检查需要有限的二维轮廓坐标")
    tol = float(tol)
    if not np.isfinite(tol) or tol <= 0:
        raise ValueError("自交检查容差必须是有限正数")
    if len(P) < 3:
        return False
    # A duplicate vertex is harmless for a toolpath and must not turn the
    # following two real edges into falsely non-adjacent edges.
    keep = np.r_[True, np.linalg.norm(np.diff(P, axis=0), axis=1) > tol]
    P = P[keep]
    if len(P) > 1 and np.linalg.norm(P[-1] - P[0]) <= tol:
        P = P[:-1]
    n = len(P)
    if n < 3:
        return False
    A = P
    B = np.roll(P, -1, axis=0)
    edge = B - A
    length = np.linalg.norm(edge, axis=1)

    # Consecutive collinear edges may share one endpoint, but they must not
    # double back over one another. A normal straight continuation is valid.
    following = np.roll(edge, -1, axis=0)
    turn = edge[:, 0] * following[:, 1] - edge[:, 1] * following[:, 0]
    reversed_edge = np.sum(edge * following, axis=1) < -(tol * tol)
    collinear = np.abs(turn) <= tol * np.maximum(length, np.roll(length, -1))
    if np.any(reversed_edge & collinear):
        return True

    I, J = np.triu_indices(n, 1)
    nonadjacent = (J - I != 1) & ((I != 0) | (J != n - 1))
    I, J = I[nonadjacent], J[nonadjacent]
    # Bounding boxes discard almost all pairs in ordinary contours before
    # allocating endpoint/orientation arrays for the more precise predicate.
    lower = np.minimum(A, B)
    upper = np.maximum(A, B)
    overlap = np.all(lower[I] <= upper[J] + tol, axis=1)
    overlap &= np.all(lower[J] <= upper[I] + tol, axis=1)
    I, J = I[overlap], J[overlap]
    if len(I) == 0:
        return False

    def orient(a, b, c):
        return ((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) -
                (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0]))

    a, b, c, d = A[I], B[I], A[J], B[J]
    o1, o2 = orient(a, b, c), orient(a, b, d)
    o3, o4 = orient(c, d, a), orient(c, d, b)
    # Cross products have area units: multiply the distance tolerance by
    # the corresponding segment length before comparing orientations.
    ab_tol, cd_tol = tol * length[I], tol * length[J]
    opposite_ab = ((o1 > ab_tol) & (o2 < -ab_tol)) | ((o1 < -ab_tol) & (o2 > ab_tol))
    opposite_cd = ((o3 > cd_tol) & (o4 < -cd_tol)) | ((o3 < -cd_tol) & (o4 > cd_tol))
    if np.any(opposite_ab & opposite_cd):
        return True

    def on_segment(point, lo, hi):
        return np.all((point >= lo - tol) & (point <= hi + tol), axis=1)

    hit = (np.abs(o1) <= ab_tol) & on_segment(c, lower[I], upper[I])
    hit |= (np.abs(o2) <= ab_tol) & on_segment(d, lower[I], upper[I])
    hit |= (np.abs(o3) <= cd_tol) & on_segment(a, lower[J], upper[J])
    hit |= (np.abs(o4) <= cd_tol) & on_segment(b, lower[J], upper[J])
    return bool(hit.any())
