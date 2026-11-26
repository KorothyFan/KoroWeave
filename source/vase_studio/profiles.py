# -*- coding: utf-8 -*-
"""打印机 / 喷嘴 / 耗材配置，以及由三者推导的默认值与可调范围。"""

from __future__ import annotations

import math

FILAMENT_D = 1.75
FIL_AREA = math.pi * (FILAMENT_D / 2.0) ** 2

# ----------------------------------------------------------------------------
# 打印机
# ----------------------------------------------------------------------------
PRINTERS = {
    "P2S": {
        "display": "拓竹 P2S",
        "model": "Bambu Lab P2S",
        "build": (256, 256, 256),
        "bed_max": 100,
        "travel": 300,
        "wall_max": 100,
        "wall_default": 30,
    },
    "H2D": {
        "display": "拓竹 H2D",
        "model": "Bambu Lab H2D",
        "build": (350, 320, 325),
        "bed_max": 120,
        "travel": 400,
        "wall_max": 150,
        "wall_default": 40,
    },
    "A1": {
        "display": "拓竹 A1",
        "model": "Bambu Lab A1",
        "build": (256, 256, 256),
        "bed_max": 100,
        "travel": 250,
        "wall_max": 80,
        "wall_default": 30,
    },
    "A1mini": {
        "display": "拓竹 A1 mini",
        "model": "Bambu Lab A1 mini",
        "build": (180, 180, 180),
        "bed_max": 80,
        "travel": 200,
        "wall_max": 60,
        "wall_default": 25,
    },
}

PRINTER_LABELS = {k: v["display"] for k, v in PRINTERS.items()}
PRINTER_KEYS = {v: k for k, v in PRINTER_LABELS.items()}

NOZZLES = [0.2, 0.4, 0.6, 0.8]
NOZZLE_MAX_TEMP = 300

# 小喷嘴的经验降额；大喷嘴不能仅凭直径自动提高热端熔融能力。
NOZZLE_FLOW_FACTOR = {0.2: 0.35, 0.4: 1.0, 0.6: 1.6, 0.8: 2.2}

# ----------------------------------------------------------------------------
# 耗材
# ----------------------------------------------------------------------------
MATERIALS = {
    "PLA": {
        "display": "Generic PLA",
        "filament_type": "PLA",
        "filament_id": "GFL99",
        "density": 1.24,
        "flow": 0.98,
        "t_noz": (190, 235, 220),
        "t_bed": (45, 65, 60),
        "vol": 12.0,
        "fan": (0, 100),
    },
    "PETG": {
        "display": "Generic PETG",
        "filament_type": "PETG",
        "filament_id": "GFG99",
        "density": 1.27,
        "flow": 0.95,
        "t_noz": (230, 270, 255),
        "t_bed": (60, 80, 70),
        "vol": 10.0,
        "fan": (0, 100),
    },
    "PETG-CF": {
        "display": "PETG CF",
        "filament_type": "PETG-CF",
        "density": 1.30,
        "flow": 0.95,
        "t_noz": (240, 285, 265),
        "t_bed": (60, 80, 75),
        "vol": 9.0,
        "fan": (0, 100),
    },
    "PLA-Translucent": {
        "display": "Bambu PLA Translucent",
        "filament_type": "PLA",
        "filament_id": "GFA17",
        "density": 1.22,
        "flow": 0.98,
        "t_noz": (200, 240, 220),
        "t_bed": (35, 65, 60),
        "vol": 12.0,
        "fan": (0, 80),
    },
}

OFFICIAL_MATERIALS = ("PLA", "PETG", "PLA-Translucent")

MATERIAL_LABELS = {k: v["display"] for k, v in MATERIALS.items()}
MATERIAL_KEYS = {v: k for k, v in MATERIAL_LABELS.items()}

# ----------------------------------------------------------------------------
# 层高 / 走线
# ----------------------------------------------------------------------------
LAYER_HEIGHTS = {
    0.2: [0.06, 0.08, 0.10, 0.12, 0.14, 0.16],
    0.4: [0.08, 0.10, 0.12, 0.16, 0.20, 0.24, 0.28],
    0.6: [0.12, 0.16, 0.20, 0.24, 0.28, 0.32, 0.36],
    0.8: [0.16, 0.20, 0.24, 0.32, 0.40, 0.48],
}
DEFAULT_LAYER = {0.2: 0.10, 0.4: 0.20, 0.6: 0.24, 0.8: 0.32}


def layer_options(nozzle):
    return list(LAYER_HEIGHTS[nozzle])


def default_layer(nozzle):
    return DEFAULT_LAYER[nozzle]


def nearest_layer(nozzle, value):
    opts = LAYER_HEIGHTS[nozzle]
    return min(opts, key=lambda x: abs(x - float(value)))


def line_width_default(nozzle):
    # Local official Bambu process profiles' default/outer-wall widths.
    # These are starting values, not a measured filament flow calibration.
    return {0.2: 0.22, 0.4: 0.42, 0.6: 0.62, 0.8: 0.82}[nozzle]


def line_width_range(nozzle):
    """The workbench's ordinary supported range, not a physical extrusion law."""
    return round(nozzle * 0.75, 3), round(nozzle * 1.50, 3)


def bead_cross_section(line_w, layer_h):
    """Rounded rectangle area in mm², matching Bambu Studio Flow::mm3_per_mm.

    The bead has a central rectangle (width - height) * height and two
    semicircular sides with radius height / 2. This normal extrusion model
    requires width > height; it does not describe a free-air bridge strand.
    """
    if isinstance(line_w, bool) or isinstance(layer_h, bool):
        raise ValueError("线宽与层高必须是有限正数，且线宽必须大于层高")
    width, height = float(line_w), float(layer_h)
    if not math.isfinite(width) or not math.isfinite(height) or height <= 0 or width <= height:
        raise ValueError("线宽与层高必须是有限正数，且线宽必须大于层高")
    return width * height - (1.0 - math.pi / 4.0) * height * height


def vol_flow_limit(nozzle, material, printer):
    # Retain conservative material ceilings until a real hotend/filament
    # combination has been measured. A larger orifice alone proves no gain.
    if printer not in PRINTERS:
        raise ValueError("未知打印机型号：" + str(printer))
    limit = MATERIALS[material]["vol"]
    # Bundled official Generic PETG profiles cap the A1 family at 8 mm³/s.
    # P2S stays at this program's conservative 10, below its official 12.
    if material == "PETG" and printer in ("A1mini", "A1"):
        limit = min(limit, 8.0)
    return limit * min(1.0, NOZZLE_FLOW_FACTOR[nozzle])


def speed_range(printer, nozzle, material, layer_h, line_w, flow_multiplier=1.0):
    """返回 (最小速度, 最大速度)，同时受机型上限与体积流量限制。"""
    effective_flow = MATERIALS[material]["flow"] * float(flow_multiplier)
    if not math.isfinite(effective_flow) or effective_flow <= 0:
        raise ValueError("流量倍率必须是大于 0 的有限数值")
    cap = vol_flow_limit(nozzle, material, printer) / (bead_cross_section(line_w, layer_h) * effective_flow)
    return min(5.0, cap), min(PRINTERS[printer]["wall_max"], cap)


def bed_range(printer, material):
    lo, hi, _d = MATERIALS[material]["t_bed"]
    return lo, min(hi, PRINTERS[printer]["bed_max"])


def nozzle_temp_range(material):
    lo, hi, _d = MATERIALS[material]["t_noz"]
    return lo, min(hi, NOZZLE_MAX_TEMP)


# ----------------------------------------------------------------------------
# 打印设置
# ----------------------------------------------------------------------------
class PrintSettings:
    """三区（首层 / 低层过渡区 / 其他层）的温度、风扇、速度，以及机型参数。"""

    def __init__(self, printer="P2S", nozzle=0.4, material="PETG",
                 layer_h=0.20, line_w=None, trans_start=2, trans_end=10,
                 t_noz=None, t_bed=None, fan=None, speed=None, flow_multiplier=1.0,
                 startup_mode="basic",bed_level=True,flow_cali=True,continuous_wall=False,
                 support_mode="check",min_loop_s=0.0):
        self.printer = printer
        self.nozzle = float(nozzle)
        self.material = material
        self.layer_h = float(layer_h)
        self.line_w = float(line_width_default(self.nozzle) if line_w is None else line_w)
        self.flow_multiplier = float(flow_multiplier)
        self.startup_mode=startup_mode
        self.bed_level=bool(bed_level)
        self.flow_cali=bool(flow_cali)
        if type(continuous_wall) is not bool:
            raise ValueError("连续单线选项必须是布尔值")
        self.continuous_wall=continuous_wall
        self.support_mode=support_mode
        self.min_loop_s=float(min_loop_s)
        for name,value in (("过渡区起始层",trans_start),("过渡区结束层",trans_end)):
            if not math.isfinite(float(value)) or float(value)!=int(float(value)):
                raise ValueError(name+"必须是有限整数")
        self.trans_start = int(trans_start)
        self.trans_end = int(trans_end)
        self.t_noz = dict(t_noz or {})
        self.t_bed = dict(t_bed or {})
        self.fan = dict(fan or {})
        self.speed = dict(speed or {})

    # ---- 分区 ----------------------------------------------------------
    def zone(self, k):
        """k 为 0 起的层号，返回 first / mid / other。"""
        n = k + 1
        if n <= 1:
            return "first"
        if self.trans_start <= n <= self.trans_end:
            return "mid"
        return "other"

    def _get(self, table, zone, default=0.0):
        return float(table.get(zone, default))

    def t_noz_at(self, k_or_zone):
        z = k_or_zone if isinstance(k_or_zone, str) else self.zone(k_or_zone)
        return int(round(self._get(self.t_noz, z, 255)))

    def t_bed_at(self, k_or_zone):
        z = k_or_zone if isinstance(k_or_zone, str) else self.zone(k_or_zone)
        return int(round(self._get(self.t_bed, z, 70)))

    def fan_at(self, k_or_zone):
        z = k_or_zone if isinstance(k_or_zone, str) else self.zone(k_or_zone)
        v = self._get(self.fan, z, 100)
        return max(0.0, min(100.0, v))

    def speed_at(self, k_or_zone):
        z = k_or_zone if isinstance(k_or_zone, str) else self.zone(k_or_zone)
        return max(1.0, self._get(self.speed, z, 30))

    # ---- 派生参数 ------------------------------------------------------
    @property
    def pr(self):
        return PRINTERS[self.printer]

    @property
    def mat(self):
        return MATERIALS[self.material]

    @property
    def e_per_mm(self):
        return bead_cross_section(self.line_w, self.layer_h) * self.effective_flow_ratio / FIL_AREA

    @property
    def effective_flow_ratio(self):
        return self.mat["flow"] * self.flow_multiplier

    @property
    def travel_speed(self):
        return float(self.pr["travel"])

    @property
    def build(self):
        return self.pr["build"]

    @property
    def density(self):
        return self.mat["density"]

    def flow_mm3(self, speed):
        return speed * bead_cross_section(self.line_w, self.layer_h) * self.effective_flow_ratio

    def describe(self):
        return ("%s / %s / %.1fmm 喷嘴 / 层高 %.2f / 走线 %.2f"
                % (self.pr["display"], self.mat["display"], self.nozzle, self.layer_h, self.line_w))


def default_settings(printer="P2S", nozzle=0.4, material="PETG",
                     layer_h=None, line_w=None, n_layers=200, trans_end=None, flow_multiplier=1.0,
                     continuous_wall=False,support_mode="check",min_loop_s=4.0):
    """按机型 + 耗材 + 喷嘴生成一套合理的默认三区参数。"""
    pr = PRINTERS[printer]
    mt = MATERIALS[material]
    if layer_h is None:
        layer_h = default_layer(nozzle)
    if line_w is None:
        line_w = line_width_default(nozzle)

    t_lo, t_hi, t_def = mt["t_noz"]
    b_lo, b_hi, b_def = mt["t_bed"]
    known_generic = printer in ("A1mini", "A1", "P2S") and material in ("PLA", "PETG")
    if known_generic:
        # Textured PEI bed targets from the installed official Generic
        # profiles. This is a constant three-zone starting preset; it does
        # not clone the slicer's dynamic temperature/cooling policies.
        b_def = ((55 if printer == "P2S" else 65) if material == "PLA"
                 else (80 if printer == "A1" else 70))
    b_def = min(b_def, pr["bed_max"])
    b_first = b_def
    translucent = material == "PLA-Translucent" and printer in ("A1mini", "A1", "P2S") and nozzle in (.4, .8)
    if translucent:
        # Read the verified nozzle-specific material; P2S has different bed
        # targets from A1. Import here to avoid a module import cycle.
        from .machine_start import filament_profile_name, _resolve, _profile_number
        official = _resolve("filament", filament_profile_name(printer, nozzle, material))
        t_def = int(round(_profile_number(official, "nozzle_temperature", 200, 240)))
        b_first = int(round(_profile_number(official, "textured_plate_temp_initial_layer", b_lo, b_hi)))
        b_def = int(round(_profile_number(official, "textured_plate_temp", b_lo, b_hi)))

    wall = float(pr["wall_default"])
    s_min, s_max = speed_range(printer, nozzle, material, layer_h, line_w, flow_multiplier)
    wall = min(wall, s_max * 0.85)
    first = min(20.0, wall)
    mid = min(s_max, round((first + wall) / 2.0, 1))

    fan_first, fan_other = mt["fan"]
    fan_mid = round((fan_first + fan_other) / 2.0)
    if known_generic:
        fan_first = fan_mid = 0
        fan_other = 90 if material == "PETG" else (100 if printer == "P2S" else 80)
    if translucent:
        fan_first = fan_mid = 0
        fan_other = _profile_number(official, "fan_max_speed", 0, 100)

    if trans_end is None:
        trans_end = min(3 if known_generic or translucent else 10, max(2, int(n_layers)))
    trans_end = max(2, min(int(trans_end), max(2, int(n_layers))))

    return PrintSettings(
        printer=printer, nozzle=nozzle, material=material,
        layer_h=layer_h, line_w=line_w,
        trans_start=2, trans_end=trans_end,
        t_noz={"first": t_def, "mid": t_def, "other": t_def},
        t_bed={"first": b_first, "mid": b_def, "other": b_def},
        fan={"first": fan_first, "mid": fan_mid, "other": fan_other},
        speed={"first": first, "mid": mid, "other": wall},
        flow_multiplier=flow_multiplier,
        continuous_wall=continuous_wall,
        support_mode=support_mode,
        min_loop_s=min_loop_s,
        startup_mode="vendor" if printer in ("A1mini","A1","P2S") and nozzle in (.4,.8) and material in OFFICIAL_MATERIALS else "basic",
    )


# ----------------------------------------------------------------------------
# 校验
# ----------------------------------------------------------------------------
class SettingIssue:
    __slots__ = ("level", "msg")

    def __init__(self, level, msg):
        self.level = level
        self.msg = msg

    def __repr__(self):
        return "[%s] %s" % (self.level, self.msg)


def validate_settings(s: PrintSettings, model):
    """检查打印设置是否被所选机型 / 喷嘴 / 耗材支持。"""
    iss = []
    pr = PRINTERS.get(s.printer)
    mt = MATERIALS.get(s.material)
    if pr is None:
        return [SettingIssue("error", "未知打印机型号：%s" % s.printer)]
    if mt is None:
        return [SettingIssue("error", "未知耗材：%s" % s.material)]
    if s.startup_mode not in ("basic","vendor"):
        return [SettingIssue("error","未知启动流程")]
    if getattr(s,"support_mode","check") not in ("off","check","gentle"):
        return [SettingIssue("error","未知承托辅助模式")]
    if type(getattr(s,"continuous_wall",False)) is not bool:
        return [SettingIssue("error","连续单线选项必须是布尔值")]
    if s.startup_mode=="vendor" and not (s.printer in ("A1mini","A1","P2S") and s.nozzle in (.4,.8) and s.material in OFFICIAL_MATERIALS):
        iss.append(SettingIssue("error","厂商完整流程目前支持 A1 mini/A1/P2S × 0.4/0.8 × Generic PLA / Generic PETG / Bambu PLA Translucent；当前组合可选择简化流程"))
    # Check raw inputs before accessors can round or clamp them.
    numeric = {"喷嘴直径":s.nozzle,"层高":s.layer_h,"线宽":s.line_w,
               "流量倍率":s.flow_multiplier,"过渡区起始层":s.trans_start,"过渡区结束层":s.trans_end,
               "每圈最短时间":s.min_loop_s}
    for table_name,table in (("喷嘴温度",s.t_noz),("热床温度",s.t_bed),("风扇",s.fan),("速度",s.speed)):
        for z in ZONE_CN:numeric[ZONE_CN[z]+table_name]=table.get(z,float("nan"))
    for name,value in numeric.items():
        try:valid=math.isfinite(float(value))
        except (TypeError,ValueError,OverflowError):valid=False
        if not valid:iss.append(SettingIssue("error",name+"必须是有限数值"))
    if iss:return iss
    if not 0<=s.min_loop_s<=120:
        iss.append(SettingIssue("error","每圈最短时间应在 0～120 秒之间"))
    if s.flow_multiplier<.001 or s.flow_multiplier>3:
        iss.append(SettingIssue("error","流量倍率必须在 0.1%～300% 之间"))
    elif not .7<=s.flow_multiplier<=1.3:
        iss.append(SettingIssue("warn","流量倍率偏离 100% 较多，可能改变成型线宽与层间结合"))
    if s.layer_h<=0 or s.line_w<=0:
        iss.append(SettingIssue("error","层高与线宽必须大于 0"))
    elif s.line_w <= s.layer_h:
        iss.append(SettingIssue("error","常规挤出模型要求线宽大于层高；请增加线宽或降低层高"))
    for name,value in (("过渡区起始层",s.trans_start),("过渡区结束层",s.trans_end)):
        if value!=int(value):iss.append(SettingIssue("error",name+"必须是整数"))
    if any(i.level=="error" for i in iss):return iss
    if s.nozzle not in LAYER_HEIGHTS:
        iss.append(SettingIssue("error", "不支持的喷嘴直径：%.1f mm" % s.nozzle))

    # 层高
    opts = LAYER_HEIGHTS.get(s.nozzle, [])
    if opts and not any(abs(s.layer_h - o) < 1e-6 for o in opts):
        iss.append(SettingIssue(
            "error", "层高 %.2f mm 不适用于 %.1fmm 喷嘴（可选：%s）"
            % (s.layer_h, s.nozzle, " / ".join("%.2f" % x for x in opts))))

    # 走线
    lo, hi = line_width_range(s.nozzle)
    if s.line_w < lo - 1e-6 or s.line_w > hi + 1e-6:
        iss.append(SettingIssue(
            "error", "走线宽度 %.2f mm 超出本程序 %.1fmm 喷嘴的常规支持范围 %.2f~%.2f mm（非物理硬极限）"
            % (s.line_w, s.nozzle, lo, hi)))
    if any(i.level=="error" for i in iss):return iss

    # 温度
    t_lo, t_hi = nozzle_temp_range(s.material)
    for z in ("first", "mid", "other"):
        t = s.t_noz_at(z)
        if t < t_lo or t > t_hi:
            iss.append(SettingIssue(
                "error", "%s 喷嘴温度 %d℃ 超出 %s 的推荐范围 %d~%d℃"
                % (ZONE_CN[z], t, mt["display"], t_lo, t_hi)))

    b_lo, b_hi = bed_range(s.printer, s.material)
    for z in ("first", "mid", "other"):
        t = s.t_bed_at(z)
        if t < b_lo or t > b_hi:
            iss.append(SettingIssue(
                "error", "%s 热床温度 %d℃ 超出 %s + %s 的范围 %d~%d℃"
                % (ZONE_CN[z], t, pr["display"], mt["display"], b_lo, b_hi)))

    # 风扇
    for z in ("first", "mid", "other"):
        f = float(s.fan[z])
        if f < 0 or f > 100:
            iss.append(SettingIssue("error", "%s 风扇速度 %d%% 必须在 0~100%%"
                                    % (ZONE_CN[z], int(f))))

    # 速度
    s_min, s_max = speed_range(s.printer, s.nozzle, s.material, s.layer_h, s.line_w,s.flow_multiplier)
    for z in ("first", "mid", "other"):
        v = float(s.speed[z])
        if v < 1:
            iss.append(SettingIssue("error", "%s 打印速度必须 ≥ 1 mm/s" % ZONE_CN[z]))
        elif v > s_max + 1e-6:
            iss.append(SettingIssue(
                "error", "%s 打印速度 %.1f mm/s 超出上限 %.1f mm/s（受体积流量 %.1f mm³/s 限制）"
                % (ZONE_CN[z], v, s_max, vol_flow_limit(s.nozzle, s.material,s.printer))))
        elif v > s_min + 5 and s.flow_mm3(v) > vol_flow_limit(s.nozzle, s.material,s.printer) * 0.9:
            iss.append(SettingIssue(
                "warn", "%s 速度 %.1f mm/s 已接近体积流量上限（%.1f mm³/s）"
                % (ZONE_CN[z], v, vol_flow_limit(s.nozzle, s.material,s.printer))))

    # 过渡区
    n = model.n_layers if model is not None else 10
    if s.trans_start < 2:
        iss.append(SettingIssue("error", "低层过渡区起始层必须 ≥ 2（第 1 层为首层）"))
    if s.trans_start > n:
        iss.append(SettingIssue("error", "低层过渡区起始层 %d 超过总层数 %d" % (s.trans_start, n)))
    if s.trans_end < s.trans_start:
        iss.append(SettingIssue("error", "低层过渡区结束层 %d 小于起始层 %d"
                                % (s.trans_end, s.trans_start)))
    if s.trans_end > n:
        iss.append(SettingIssue("error", "低层过渡区结束层 %d 超过总层数 %d" % (s.trans_end, n)))

    # 层高与走线组合的合理性
    if s.layer_h > s.nozzle * 0.8 + 1e-6:
        iss.append(SettingIssue("warn", "层高 %.2f mm 偏大（一般不超过喷嘴直径的 80%%）"
                                % s.layer_h))
    return iss


ZONE_CN = {"first": "首层", "mid": "过渡区", "other": "其他层"}
