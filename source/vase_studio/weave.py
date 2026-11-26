# -*- coding: utf-8 -*-
"""Periodic weave parameters shared by preview, G-code and portable GH rebuilds."""
from __future__ import annotations
import math
import numpy as np

WAVES = {"triangle": "三角波（编织错落）", "sine": "正弦波（柔和）",
         "square": "方波（台阶）", "sawtooth": "锯齿波（斜纹）"}
SLOPE = {"triangle": 4.0, "sine": 2 * math.pi, "square": float("inf"), "sawtooth": 2.0}

class Issue:
    __slots__ = ("level", "msg")
    def __init__(self, level, msg):
        self.level, self.msg = level, msg
    def __repr__(self):
        return "[%s] %s" % (self.level, self.msg)

def _frac(x):
    return x - np.floor(x)

def wave_value(kind, u):
    u = np.asarray(u, dtype=np.float64)
    f = _frac(u)
    if kind == "triangle":
        return 4.0 * np.abs(f - 0.5) - 1.0
    if kind == "sine":
        return np.sin(2.0 * np.pi * u)
    if kind == "square":
        return np.where(f < 0.5, 1.0, -1.0)
    if kind == "sawtooth":
        return 2.0 * f - 1.0
    raise ValueError("未知波形：%s" % kind)

def arc_fraction(Q):
    seg = np.linalg.norm(np.roll(Q, -1, axis=0) - Q, axis=1)
    return np.r_[0., np.cumsum(seg)[:-1]] / max(float(seg.sum()), 1e-9)

def _scalar(value):
    return float(value) if np.ndim(value) == 0 else value

class WeaveParams:
    """Lengths are mm; amp_ratio and periodic phase cells are dimensionless."""
    def __init__(self, n=14, amp=1.9, band_rows=3, band_shift=0.57,
                 wave="triangle", flat_h=0.0, ramp_h=0.0, amp_mode="fixed",
                 amp_ratio=0.05, band_shift_top=None, top_ramp_h=0.0,
                 blend_turns=0.0, texture_frame="bed"):
        self.n, self.amp = int(n), float(amp)
        self.band_rows, self.band_shift = int(band_rows), float(band_shift)
        self.wave, self.flat_h, self.ramp_h = str(wave), float(flat_h), float(ramp_h)
        self.amp_mode, self.amp_ratio = str(amp_mode), float(amp_ratio)
        self.band_shift_top = None if band_shift_top is None else float(band_shift_top)
        self.top_ramp_h, self.blend_turns = float(top_ramp_h), float(blend_turns)
        self.texture_frame = str(texture_frame)

    @property
    def continuous_geometry(self):
        return (self.amp_mode != "fixed" or self.band_shift_top is not None
                or self.top_ramp_h > 0 or self.blend_turns > 0 or self.texture_frame != "bed")

    def band_height(self, layer_h):
        return max(1e-6, self.band_rows * layer_h)

    def envelope_at(self, z, total_height=None):
        z = np.asarray(z, dtype=float)
        if self.ramp_h <= 1e-9:
            envelope = np.where(z > self.flat_h + 1e-9, 1., 0.)
        else:
            envelope = np.clip((z - self.flat_h) / self.ramp_h, 0., 1.)
            if self.continuous_geometry:
                envelope = envelope * envelope * (3. - 2. * envelope)
        if total_height is not None and self.top_ramp_h > 0:
            envelope = envelope * np.clip((float(total_height) - z) / self.top_ramp_h, 0., 1.)
        return _scalar(envelope)

    def amp_at(self, z, layer_h, length=None, total_height=None):
        if self.amp_mode == "none":
            return _scalar(np.zeros_like(np.asarray(z, dtype=float)))
        if self.amp_mode == "relative":
            if length is None:
                raise ValueError("相对幅度需要基础截面周长")
            value = self.amp_ratio * np.asarray(length, dtype=float) / (2. * math.pi)
        else:
            value = self.amp
        return _scalar(value * self.envelope_at(z, total_height))

    def amplitude_range(self, model):
        values = [self.amp_at(L["z"], model.layer_height, L["perimeter"], model.height)
                  for L in model.layers if L["perimeter"] > 0]
        return (float(min(values)), float(max(values))) if values else (0., 0.)

    def band_index(self, z, layer_h):
        value = np.floor(np.maximum(0., np.asarray(z) - self.flat_h)
                         / self.band_height(layer_h) + 1e-9)
        return int(value) if value.ndim == 0 else value.astype(np.int64)

    def _shift_sum(self, bands, layer_h, total_height):
        """Sum preceding group shifts, never multiply today's shift by all groups."""
        bands = np.asarray(bands, dtype=float)
        if self.band_shift_top is None:
            return bands * self.band_shift
        if total_height is None:
            raise ValueError("渐变错位需要模型总高度")
        span = max(float(total_height) - self.flat_h, 1e-9)
        bh = self.band_height(layer_h)
        count = np.minimum(bands, math.floor(span / bh + 1e-9))
        return (bands * self.band_shift + (self.band_shift_top - self.band_shift)
                * (bh / span * count * (count + 1.) / 2. + np.maximum(0., bands - count)))

    def phase_at(self, z, layer_h, total_height=None):
        bands = self.band_index(z, layer_h)
        phase = -self._shift_sum(bands, layer_h, total_height)
        if self.blend_turns > 0:
            q = np.maximum(0., np.asarray(z, dtype=float) - self.flat_h) / layer_h
            pos = q - np.asarray(bands) * self.band_rows
            blend = np.clip((pos - (self.band_rows - self.blend_turns)) / self.blend_turns, 0., 1.)
            next_step = (self._shift_sum(np.asarray(bands) + 1, layer_h, total_height)
                         - self._shift_sum(bands, layer_h, total_height))
            # Move phase explicitly; averaging opposite waves would erase relief.
            phase = phase - blend * next_step
        return _scalar(phase)

    def displace(self, Q, nrm, z, layer_h, total_height=None, frame_offset=0.0):
        length = float(np.linalg.norm(np.roll(Q, -1, axis=0) - Q, axis=1).sum())
        a = self.amp_at(z, layer_h, length, total_height)
        if a <= 0:
            return Q.copy()
        u = self.n * (arc_fraction(Q) - frame_offset) + self.phase_at(z, layer_h, total_height)
        return Q + nrm * (a * wave_value(self.wave, u))[:, None]

    def slope_ratio(self, length):
        k = SLOPE.get(self.wave, 4.0)
        if not math.isfinite(k):
            return float("inf")
        a = self.amp_ratio * length / (2. * math.pi) if self.amp_mode == "relative" else self.amp
        return a * k * self.n / max(length, 1e-9)

def amp_limits(model, p):
    """Recommended/hard limits use mm for fixed mode, ratio for relative mode."""
    k = SLOPE.get(p.wave, 4.0)
    rec, hard = [], []
    for index, L in enumerate(model.layers):
        length, z = L["perimeter"], L["z"]
        envelope = p.envelope_at(z, model.height)
        if length <= 0 or envelope <= 1e-8:
            continue
        factor = envelope * (length / (2. * math.pi) if p.amp_mode == "relative" else 1.)
        if math.isfinite(k):
            where = "第 %d 层 / Z=%.3f mm，周长 %.3f mm" % (index+1, z, length)
            rec.append(("局部单元尺度；" + where, .9 * length / (k * max(p.n, 1)) / factor))
            hard.append(("局部折返；" + where, 2. * length / (k * max(p.n, 1)) / factor))
        if model.wall_thickness > 0:
            where = "第 %d 层 / Z=%.3f mm，壁厚 %.3f mm" % (index+1, z, model.wall_thickness)
            rec.append(("原模型壁厚；" + where, .95 * model.wall_thickness / factor))
            hard.append(("原模型壁厚；" + where, model.wall_thickness / factor))
    if not rec:
        return (.25, "几何检查", .5, "几何检查") if p.amp_mode == "relative" else (5., "几何检查", 10., "几何检查")
    rname, rv = min(rec, key=lambda kv: kv[1])
    hname, hv = min(hard, key=lambda kv: kv[1])
    return max(0., rv), rname, max(0., hv), hname

def validate(model, p, check_geometry=True):
    iss, notes = [], []
    H, h = model.height, model.layer_height
    fields = ("amp", "amp_ratio", "band_shift", "flat_h", "ramp_h", "top_ramp_h", "blend_turns")
    names = dict(amp="固定起伏", amp_ratio="相对起伏", band_shift="带间错位",
                 flat_h="平壁高度", ramp_h="渐入高度", top_ramp_h="顶部渐出", blend_turns="换带过渡")
    invalid = [key for key in fields if not math.isfinite(getattr(p, key))]
    if invalid:
        return [Issue("error", "%s：当前 %s；请输入有限数值，不支持 NaN 或无穷大" %
                      (names[key], getattr(p, key))) for key in invalid], notes, 0.
    if p.amp_mode not in ("fixed", "relative", "none"):
        iss.append(Issue("error", "未知幅度方式"))
    if p.texture_frame not in ("bed", "follow"):
        iss.append(Issue("error", "未知纹理参照方式"))
    if p.wave not in WAVES:
        iss.append(Issue("error", "未知波形"))
    if not 3 <= p.n <= 200:
        iss.append(Issue("error", "n（cells）必须是 3~200 的整数，当前 %d" % p.n))
    Lmin = model.min_perimeter(from_layer=max(0, int(p.flat_h / h))) or model.min_perimeter()
    cell_w = Lmin / max(p.n, 1)
    if p.amp_mode != "none" and cell_w < 2.:
        iss.append(Issue("error", "单元数量 n=%d：最短有效周长 %.2f mm ÷ n = 单元宽度 %.2f mm，低于本程序下限 2.0 mm；当前模型 n 最多 %d。请减小 n 或加大模型" %
                         (p.n, Lmin, cell_w, min(200, int(Lmin / 2.)))))
    elif p.amp_mode != "none" and cell_w < 2.5:
        iss.append(Issue("warn", "单元宽度 %.2f mm 偏小，编织细节可能打印不清" % cell_w))

    amax, why, ahard, hwhy = amp_limits(model, p)
    value = p.amp_ratio if p.amp_mode == "relative" else p.amp
    display = ("相对起伏 %.2f%%" % (100 * value)) if p.amp_mode == "relative" else ("固定起伏 A=%.2f mm" % value)
    multiplier, unit = (100., "%") if p.amp_mode == "relative" else (1., " mm")
    if p.amp_mode == "none":
        notes.append("保留模型原始轮廓，不叠加编织起伏。")
    elif value <= 0 or (p.amp_mode == "fixed" and value < .05):
        iss.append(Issue("error", "%s：固定幅度须 ≥ 0.05 mm；相对幅度须大于 0" % display))
    elif value > ahard:
        shown_hard = math.floor(ahard * multiplier * 10000) / 10000
        iss.append(Issue("error", "%s 超过本模型计算硬上限 %.4f%s（限制：%s）；请降低起伏，或减小单元数量后重新校验。此上限不代表实机成型保证" % (display, shown_hard, unit, hwhy)))
    elif value > amax:
        iss.append(Issue("warn", "%s 超过推荐上限 %.2f%s（%s）" % (display, amax * multiplier, unit, why)))
    else:
        notes.append("幅度推荐上限 %.2f%s（%s）" % (amax * multiplier, unit, why))
    if p.amp_mode == "relative":
        lo, hi = p.amplitude_range(model)
        notes.append("相对幅度以未加纹理的截面周长 / 2π 为等效半径；当前有效起伏 %.2f–%.2f mm。" % (lo, hi))

    if not 1 <= p.band_rows <= 40:
        iss.append(Issue("error", "每带圈数 band_rows 当前 %d；本程序允许 1~40 的整数" % p.band_rows))
    shifts = [p.band_shift] + ([] if p.band_shift_top is None else [p.band_shift_top])
    for name, value in (("带间错位", p.band_shift), ("顶部错位", p.band_shift_top)):
        if value is not None and (not math.isfinite(value) or not 0 <= value <= 1):
            iss.append(Issue("error", "%s当前 %s cell；必须在 0~1 cell 之间（0.5 表示错半个花纹）" % (name, value)))
    if not 0 <= p.blend_turns <= min(1., max(1, p.band_rows)):
        iss.append(Issue("error", "换带过渡当前 %.3f 圈；须在 0~1 圈之间" % p.blend_turns))
    if not 0 <= p.top_ramp_h <= H:
        iss.append(Issue("error", "顶部渐出当前 %.3f mm；须在 0~%.3f mm（模型总高）之间" % (p.top_ramp_h, H)))
    if p.flat_h < 0 or p.ramp_h < 0:
        iss.append(Issue("error", "平壁高度 %.3f mm、渐入高度 %.3f mm；两者都不能为负数" % (p.flat_h, p.ramp_h)))
    if p.flat_h + p.ramp_h > H - h and p.amp_mode != "none":
        iss.append(Issue("error", "平壁高度 %.3f + 渐入高度 %.3f = %.3f mm；允许合计 ≤ %.3f mm（模型高 %.3f 减一层 %.3f）。请降低平壁或渐入高度" %
                         (p.flat_h, p.ramp_h, p.flat_h+p.ramp_h, H-h, H, h)))
    if model.kind == "container" and p.flat_h < model.solid_bottom_mm - 1e-6 and p.amp_mode != "none":
        iss.append(Issue("error", "无纹理平壁高度小于模型实心底厚 %.2f mm" % model.solid_bottom_mm))

    if p.amp_mode != "none" and p.wave in WAVES and all(math.isfinite(v) and 0 <= v <= 1 for v in shifts):
        u = np.linspace(0, 1, 2048, endpoint=False)
        max_amp = p.amplitude_range(model)[1]
        step = max(max_amp * float(np.max(np.abs(wave_value(p.wave, u) - wave_value(p.wave, u - s)))) for s in shifts)
        width = float(getattr(model, "line_width", 1.))
        if step > width * .5:
            iss.append(Issue("warn", "换带的波形法线位移上界约 %.2f mm（线宽 %.2f mm）；请结合实际承托与冷却检查" % (step, width)))
    if p.blend_turns > 0:
        notes.append("换带过渡采用相位移动，保留起伏幅度；与两条波形平均的过渡不同。")
    notes.append("轮廓检查与投影承托检查不模拟材料下垂或证明实机成型。")
    if check_geometry:
        notes.append("本次校验抽查约 20%、50%、80% 高度的纹理轮廓；导出时才逐圈检查最终路径与成型空间。")
    if check_geometry and model.printable and not any(i.level == "error" for i in iss):
        from .path_geometry import PreparedPath
        prepared = PreparedPath(model, p)
        for frac in (.2, .5, .8):
            k = min(model.n_layers - 1, int(model.n_layers * frac))
            if _self_intersects(prepared.contour(k)):
                iss.append(Issue("error", "第 %d 层 / Z=%.3f mm 纹理轮廓自交；当前 n=%d、起伏方式=%s。请减小起伏或单元数量后重新校验；粗估幅度上限不能保证凹轮廓不自交" %
                                 (k + 1, model.layers[k]['z'], p.n, p.amp_mode)))
                break
    return iss, notes, amax

def Iue(level, msg):
    return Issue(level, msg)

def _self_intersects(P):
    from .slicer import self_intersects
    return self_intersects(P)
