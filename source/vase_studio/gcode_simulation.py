"""Read G-code for an offline, conservative command/path replay.

Nothing in this module communicates with a printer or executes G-code.  Motion
time is distance / programmed feed, and temperatures are requested setpoints.
Unknown machine macros and firmware conditions deliberately break path state.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import math
import re


class SimulationCancelled(Exception):
    """The caller cancelled a file load."""


@dataclass
class SimulationEvent:
    __slots__ = ("line_number", "command", "kind", "start", "end",
                 "extrusion_delta", "feed_mm_min", "nozzle_target", "bed_target",
                 "scope", "layer", "duration_s", "position_known", "note")
    line_number: int
    command: str
    kind: str
    start: object
    end: object
    extrusion_delta: object
    feed_mm_min: object
    nozzle_target: object
    bed_target: object
    scope: str
    layer: object
    duration_s: object
    position_known: bool
    note: str


@dataclass
class SimulationData:
    path: str
    events: list
    warnings: list
    counts: dict
    bounds: object
    model_bounds: object
    model_event_range: object
    has_model_scope: bool
    estimated_motion_seconds: float
    model_scope_source: str

    @property
    def model_event_indices(self):
        if self.model_event_range is None:
            return range(len(self.events))
        return range(*self.model_event_range)


_CODE = re.compile(r"^\s*(?:N\d+\s*)?([GMT]\d+(?:\.\d+)?)(?=\s|[A-Z]|$)", re.I)
# E is a G-code parameter.  Treat compact X1E2 as X=1, E=2, rather than
# Python-style scientific notation (which ordinary G-code does not require).
_FIELD = re.compile(r"([A-Z])\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))", re.I)
_PAREN = re.compile(r"\([^)]*\)")
_LAYER = re.compile(r"^;\s*LAYER\s*:\s*(-?\d+)\s*$", re.I)
_LAYER_NUMBER = re.compile(r"^;\s*layer num/total_layer_count:\s*(\d+)\s*/", re.I)
_BLOCKING = {"G4", "G04", "M0", "M00", "M1", "M01", "M25", "M226", "M400", "M600"}
# These controls have no direct position/extruder-coordinate side effect in the
# supported subset.  A whitelist prevents a new machine macro drawing false
# links through an unmodelled movement.
_NONMOVING = {"M17", "M18", "M84", "M73", "M106", "M107", "M201", "M203", "M204",
              "M205", "M220", "M221", "M900", "M92", "M115", "M117", "M118"}


def _cancelled(cancel):
    return bool(cancel and (cancel() if callable(cancel) else cancel.is_set()))


def _point(values):
    return tuple(values) if all(value is not None for value in values) else None


def _bounds(events):
    low, high = [math.inf] * 3, [-math.inf] * 3
    found = False
    for event in events:
        if event.start is None or event.end is None or event.kind in ("skipped", "unknown"):
            continue
        if event.start == event.end:
            continue
        found = True
        for point in (event.start, event.end):
            for axis, value in enumerate(point):
                low[axis] = min(low[axis], value)
                high[axis] = max(high[axis], value)
    return (tuple(low), tuple(high)) if found else None


def load_gcode(path, cancel=None, progress=None):
    """Return known linear moves plus all command events in source order.

    ``model_event_range`` uses half-open event indices.  WALL_PATH markers take
    precedence over KERNEL_BODY markers; ordinary files have no assumed model
    boundary.  G90/G91 govern XYZ; explicit M82/M83 govern independent E mode.
    All positions/modes initially are unknown, rather than a guessed origin.
    """
    source = Path(path)
    if _cancelled(cancel):
        raise SimulationCancelled("已取消读取 G-code")
    from .gcode_archive import read_gcode_bytes
    text = read_gcode_bytes(source).decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    events = []
    warning_groups = {}

    def warn(key, line_number, message):
        if key in warning_groups:
            warning_groups[key][2] += 1
        else:
            warning_groups[key] = [line_number, message, 1]

    if "\ufffd" in text:
        warn("encoding", 1, "文件包含非 UTF-8 字节，无法解码的注释已替换；请核对源文件编码。")
    marker_source = "none"
    marker_start = marker_end = None
    for name in ("WALL_PATH", "KERNEL_BODY"):
        starts = [i for i, line in enumerate(lines) if line.strip() == "; " + name + "_START"]
        ends = [i for i, line in enumerate(lines) if line.strip() == "; " + name + "_END"]
        if len(starts) == len(ends) == 1 and starts[0] < ends[0]:
            marker_source, marker_start, marker_end = name, starts[0], ends[0]
            break
        if starts or ends:
            warn("markers_" + name, (starts + ends)[0] + 1,
                 "模型范围标记缺失、重复或顺序异常，未按此标记截取模型。")
    xyz = [None, None, None]
    offsets = [0.0, 0.0, 0.0]
    xyz_mode = e_mode = None
    e_position = None
    feed = nozzle = bed = None
    unit_scale = 1.0
    units_known = True  # conventional files default to millimetres; G20 unsupported below
    layer = None
    branch_depth = 0
    model_first = model_last = None
    total_motion_time = 0.0

    def invalidate(position=True, extrusion=True, modes=False):
        nonlocal xyz, offsets, e_position, xyz_mode, e_mode, feed, nozzle, bed
        if position:
            xyz = [None, None, None]
            offsets = [0.0, 0.0, 0.0]
            feed = None
        if extrusion:
            e_position = None
        if modes:
            xyz_mode = e_mode = None

    for index, raw in enumerate(lines):
        if index % 2048 == 0:
            if _cancelled(cancel):
                raise SimulationCancelled("已取消读取 G-code")
            if progress:
                progress(index / max(len(lines), 1))
        stripped = raw.strip()
        match = _LAYER.match(stripped)
        if match:
            layer = int(match.group(1))
        else:
            match = _LAYER_NUMBER.match(stripped)
            if match:
                layer = int(match.group(1)) - 1
        clean = _PAREN.sub("", raw.split(";", 1)[0]).split("*", 1)[0].strip()
        if not clean or clean == "%":
            continue
        command_match = _CODE.match(clean)
        line_number = index + 1
        if marker_start is None:
            scope = "model"
        else:
            scope = "startup" if index < marker_start else "model" if index < marker_end else "end"
        if command_match:
            code = command_match.group(1).upper()
            rest = clean[command_match.end():]
        else:
            code, rest = "", clean
        values = {}
        invalid_number = False
        fields = list(_FIELD.finditer(rest))
        for field_match in fields:
            key, value = field_match.groups()
            number = float(value)
            if not math.isfinite(number):
                invalid_number = True
                break
            values[key.upper()] = number
        if code in ("G0", "G00", "G1", "G01", "G92"):
            leftover = _FIELD.sub("", rest).strip()
            keys = [m.group(1).upper() for m in fields]
            if leftover or len(keys) != len(set(keys)) or set(keys) - set("XYZEF"):
                invalid_number = True
        start, end = _point(xyz), _point(xyz)
        kind, delta_e, duration, note = "control", None, None, ""

        # Firmware branches are not a script the viewer can evaluate.  Invalidate
        # at entry and exit so no geometry crosses actions that may have happened.
        if code == "M622":
            branch_depth += 1
            invalidate(modes=True)
            nozzle = bed = None
            kind, start, end = "skipped", None, None
            note = "固件条件分支未求值，分支内指令仅列出，不当作已执行。"
            warn("branches", line_number, note)
        elif code == "M623":
            if branch_depth:
                branch_depth -= 1
            else:
                warn("unbalanced_branch", line_number, "出现没有匹配起点的固件条件分支结束。")
            invalidate(modes=True)
            nozzle = bed = None
            kind, start, end = "skipped", None, None
            note = "分支后的机器状态待后续明确指令重新建立。"
        elif branch_depth:
            kind, start, end = "skipped", None, None
            note = "条件分支内指令，执行与否未知。"
        elif invalid_number:
            kind, start, end = "unknown", None, None
            note = "数值超出有限范围，路径状态已清除。"
            invalidate(modes=True)
            warn("invalid_number", line_number, note)
        elif code in ("G90", "G91"):
            if e_mode is not None:
                warn("independent_e_mode", line_number,
                     "回放按 G90/G91 控制 XYZ、M82/M83 独立控制 E；不同固件的模态交互需核对。")
            xyz_mode = "absolute" if code == "G90" else "relative"
        elif code in ("M82", "M83"):
            e_mode = "absolute" if code == "M82" else "relative"
        elif code == "G92":
            for axis, key in enumerate("XYZ"):
                if key in values:
                    coordinate = values[key] * unit_scale
                    if xyz[axis] is None:
                        xyz[axis] = coordinate
                        offsets[axis] = 0.0
                    else:
                        offsets[axis] = xyz[axis] - coordinate
            if "E" in values:
                e_position = values["E"] * unit_scale
            start = end = _point(xyz)
            note = "坐标重置，不产生移动。"
        elif code in ("G0", "G00", "G1", "G01"):
            if "F" in values:
                candidate = values["F"] * unit_scale
                feed = candidate if candidate > 0 else None
                if feed is None:
                    warn("feed", line_number, "进给速度缺失或无效，相关运动耗时未估算。")
            destination = list(xyz)
            for axis, key in enumerate("XYZ"):
                if key not in values:
                    continue
                value = values[key] * unit_scale
                if xyz_mode == "absolute":
                    destination[axis] = value + offsets[axis]
                elif xyz_mode == "relative" and xyz[axis] is not None:
                    destination[axis] = xyz[axis] + value
                else:
                    destination[axis] = None
            if "E" in values:
                e_value = values["E"] * unit_scale
                if e_mode == "relative":
                    delta_e = e_value
                    if e_position is not None:
                        e_position += delta_e
                elif e_mode == "absolute":
                    delta_e = e_value - e_position if e_position is not None else None
                    e_position = e_value
                else:
                    warn("e_mode", line_number, "未明确 M82/M83 挤出模式，相关 E 不判定为已知挤出。")
            else:
                delta_e = 0.0
            end = _point(destination)
            has_xyz = any(key in values for key in "XYZ")
            distance = math.dist(start, end) if start is not None and end is not None else None
            if delta_e is not None and delta_e < -1e-10:
                kind = "retract"
            elif delta_e is not None and delta_e > 1e-10:
                kind = "prime" if distance is not None and distance < 1e-10 or not has_xyz else "extrude"
            elif delta_e is None:
                kind = "unknown"
                note = "绝对 E 起点或挤出模式未知，不能判断本条挤出量。"
                warn("e_origin", line_number, note)
            else:
                kind = "travel" if has_xyz else "control"
            if has_xyz and (start is None or end is None):
                note = (note + " " if note else "") + "起点或终点坐标未知，本条不绘制连线。"
                warn("unknown_position", line_number, "部分运动的起点/终点或 XYZ 模式未知，未虚构原点或连接线。")
            if distance is not None and feed is not None and units_known:
                duration = distance / feed * 60
                total_motion_time += duration
            xyz = destination
        elif code == "G28":
            invalidate()
            start = end = None
            note = "归零位置由机器决定，回放不假设归零后是 XYZ=0。"
            warn("homing", line_number, note)
        elif code in ("G2", "G02", "G3", "G03"):
            invalidate()
            kind, start, end = "unknown", None, None
            note = "此版本不展开圆弧 G2/G3；圆弧及其后的未知起点不绘成直线。"
            warn("arcs", line_number, note)
        elif code == "G21":
            unit_scale, units_known = 1.0, True
        elif code == "G20":
            # Conversion is supported, but state origin remains untouched: a
            # units command changes interpretation, not the current physical point.
            unit_scale, units_known = 25.4, True
        elif code in ("M104", "M109", "M140", "M190"):
            # Extra H/A/B... fields on Bambu temperature commands have private
            # semantics.  Show the source command without inventing a setpoint.
            allowed = {"S", "R", "T"}
            extended = bool(set(values) - allowed) or "T" in values and values["T"] != 0
            if extended:
                kind = "unknown"
                note = "含设备专用温控参数，只列出原指令，不推断目标或到温。"
                if code in ("M104", "M109"):
                    nozzle = None
                else:
                    bed = None
                warn("private_temperature", line_number, note)
            else:
                target = values.get("S", values.get("R"))
                if target is not None and 0 <= target <= 500:
                    if code in ("M104", "M109"):
                        nozzle = target
                    else:
                        bed = target
                else:
                    note = "温度目标缺失或超出回放范围，未将其显示为有效目标。"
                    warn("temperature_range", line_number, note)
                    if code in ("M104", "M109"):
                        nozzle = None
                    else:
                        bed = None
                kind = "wait" if code in ("M109", "M190") else "control"
                note = (note + " " if note else "") + "显示目标温度；未计算实测温度和加热完成时刻。"
        elif code in _BLOCKING:
            kind = "wait"
            note = "等待/暂停指令；回放不会执行，也不推算其结束时刻。"
            if code in ("G4", "G04"):
                # This is the explicit dwell duration only, never heating time.
                duration = values.get("P", 0) / 1000 + values.get("S", 0)
            elif code not in ("M400",):
                invalidate(modes=True)
                nozzle = bed = None
                start = end = None
                note = "换料/暂停期间可能有固件停车或人工移动，后续状态待重新建立。"
                warn("pause_macro", line_number, note)
        elif code in _NONMOVING:
            if code == "M220" and values.get("S", 100) != 100:
                note = "速度倍率未用于运动估时；耗时仍按源文件 F 计算。"
                warn("speed_override", line_number, note)
            if code == "M221" and values.get("S", 100) != 100:
                note = "显示源文件原始 E 变化，未将挤出倍率换算为真实沉积量。"
                warn("flow_override", line_number, note)
        else:
            # T, private G/M and malformed source lines can invoke firmware
            # macros.  State must be re-established before drawing another move.
            invalidate(modes=True)
            nozzle = bed = None
            kind, start, end = "unknown", None, None
            note = "未支持的指令或机器宏，内部动作未知；位置、模态和温度目标待重新建立。"
            warn("unknown_" + (code or "syntax"), line_number,
                 (code + "：" if code else "") + note)
        event = SimulationEvent(line_number, clean, kind, start, end, delta_e, feed,
                                nozzle, bed, scope, layer, duration,
                                start is not None and end is not None, note)
        events.append(event)
        if scope == "model":
            if model_first is None:
                model_first = len(events) - 1
            model_last = len(events)
    if branch_depth:
        warn("open_branch", len(lines), "文件结束时仍有未闭合固件条件分支；相关路径未推断执行。")
    if _cancelled(cancel):
        raise SimulationCancelled("已取消读取 G-code")
    model_events = events[model_first:model_last] if model_first is not None else []
    bounds = _bounds(events)
    model_bounds = _bounds(model_events)
    if bounds is None:
        warn("no_path", 1, "没有可安全绘制的已知线性路径；请检查坐标模式、起点和支持的指令。")
    warnings = ["第 %d 行：%s%s" % (line, message, "（同类 %d 次）" % count if count > 1 else "")
                for line, message, count in warning_groups.values()]
    if progress:
        progress(1.0)
    return SimulationData(str(source.resolve()), events, warnings, dict(Counter(e.kind for e in events)),
                          bounds, model_bounds,
                          (model_first, model_last) if marker_start is not None and model_first is not None else None,
                          marker_start is not None, total_motion_time, marker_source)
