# -*- coding: utf-8 -*-
"""STL 读取与网格基础分析（纯 numpy 实现）。"""

from __future__ import annotations

import struct
import numpy as np


# ----------------------------------------------------------------------------
# 读取
# ----------------------------------------------------------------------------
def parse_stl_bytes(raw: bytes):
    """返回 (triangles[N,3,3] float64, 'binary'|'ascii')。"""
    if len(raw) >= 84:
        n = struct.unpack("<I", raw[80:84])[0]
        if 84 + 50 * n == len(raw) and n > 0:
            rec = np.frombuffer(raw[84:], dtype=np.uint8, count=50 * n).reshape(n, 50)
            tri = rec[:, 12:48].copy().view(np.float32).reshape(n, 3, 3)
            return tri.astype(np.float64), "binary"
    text = raw.decode("utf-8", "ignore")
    vals = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("vertex"):
            p = s.split()
            if len(p) >= 4:
                vals.append((float(p[1]), float(p[2]), float(p[3])))
    if not vals or len(vals) % 3:
        raise ValueError("无法识别的 STL 文件（不是二进制 STL，也没有合法的 facet/vertex 结构）")
    return np.array(vals, dtype=np.float64).reshape(-1, 3, 3), "ascii"


def load_stl(path):
    with open(path, "rb") as f:
        raw = f.read()
    return parse_stl_bytes(raw)


# ----------------------------------------------------------------------------
# 网格
# ----------------------------------------------------------------------------
def _edge_report(tri: np.ndarray, tol: int = 5):
    """统计每条无向边被多少个三角面共享。返回 (singular_edge_array, counts, tri_areas)。"""
    q = np.round(tri, tol)
    e = np.concatenate([q[:, [0, 1]], q[:, [1, 2]], q[:, [2, 0]]], axis=0)  # (3N,2,3)
    a, b = e[:, 0], e[:, 1]
    lt = (a[:, 0] < b[:, 0]) | ((a[:, 0] == b[:, 0]) & (
        (a[:, 1] < b[:, 1]) | ((a[:, 1] == b[:, 1]) & (a[:, 2] < b[:, 2]))))
    keys = np.where(lt[:, None], np.hstack([a, b]), np.hstack([b, a]))
    uniq, counts = np.unique(keys, axis=0, return_counts=True)
    bad = uniq[counts != 2]
    return bad, counts, uniq


def triangle_areas(tri: np.ndarray) -> np.ndarray:
    v1 = tri[:, 1] - tri[:, 0]
    v2 = tri[:, 2] - tri[:, 0]
    return 0.5 * np.linalg.norm(np.cross(v1, v2), axis=1)


class Mesh:
    """三角网格（单位由调用方负责，本类只做几何计算）。"""

    def __init__(self, tris, name: str = "", fmt: str = "binary"):
        self.tris = np.ascontiguousarray(tris, dtype=np.float64)
        self.name = name
        self.fmt = fmt
        if len(self.tris) == 0:
            raise ValueError("STL 中没有三角面")
        if self.tris.ndim != 3 or self.tris.shape[1:] != (3, 3):
            raise ValueError("STL 三角面坐标结构无效")
        self._topology_cache = None

    # ---- 构造 ---------------------------------------------------------
    @classmethod
    def from_file(cls, path, name=None):
        import hashlib
        with open(path, 'rb') as stream:
            source = stream.read()
        tri, fmt = parse_stl_bytes(source)
        import os
        mesh = cls(tri, name or os.path.basename(path), fmt)
        mesh.source_sha256 = hashlib.sha256(source).hexdigest()
        return mesh

    def copy_with(self, tris, name=None):
        return Mesh(tris, name or self.name, self.fmt)

    # ---- 基本信息 -----------------------------------------------------
    @property
    def bbox_min(self):
        return self.tris.reshape(-1, 3).min(axis=0)

    @property
    def bbox_max(self):
        return self.tris.reshape(-1, 3).max(axis=0)

    @property
    def size(self):
        return self.bbox_max - self.bbox_min

    @property
    def height(self):
        return float(self.size[2])

    def transformed(self, scale=1.0, offset=(0.0, 0.0, 0.0), name=None):
        s = np.asarray(scale, dtype=np.float64)
        o = np.asarray(offset, dtype=np.float64)
        return self.copy_with(self.tris * s + o, name)

    # ---- 拓扑 ---------------------------------------------------------
    def topology_report(self):
        """Edge-connected topology, distinguishing open rims and branch edges."""
        if self._topology_cache is None:
            from .mesh_repair import inspect_topology
            self._topology_cache = inspect_topology(self.tris)
        return self._topology_cache

    def repaired(self, tolerance=1e-4):
        """Return an in-memory cleaned mesh and a JSON-compatible report."""
        from .mesh_repair import repair_triangles
        triangles, report = repair_triangles(self.tris, tolerance)
        return self.copy_with(triangles), report

    def boundary_edge_count(self):
        bad, _counts, _uniq = _edge_report(self.tris)
        return int(len(bad)), bad

    def is_watertight(self):
        return self.boundary_edge_count()[0] == 0

    def connected_components(self):
        """Return edge-connected face components; touching at a point is separate."""
        return list(self.topology_report()["component_faces"])

    def volume(self):
        t = self.tris
        v = np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2]))
        return abs(float(v.sum()) / 6.0)

    def bottom_face_area(self, tol=0.02):
        """落在 z=zmin 平面、法线朝下的水平面总面积（判断是否有平底）。"""
        zmin = float(self.bbox_min[2])
        t = self.tris
        flat = np.all(np.abs(t[:, :, 2] - zmin) < tol, axis=1)
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        nl = np.linalg.norm(n, axis=1)
        nl[nl < 1e-12] = 1.0
        down = n[:, 2] / nl < -0.5
        return float(triangle_areas(t[flat & down]).sum())

    def top_face_area(self, tol=0.02):
        zmax = float(self.bbox_max[2])
        t = self.tris
        flat = np.all(np.abs(t[:, :, 2] - zmax) < tol, axis=1)
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        nl = np.linalg.norm(n, axis=1)
        nl[nl < 1e-12] = 1.0
        up = n[:, 2] / nl > 0.5
        return float(triangle_areas(t[flat & up]).sum())


# ----------------------------------------------------------------------------
# 单位识别
# ----------------------------------------------------------------------------
def guess_unit_scale(mesh: Mesh):
    """最大尺寸 < 60 视为厘米（×10），否则视为毫米（×1）。

    返回 (scale, 说明文本)。
    """
    m = float(mesh.size.max())
    if m < 60.0:
        return 10.0, "厘米(cm) -> 毫米"
    return 1.0, "毫米(mm)"
