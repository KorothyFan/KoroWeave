# -*- coding: utf-8 -*-
"""模型分析：识别「敞口容器 / 通筒」，检查是否可打印，并提供逐层外轮廓。"""

from __future__ import annotations

import math
import os
import numpy as np

from .stl import Mesh, guess_unit_scale
from . import slicer
from .profiles import PRINTERS, line_width_default


LAYER_H = 0.2          # 层高 mm
BEAD = line_width_default(0.4)  # Default 0.4 mm nozzle outer-wall width, mm
MIN_LOOP_AREA = 0.5    # mm^2，过滤碎片用


def _surface_end_interval(mesh, topology, layer_height):
    """Recognize two complete end rims, never an interior missing-face hole."""
    loops = topology["boundary_loops"]
    if (topology["nonmanifold_edges"] or topology["boundary_branch_vertices"]
            or len(topology["component_faces"]) != 1 or len(loops) != 2):
        return None
    low, high = float(mesh.bbox_min[2]), float(mesh.bbox_max[2])
    height = high - low
    # End trimming is a small repair, not a replacement for rebuilding a
    # malformed model. Bound each end by layers, absolute size and proportion.
    allowance = min(2.0 * layer_height, .02 * height, .8)
    bottom, top = loops
    removed_height = bottom["z_max"] - low + high - top["z_min"]
    if (bottom["z_max"] > low + allowance + 1e-6 or top["z_min"] < high - allowance - 1e-6
            or removed_height > .04 * height + 1e-6
            or bottom["z_max"] >= top["z_min"] or height <= 2 * layer_height):
        return None
    return bottom["z_max"], top["z_min"]


class Check:
    __slots__ = ("name", "ok", "detail", "level")

    def __init__(self, name, ok, detail, level="error"):
        self.name = name
        self.ok = bool(ok)
        self.detail = detail
        self.level = level

    def __repr__(self):
        return "<%s %s %s>" % ("OK" if self.ok else "NG", self.name, self.detail)


class VaseModel:
    """把一个 STL 变成"可打印的花瓶模型"，并给出逐层轮廓。"""

    def __init__(self, path, layer_height=LAYER_H, unit="auto", printer="P2S", line_width=BEAD, repair=False):
        self.path = path
        self.name = os.path.basename(path)
        self.layer_height = float(layer_height)
        self.line_width = float(line_width)
        self.printer = printer if printer in PRINTERS else "P2S"
        self.printer_name = PRINTERS[self.printer]["display"]
        self.build = PRINTERS[self.printer]["build"]
        self.raw = Mesh.from_file(path)
        self.source_sha256 = self.raw.source_sha256
        self.repair_requested = bool(repair)
        self.repair_report = {"requested": self.repair_requested, "source_file_modified": False,
                              "trim_bottom_mm": 0.0, "trim_top_mm": 0.0}
        finite = np.isfinite(self.raw.tris).all(axis=(1, 2))
        placement_mesh = self.raw
        if not finite.all():
            if not repair:
                raise ValueError("STL 含非有限坐标；请使用「修复模型」清理后重新检查")
            if not finite.any():
                raise ValueError("STL 没有有效三角面，无法修复")
            placement_mesh = self.raw.copy_with(self.raw.tris[finite])

        if unit == "cm":
            self.scale, unit_note = 10.0, "按厘米(cm) ×10"
        elif unit == "mm":
            self.scale, unit_note = 1.0, "按毫米(mm) ×1"
        else:
            self.scale, unit_note = guess_unit_scale(placement_mesh)
        self.unit_note = unit_note

        mn, mx = placement_mesh.bbox_min * self.scale, placement_mesh.bbox_max * self.scale
        bx, by, _bz = self.build
        self.bed_center = (bx / 2.0, by / 2.0)
        off = np.array([
            self.bed_center[0] - 0.5 * (mn[0] + mx[0]),
            self.bed_center[1] - 0.5 * (mn[1] + mx[1]),
            -mn[2],
        ])
        self.mesh = self.raw.transformed(self.scale, off)
        if repair:
            self.mesh, self.repair_report = self.mesh.repaired()
            topology = self.mesh.topology_report()
            interval = (None if self.repair_report.get("rolled_back") else
                        _surface_end_interval(self.mesh, topology, self.layer_height))
            if interval is not None:
                low, high = interval
                original_low, original_high = float(self.mesh.bbox_min[2]), float(self.mesh.bbox_max[2])
                if low > original_low + 1e-6 or high < original_high - 1e-6:
                    from .mesh_repair import clip_height
                    triangles = clip_height(self.mesh.tris, low, high)
                    triangles[:, :, 2] -= low
                    self.mesh = self.mesh.copy_with(triangles)
                    self.repair_report["trim_bottom_mm"] = max(0., low - original_low)
                    self.repair_report["trim_top_mm"] = max(0., original_high - high)
                    self.repair_report["output_faces"] = len(triangles)

        self.height = float(self.mesh.height)
        self.n_layers = int(math.ceil(self.height / self.layer_height - 1e-9))
        self.layers = []          # list[dict]
        self.kind = None          # 'container' | 'tube'
        self.solid_bottom_mm = 0.0
        self.wall_thickness = 0.0
        self.wall_thickness_valid = False
        self.unsupported_layers = []
        self.tiny_section_layers = []
        self.projected_islands = []
        self.checks = []
        self.analyzed = False
        self.warnings = []
        self.errors = []
        self._contour_cache = {}
        self.topology = self.mesh.topology_report()
        self.surface_candidate = _surface_end_interval(self.mesh, self.topology, self.layer_height) is not None

    # ------------------------------------------------------------------
    def layer_z(self, k: int) -> float:
        """第 k 层（0 起）的切片高度（略低于该层顶面，避开水平面）。"""
        z = min((k + 1) * self.layer_height, self.height - 0.01)
        return z

    def print_z(self, k: int) -> float:
        return min((k + 1) * self.layer_height, self.height)

    # ------------------------------------------------------------------
    def analyze(self, progress=None):
        tris = self.mesh.tris
        layers = []
        max_loops = 0
        open_layers = 0
        n = self.n_layers
        for k in range(n):
            z = self.layer_z(k)
            # Keep information about real but tiny sections. Filtering them
            # must not turn a small closed tip into a reported zero diameter.
            raw_loops, open_cnt = slicer.slice_loops(tris, z, 0.0)
            loops = [l for l in raw_loops if l["area"] >= MIN_LOOP_AREA]
            small_loops = [l for l in raw_loops if 0 < l["area"] < MIN_LOOP_AREA]
            structure = slicer.classify_loop_relations(loops)
            small_outer_count = 0
            small_outer_loops = []
            small_intersection = False
            if loops:
                for small in small_loops:
                    relations = [slicer.polygon_relation(loop["pts"], small["pts"]) for loop in loops]
                    small_intersection |= "intersecting" in relations
                    if sum(r == "contains" for r in relations) % 2 == 0:
                        small_outer_count += 1
                        small_outer_loops.append(small)
                if small_intersection:
                    structure["relation"] = "intersecting"
                    structure["nested_pair"] = False
                elif small_outer_count:
                    structure["relation"] = "multiple_outer"
                    structure["nested_pair"] = False
                structure["n_outer"] += small_outer_count
            inner = (loops[structure["inner_indices"][0]] if structure["nested_pair"] else None)
            if open_cnt:
                open_layers += 1
            max_loops = max(max_loops, len(loops)+small_outer_count)
            layers.append({
                "z": z,
                "n": len(loops),
                "area": loops[0]["area"] if loops else 0.0,
                "perimeter": loops[0]["perimeter"] if loops else 0.0,
                "inner_area": inner["area"] if inner is not None else 0.0,
                "outer": loops[0]["pts"] if loops else None,
                "inner": inner["pts"] if inner is not None else None,
                "open": open_cnt,
                "n_outer": structure["n_outer"],
                "relation": structure["relation"],
                "nested_pair": structure["nested_pair"],
                "small_loop_count": len(small_loops),
                "small_outer_count": small_outer_count,
                "small_max_area": max((l["area"] for l in small_loops), default=0.0),
                "_loops": loops,
                "_all_loops": loops+small_loops,
                "_outer_loops": [loops[i] for i in structure["outer_indices"]]+small_outer_loops,
                "_outer_indices": structure["outer_indices"],
            })
            if progress and k % 32 == 0:
                progress(k / max(1, n))
        self.layers = layers
        self.max_loops = max_loops
        self.open_layers = open_layers
        self.unsupported_layers = [k for k, L in enumerate(layers)
                                   if L["relation"] in ("multiple_outer", "multiple_holes", "intersecting")]
        self.tiny_section_layers = [k for k, L in enumerate(layers)
                                   if L["n"] == 0 and L["small_loop_count"] > 0]
        self.projected_islands = self._find_projected_islands(layers)

        # --- 类型识别 ---------------------------------------------------
        n0 = layers[0]["n"] if layers else 0
        if self.unsupported_layers:
            self.kind = "unsupported"
        elif n0 == 1 and self.surface_candidate:
            self.kind = "surface"
        elif n0 == 1:
            self.kind = "container"
        elif layers and layers[0]["nested_pair"]:
            self.kind = "tube"
        else:
            self.kind = "unknown"

        # 实心底（敞口容器）：从第 0 层起连续"只有 1 个环"的层数
        cnt = 0
        for L in layers:
            if L["n"] == 1:
                cnt += 1
            else:
                break
        self.solid_bottom_mm = cnt * self.layer_height
        if self.kind == "surface":
            self.solid_bottom_mm = 0.0

        # 壁厚：取中段有内外两环的层，t ≈ (A外 - A内)/P外
        ts = []
        for L in layers:
            if L["nested_pair"] and L["area"] > 100:
                ts.append((L["area"] - L["inner_area"]) / max(L["perimeter"], 1e-6))
        self.wall_thickness_valid = bool(ts) and self.kind in ("container", "tube")
        self.wall_thickness = float(np.median(ts)) if self.wall_thickness_valid else 0.0

        self._run_checks(progress)

    @staticmethod
    def _find_projected_islands(layers):
        """Locate new separate sections lacking previous-layer XY overlap.

        This deliberately reports only a geometric candidate, not a material
        failure or a complete bridge/overhang simulation. Ordinary wave
        displacement is assessed by the existing generated-path support check.
        """
        found = []
        for k in range(1, len(layers)):
            below, above = layers[k-1], layers[k]
            if above["n_outer"] <= below["n_outer"] or not above["_loops"]:
                continue
            candidates = above.get("_outer_loops", [above["_loops"][i] for i in above["_outer_indices"]])
            for index, candidate in enumerate(candidates):
                contour = candidate["pts"]
                relations = [slicer.polygon_relation(loop["pts"], contour)
                             for loop in below.get("_all_loops", below["_loops"])]
                # Boundary overlap, or a lower filled region inside the new
                # contour, is possible support. If enclosing loops have even
                # parity, the new contour lies in empty space (e.g. a hole).
                overlap = any(r in ("intersecting", "inside") for r in relations)
                overlap |= sum(r == "contains" for r in relations) % 2 == 1
                if not overlap:
                    found.append({"layer": k+1, "z_mm": above["z"],
                                  "outer_index": index,
                                  "area_mm2": candidate["area"]})
        return found

    # ------------------------------------------------------------------
    def _run_checks(self, progress=None):
        chk = []
        err, warn = [], []

        def add(name, ok, detail, level="error"):
            c = Check(name, ok, detail, level)
            chk.append(c)
            if not ok:
                (err if level == "error" else warn).append("%s：%s" % (name, detail))

        # Open end rims are intentional for a zero-thickness single-wall surface.
        topology = self.topology
        bc = topology["boundary_edges"]
        surface = self.kind == "surface"
        add("网格无非流形边或边界分叉", topology["nonmanifold_edges"] == 0
            and topology["boundary_branch_vertices"] == 0,
            "非流形边 %d 条，分叉边界点 %d 个" %
            (topology["nonmanifold_edges"], topology["boundary_branch_vertices"]))
        if self.repair_report.get("orientation_conflict_components", 0):
            add("面向关系可一致修复", False, "存在无法一致定向的曲面分量，需先在建模软件检查")
        if self.repair_report.get("rolled_back"):
            add("修复结果未引入新缺陷", False, self.repair_report["rollback_reason"])
        add("封闭实体或端口完整的单壁曲面", bc == 0 or (surface and self.surface_candidate),
            "边界边 %d 条，闭合端口 %d 个%s" %
            (bc, len(topology["boundary_loops"]), "；按单壁曲面处理" if surface else ""))

        # 2 单一连通体
        comps = self.mesh.connected_components()
        add("单一连通实体", len(comps) == 1,
            "%d 个连通分量（面数 %s）" % (len(comps), comps[:4]))

        # 3 尺寸
        sx, sy, sz = self.mesh.size
        bx, by, bz = self.build
        add("尺寸适配 %s 成型空间 %d×%d×%d" % (self.printer_name, bx, by, bz),
            sx <= bx - 6 and sy <= by - 6 and sz <= bz - 6,
            "%.1f × %.1f × %.1f mm" % (sx, sy, sz))

        # 4 切片是否每层闭合
        add("逐层切片闭合", self.open_layers == 0,
            "有 %d 层出现未闭合轮廓" % self.open_layers)

        # 5 每层环数
        ok_loops = (all(L["n"] == 1 for L in self.layers) if surface else
                    self.max_loops <= 2 and all(L["n"] >= 1 for L in self.layers))
        add("每层为单外轮廓或真实内外双环", ok_loops and not self.unsupported_layers,
            ("第 %d 层 / Z=%.2f mm 为%s，当前连续单线模式不支持；最多 %d 环" %
             (self.unsupported_layers[0]+1, self.layers[self.unsupported_layers[0]]["z"],
              "相交或接触轮廓" if self.layers[self.unsupported_layers[0]]["relation"] == "intersecting" else
              "多个并列外轮廓或多孔结构", self.max_loops)) if self.unsupported_layers else
            "最多 %d 环；%s" % (self.max_loops, "存在空截面，不能生成完整路径" if any(L["n"] == 0 for L in self.layers) else "双环已核对包含关系"))
        if self.tiny_section_layers:
            k = self.tiny_section_layers[0]
            add("极小闭合截面可生成路径", False,
                "第 %d 层 / Z=%.2f mm 存在面积 %.6f mm² 的闭合截面，低于 %.2f mm² 过滤阈值；并非直径为零，未自动删层放行" %
                (k+1, self.layers[k]["z"], self.layers[k]["small_max_area"], MIN_LOOP_AREA))

        # 6 类型可识别
        add("可识别为敞口容器、通筒或单壁曲面", self.kind in ("container", "tube", "surface"),
            {"container": "敞口容器（底部为实心圆盘）",
             "tube": "通筒（底部为环形，上下贯通）",
             "surface": "单壁曲面（上下端口开放，按闭合截面生成走线）",
             "unsupported": "多分支、多外轮廓或相交结构；网格清理不能转换成连续单线模型"}.get(self.kind, "无法识别"))

        # 7 中空性
        if self.kind == "container":
            n2 = sum(1 for L in self.layers if L["nested_pair"])
            add("敞口容器为中空（上部有内外两环）", n2 > 0,
                "上部出现内外两环的层数 %d" % n2)
        elif self.kind == "surface":
            add("单壁曲面端口完整", self.surface_candidate,
                "无实体壁厚；走线厚度由打印线宽决定")
        elif self.kind == "tube":
            n1 = sum(1 for L in self.layers if L["n"] == 1)
            add("通筒上下贯通（无实心层）", n1 == 0, "出现单环（实心）的层数 %d" % n1)

        # 8 底面孔径
        if surface:
            add("曲面首圈具有闭合轮廓", bool(self.layers) and self.layers[0]["n"] == 1
                and self.layers[0]["open"] == 0, "首圈按平面连续轮廓落床")
        else:
            bot = self.mesh.bottom_face_area()
            add("底面为平面（可直接落在打印床）", bot > 20.0,
                "z=0 平面朝下面积 %.0f mm²" % bot)

        # 8 壁厚
        t = self.wall_thickness
        if not surface and self.wall_thickness_valid:
            add("壁厚 ≥ 0.4mm（可单壁打印）", t >= 0.4,
                "由真实内外双环估算壁厚约 %.2f mm" % t)
        elif not surface:
            add("可估算实体壁厚", False, "没有可用于壁厚估算的有效内外双环；不将并列轮廓解释为内孔")
        if t > 0 and t < self.line_width + 0.2:
            add("壁厚 ≥ 走线宽度，避免露内壁", t >= self.line_width,
                "壁厚 %.2f mm < 走线 %.2f mm，纹理可能穿透内壁"
                % (t, self.line_width), "warn")

        # 9 层间外扩（悬垂角）
        worst = 0.0
        for a, b in zip(self.layers[:-1], self.layers[1:]):
            if a["area"] <= 0 or b["area"] <= 0:
                continue
            ra = math.sqrt(a["area"] / math.pi)
            rb = math.sqrt(b["area"] / math.pi)
            g = (rb - ra) / self.layer_height
            worst = max(worst, math.degrees(math.atan(max(0.0, g))))
        add("整体截面外扩粗估 ≤ 60°", worst <= 60.0,
            "%.1f°；按面积等效半径估算，不代表局部悬垂或承托验证" % worst)
        if self.projected_islands:
            first = self.projected_islands[0]
            add("新增轮廓具有下层投影承托", False,
                "发现 %d 个可能的新增悬空截面；首次检出于第 %d 层 / Z=%.2f mm，下层截面无 XY 投影重叠；需调整造型或常规支撑切片" %
                (len(self.projected_islands), first["layer"], first["z_mm"]), "warn")

        # 10 最小直径
        amin = min((L["area"] if L["area"] > 0 else L["small_max_area"]
                    for L in self.layers if L["area"] > 0 or L["small_max_area"] > 0), default=0.0)
        dmin = 2 * math.sqrt(amin / math.pi) if amin > 0 else 0
        add("最细处直径 ≥ 8mm", dmin >= 8.0, "最细处约 %.1f mm" % dmin, "warn")

        self.checks = chk
        self.errors = err
        self.warnings = warn
        self.analyzed = True

    # ------------------------------------------------------------------
    @property
    def printable(self):
        return self.analyzed and not self.errors

    def set_line_width(self, line_width):
        """更新走线宽度，并重新运行可打印性检测（不重新切片）。"""
        self.line_width = float(line_width)
        if self.analyzed:
            self._run_checks()

    @property
    def bottom_layers(self):
        return int(round(self.solid_bottom_mm / self.layer_height))

    def layer_perimeter(self, k):
        return self.layers[k]["perimeter"]

    def min_perimeter(self, from_layer=0):
        vals = [L["perimeter"] for L in self.layers[from_layer:] if L["perimeter"] > 0]
        return min(vals) if vals else 0.0

    # ------------------------------------------------------------------
    def contour(self, k: int):
        """第 k 层外轮廓：等弧长重采样、CCW、接缝朝 +X。返回 (Q, nrm, L, spacing)。"""
        c = self._contour_cache.get(k)
        if c is not None:
            return c
        L = self.layers[k]
        if L.get("relation") in ("multiple_outer", "multiple_holes", "intersecting"):
            raise ValueError("第 %d 层 / Z=%.2f mm 含多外轮廓、多孔或相交结构；不能仅取最大轮廓而丢失部件" % (k+1, L["z"]))
        P = L["outer"]
        if P is None or len(P) < 3:
            raise ValueError("第 %d 层没有可用轮廓" % (k + 1))
        P = np.asarray(P, dtype=np.float64)
        if slicer.signed_area(P) < 0:
            P = P[::-1]
        Q, nrm, length, sp = slicer.resample_closed(P, step=0.5, min_pts=96, max_pts=1600)
        Q, nrm = slicer.rotate_to_seam(Q, nrm)
        self._contour_cache[k] = (Q, nrm, length, sp)
        return self._contour_cache[k]

    def summary_lines(self):
        if not self.analyzed:
            return []
        out = [
            "文件：%s" % self.name,
            "目标机型：%s（成型空间 %d×%d×%d）" % ((self.printer_name,) + tuple(self.build)),
            "单位识别：%s" % self.unit_note,
            "外形尺寸：%.1f × %.1f × %.1f mm" % tuple(self.mesh.size),
            "高度 / 层数：%.1f mm / %d 层（层高 %.2f，走线 %.2f）"
            % (self.height, self.n_layers, self.layer_height, self.line_width),
            "识别类型：%s" % ("敞口容器" if self.kind == "container" else
                            "通筒" if self.kind == "tube" else "单壁曲面" if self.kind == "surface" else
                            "当前连续单线模式不支持的分支/多轮廓结构" if self.kind == "unsupported" else "未知"),
            "实心底厚：%.1f mm（%d 层）" % (self.solid_bottom_mm, self.bottom_layers)
            if self.kind == "container" else "实心底厚：0（上下贯通）",
            "壁厚：由打印线宽决定（无实体厚度的曲面）" if self.kind == "surface" else
            "壁厚：由内外双环估算约 %.2f mm" % self.wall_thickness if self.wall_thickness_valid else
            "壁厚：无法可靠估算（没有有效内外双环）",
            "三角面：%d" % len(self.mesh.tris),
        ]
        if self.repair_requested:
            report = self.repair_report
            if report.get("rolled_back"):
                out.append("修复未采用：%s" % report["rollback_reason"])
            out.append("内存修复：去无效面 %d、退化面 %d、重复面 %d；焊接顶点 %d、调整面向 %d" %
                       tuple(report.get(key, 0) for key in ("removed_invalid_faces", "removed_degenerate_faces",
                                                           "removed_duplicate_faces", "welded_vertices", "reoriented_faces")))
            if report.get("trim_bottom_mm", 0) or report.get("trim_top_mm", 0):
                out.append("端口修整：底部 %.4f mm、顶部 %.4f mm；保留开放端口，未补面" %
                           (report.get("trim_bottom_mm", 0), report.get("trim_top_mm", 0)))
            out.append("原始 STL 保持不变；不能自动恢复的大洞与非流形结构仍会阻止导出。")
        return out
