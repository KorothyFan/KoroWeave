# -*- coding: utf-8 -*-
"""G-code 生成：Bambu Lab 机型 / 可选喷嘴与耗材 / 单壁螺旋花瓶模式。"""

from __future__ import annotations

import math
import os
import re

import numpy as np

from .profiles import (PrintSettings, default_settings, FILAMENT_D,
                       FIL_AREA, PRINTERS, MATERIALS, ZONE_CN, validate_settings,
                       bead_cross_section)
from .motion import axis_speed_limits, limit_feed
from .machine_start import render_machine
from .bambu_gcode import serialize as serialize_gcode
from .slicer import self_intersects
from .support import analyze_turn, rounded_xy, summarize as summarize_support
from .path_geometry import PreparedPath, turn_projection_intersects
from . import __version__


def viewer_safe_comment(line):
    """Keep upstream attribution from impersonating the G-code producer.

    Bambu Studio 2.9.1 detects its producer name anywhere in a standalone
    comment, including a profile revision or a user model name. That selects
    its native configuration loader instead of the generic G-code viewer.
    Preserve the attribution and revision using the human-readable name;
    executable lines and the viewer's layer/width/height tags stay untouched.
    Feature names must also match the viewer's exact, untranslated role names.
    """
    if line.lstrip().startswith(";"):
        line = line.replace("BambuStudio", "Bambu Studio")
        for old, new in (("; FEATURE: Outer wall（首层）", "; FEATURE: Outer wall"),
                         ("; FEATURE: Outer wall（螺旋花瓶模式）", "; FEATURE: Outer wall"),
                         ("; FEATURE: Bottom shell（实心底同心填充）", "; FEATURE: Bottom surface")):
            line = line.replace(old, new)
        return line
    return line


def fan_s(pct):
    return int(round(max(0.0, min(100.0, pct)) * 255.0 / 100.0))


def inspect_wall_continuity(lines, start_xyz, layer_height):
    """Inspect the serialized model path in G90/M83 state.

    The scope starts immediately after positioning and ends at the last
    wall point, excluding machine preparation and the end-of-print routine.
    Read the written XYZ/E precision, rather than unrounded source geometry.
    This checks uninterrupted commands, not physical bead bonding or firmware
    buffering.  Any unknown command fails closed in strict continuous mode.
    """
    current = tuple(float(value) for value in start_xyz)
    report = {
        "scope": "Model path after initial positioning and before machine end; G90/M83, written XYZ/E precision.",
        "extrusion_moves": 0, "travel_moves": 0, "retractions": 0,
        "extruder_only_moves": 0, "blocking_commands": 0,
        "unknown_commands": 0, "descending_z_moves": 0,
        "vertical_only_moves": 0, "layer_jump_moves": 0,
        "zero_feed_moves": 0, "max_z_step_mm": 0.0,
        "max_segment_mm": 0.0, "start_z_mm": current[2],
        "end_z_mm": current[2], "passed": False,
    }
    # G-code emitted for zone changes uses only these non-blocking controls.
    nonblocking = {"M73", "M104", "M140", "M106", "M107"}
    blocking = {"G4", "G04", "M0", "M00", "M1", "M01", "M25", "M109", "M190", "M191", "M400", "M600"}
    field = re.compile(r"([XYZEF])\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)", re.I)
    first_errors = []
    feed = None
    for line_number, raw in enumerate(lines, 1):
        command = raw.split(";", 1)[0].strip().upper()
        if not command:
            continue
        code = command.split(None, 1)[0]
        issue = None
        if code in blocking:
            report["blocking_commands"] += 1
            issue = "blocking command"
        elif code in ("G0", "G00", "G1", "G01"):
            values = {key.upper(): float(value) for key, value in field.findall(command)}
            if not all(math.isfinite(value) for value in values.values()):
                raise ValueError("连续性检查遇到非有限运动数值")
            destination = tuple(values.get(key, current[i]) for i, key in enumerate("XYZ"))
            delta = tuple(destination[i] - current[i] for i in range(3))
            distance = math.sqrt(sum(value * value for value in delta))
            extrusion = values.get("E", 0.0)
            if "F" in values:
                feed = values["F"]
            if extrusion < 0:
                report["retractions"] += 1
                issue = "retraction"
            if distance > 1e-9:
                report["max_segment_mm"] = max(report["max_segment_mm"], distance)
                report["max_z_step_mm"] = max(report["max_z_step_mm"], abs(delta[2]))
                if extrusion <= 0:
                    report["travel_moves"] += 1
                    issue = "movement without positive extrusion"
                else:
                    report["extrusion_moves"] += 1
                if delta[2] < -1e-8:
                    report["descending_z_moves"] += 1
                    issue = "descending Z"
                if abs(delta[0]) < 1e-9 and abs(delta[1]) < 1e-9:
                    report["vertical_only_moves"] += 1
                    issue = "vertical-only movement"
                if delta[2] > float(layer_height) + 0.00100001:
                    report["layer_jump_moves"] += 1
                    issue = "Z step exceeds one layer"
                if feed is None or feed <= 0:
                    report["zero_feed_moves"] += 1
                    issue = "missing or zero feed"
            elif extrusion != 0:
                report["extruder_only_moves"] += 1
                issue = "extruder-only movement"
            current = destination
        elif code not in nonblocking:
            report["unknown_commands"] += 1
            issue = "unrecognized/modal command"
        if issue and len(first_errors) < 5:
            first_errors.append({"path_line": line_number, "reason": issue, "command": command})
    report["end_z_mm"] = current[2]
    report["max_z_step_mm"] = round(report["max_z_step_mm"], 6)
    report["max_segment_mm"] = round(report["max_segment_mm"], 6)
    report["first_errors"] = first_errors
    report["passed"] = report["extrusion_moves"] > 0 and not any(
        report[key] for key in ("travel_moves", "retractions", "extruder_only_moves",
                               "blocking_commands", "unknown_commands", "descending_z_moves",
                               "vertical_only_moves", "layer_jump_moves", "zero_feed_moves"))
    return report


class Writer:
    def __init__(self, e_per_mm, travel_speed=300.0, axis_limits=None):
        self.lines = []
        self.e = e_per_mm
        self.travel_speed = travel_speed
        self.cur = None
        self.total_len = 0.0
        self.total_e = 0.0
        self.total_t = 0.0
        self.axis_limits=axis_limits
        self.limited_moves=0

    def _speed(self,requested,delta):
        speed=limit_feed(requested,delta,self.axis_limits) if self.axis_limits else requested
        if speed<requested-1e-8:self.limited_moves+=1
        # Keep the written integer F at or below the calculated cap.
        return math.floor(speed*60+1e-8)/60

    def raw(self, s=""):
        self.lines.append(s)

    def comment(self, s):
        self.lines.append("; " + s)

    def _fmt_xy(self, x, y, z):
        return "X%.3f Y%.3f Z%.3f" % (x, y, z)

    def travel(self, x, y, z=None, speed=None):
        speed = self.travel_speed if speed is None else speed
        if self.cur is None:raise ValueError("空走前必须用明确引导动作建立喷头位置")
        x,y,zz=(round(float(v),3) for v in (x,y,self.cur[2] if z is None else z))
        speed=self._speed(speed,(x-self.cur[0],y-self.cur[1],zz-self.cur[2]))
        d = math.hypot(x - self.cur[0], y - self.cur[1])
        if z is not None:
            d = math.hypot(d, zz - self.cur[2])
        self.total_len += d
        self.total_t += d / max(speed, 1e-6)
        self.lines.append("G1 %s F%d" % (self._fmt_xy(x, y, zz), round(speed * 60)))
        self.cur = (x, y, zz)

    def move(self, x, y, z, speed=30.0,extrusion_scale=1.0):
        if self.cur is None:raise ValueError("挤出前必须先定位喷头")
        x,y,z=(round(float(v),3) for v in (x,y,z))
        speed=self._speed(speed,(x-self.cur[0],y-self.cur[1],z-self.cur[2]))
        d = math.hypot(x - self.cur[0], y - self.cur[1]) if self.cur else 0.0
        d = math.hypot(d, z - self.cur[2]) if self.cur else 0.0
        de = self.e * d * extrusion_scale
        self.total_len += d
        self.total_e += de
        self.total_t += d / max(speed, 1e-6)
        self.lines.append("G1 %s E%.5f F%d" % (self._fmt_xy(x, y, z), de, round(speed * 60)))
        self.cur = (x, y, z)

    def retract(self, length=0.8):
        self.lines.append("G1 E-%.3f F2400 ; retract" % length)

    def unretract(self, length=0.8):
        self.lines.append("G1 E%.3f F2400 ; unretract" % length)


# ----------------------------------------------------------------------------
def _fill_rings(Q, spacing=1.0, start=0.5):
    """实心底填充：外轮廓按比例向质心缩放，得到同心环。

    以缩放代替等距内缩，仅接受均值中心在轮廓可见核内的形状。
    spacing 约束径向间距；实际搭接与成型仍需按材料验证。
    """
    c = np.array([np.mean(Q[:, 0]), np.mean(Q[:, 1])])
    # Radial scaling is valid only if this center lies in the polygon kernel.
    # Otherwise a ring can cross a concave notch and print across empty space.
    edge=np.roll(Q,-1,axis=0)-Q
    inward=edge[:,0]*(c[1]-Q[:,1])-edge[:,1]*(c[0]-Q[:,0])
    area=float(np.sum(Q[:,0]*np.roll(Q[:,1],-1)-Q[:,1]*np.roll(Q[:,0],-1)))
    if np.any(inward*(1 if area>=0 else -1)<-1e-7):
        raise ValueError("实心底轮廓不适合径向同心填充：缩放中心不在可见核内，请改用专业切片器的等距填充")
    r = np.hypot(Q[:, 0] - c[0], Q[:, 1] - c[1])
    rmax = float(r.max())
    if rmax < spacing/2:
        return [], c, 0.0
    rings = []
    d = start
    while True:
        f = 1.0 - d / rmax
        if f * rmax < spacing/2:
            break
        rings.append(c + (Q - c) * f)
        d += spacing
    return rings, c, f * rmax


def _center_plug(c, r):
    if r <= 1e-6:
        return None
    ang = np.linspace(0, 2 * math.pi, 24, endpoint=False)
    return np.stack([float(c[0]) + r * np.cos(ang), float(c[1]) + r * np.sin(ang)], axis=1)


# ----------------------------------------------------------------------------
def machine_program_for_model(model,params,settings):
    """Render the startup against the actual first-layer bead envelope."""
    if settings.startup_mode!="vendor":return None
    Q,N,_,_=model.contour(0)
    z=model.layer_z(0)
    P=Q if model.kind=="container" and z<=params.flat_h else params.displace(Q,N,z,model.layer_height,model.height)
    pad=settings.line_w/2+.0005
    bbox=(float(P[:,0].min())-pad,float(P[:,1].min())-pad,
          float(P[:,0].max())+pad,float(P[:,1].max())+pad)
    return render_machine(settings,bbox,model.height,bed_level=settings.bed_level,flow_cali=settings.flow_cali)


def generate(model, params, out_path, progress=None, log=None, settings=None):
    """生成 G-code 文件。返回统计信息 dict。"""
    if settings is None:
        settings = default_settings(printer=model.printer,layer_h=model.layer_height,
                                    line_w=model.line_width,n_layers=model.n_layers)
    s: PrintSettings = settings
    errors=[i.msg for i in validate_settings(s,model) if i.level=="error"]
    if errors:raise ValueError("打印设置无效："+"；".join(errors))
    if s.printer!=model.printer:raise ValueError("打印设置与模型分析的机型不一致，请重新分析")
    if not model.printable:raise ValueError("模型检查未通过，不能导出")
    if abs(s.layer_h - model.layer_height) > 1e-6:
        raise ValueError("打印设置的层高 %.2f 与模型切片层高 %.2f 不一致，请重新分析模型"
                         % (s.layer_h, model.layer_height))

    h = model.layer_height
    lw = s.line_w
    nominal_area = bead_cross_section(lw, h)
    n_layers = model.n_layers
    kind = model.kind
    continuous_wall = getattr(s,"continuous_wall",False)
    base_layers = model.bottom_layers if kind == "container" and not continuous_wall else 0
    prepared_path = PreparedPath(model, params)
    w = Writer(s.e_per_mm,s.travel_speed,axis_speed_limits(s.printer))
    pr = PRINTERS[s.printer]

    def say(msg):
        if log:
            log(msg)

    def prog(p):
        if progress:
            progress(p)

    # ---------------- 起始代码（首层参数） ----------------
    # Native viewers must distinguish vendor purge/calibration moves from
    # model extrusion. Some official purge coordinates lie off the bed.
    w.raw("; FEATURE: Custom")
    z0 = s.zone(0)
    machine_program=None
    if s.startup_mode=="vendor":
        machine_program=machine_program_for_model(model,params,s)
        for line in machine_program["start"].splitlines():w.raw(line)
        say("已渲染厂商启动："+machine_program["metadata"]["machine_profile"])
        if not machine_program["metadata"]["bed_level_request_applied"]:
            say("A1 调平需在发送打印任务时开启；启动模板保留原厂任务开关。")
    else:
        w.raw("; simplified start; no automatic bed measurement or dynamic calibration")
        w.raw("M140 S%d ; 热床（%s）" % (s.t_bed_at(z0), ZONE_CN[z0]))
        w.raw("M104 S%d ; 喷嘴（%s）" % (s.t_noz_at(z0), ZONE_CN[z0]))
        w.raw("G28 ; home all axes")
    # Restore our modal state and first-layer targets after vendor wipe/calibration.
    w.raw("G90")
    w.raw("M83")
    w.raw("G92 E0")
    w.raw("M190 S%d ; 等待热床" % s.t_bed_at(z0))
    w.raw("M109 S%d ; 等待喷嘴" % s.t_noz_at(z0))
    w.raw("M106 S%d ; 风扇 %d%%" % (fan_s(s.fan_at(z0)), int(round(s.fan_at(z0)))))
    w.raw("M220 S100")
    w.raw("M221 S100")
    w.raw("; KERNEL_BODY_START")

    def print_fill(Q, z, speed):
        rings, c, r_last = _fill_rings(Q, spacing=lw,start=lw/2)
        plug = _center_plug(c, max(lw*.1,min(lw/2,r_last)))
        w.raw("; FEATURE: Bottom shell（实心底同心填充）")
        w.raw("; LINE_WIDTH: %.3f" % lw)
        for R in rings:
            w.travel(R[0][0], R[0][1], z, speed=speed)
            _loop(w, R, z, speed, already_at_start=True)
        if plug is not None:
            w.travel(plug[0][0], plug[0][1], z, speed=speed)
            _loop(w, plug, z, speed, already_at_start=True)

    cur_zone = None
    previous_checked=None
    previous_spiral=False
    previous_wall_path=None
    support_rows=[]
    support_mode=getattr(s,'support_mode','check')
    path_start=None
    path_start_xyz=None
    minimum_loop_time=float(getattr(s,"min_loop_s",0.))
    loop_time_limited=0
    for k in range(n_layers):
        z_geo = model.layer_z(k)
        Q, nrm, L, sp = model.contour(k)
        z_print = model.print_z(k)
        is_base = k < base_layers
        zone = s.zone(k)
        spd = s.speed_at(zone)
        first_spd = s.speed_at("first")

        P = prepared_path.contour(k)
        wall_xyz = prepared_path.turn(k,spiral=not (k==0 or is_base))
        m = len(P)
        if P.shape!=Q.shape or not np.isfinite(P).all():
            raise ValueError("第 %d 层产生无效路径坐标" % (k+1))
        if wall_xyz.shape!=(m+1,3) or not np.isfinite(wall_xyz).all():
            raise ValueError("第 %d 圈产生无效的连续路径" % (k+1))
        if params.continuous_geometry and turn_projection_intersects(np.round(wall_xyz[:,:2],3)):
            raise ValueError("第 %d 圈 / Z=%.3f mm 实际螺旋路径的投影存在折返或交叉；请减小起伏幅度、调整带间错位或换带过渡后重新校验" % (k+1,z_print))
        rounded=np.round(P,3)
        if previous_checked is None or not np.array_equal(rounded,previous_checked):
            if self_intersects(rounded):
                raise ValueError("第 %d 层 / Z=%.3f mm 最终输出轮廓自交、回折或相触；请减小起伏幅度或单元数量，必要时修改模型凹陷" % (k+1,z_print))
            previous_checked=rounded
        # Check the displaced path and the nominal bead envelope, not just STL bounds.
        pad=lw/2+.0005  # include the worst-case rounding of emitted XYZ
        if (float(wall_xyz[:,0].min())-pad<0 or float(wall_xyz[:,1].min())-pad<0
                or float(wall_xyz[:,0].max())+pad>pr["build"][0]
                or float(wall_xyz[:,1].max())+pad>pr["build"][1]
                or not 0<z_print<=pr["build"][2]):
            raise ValueError("第 %d 层 / Z=%.3f mm 最终路径（含半线宽）超出 %s 成型空间：X %.3f～%.3f、Y %.3f～%.3f mm；允许 X 0～%.1f、Y 0～%.1f、Z 0～%.1f mm。请减小起伏、缩小模型或核对机型" %
                             (k+1,z_print,pr["display"],float(wall_xyz[:,0].min())-pad,float(wall_xyz[:,0].max())+pad,
                              float(wall_xyz[:,1].min())-pad,float(wall_xyz[:,1].max())+pad,*pr["build"]))
        if minimum_loop_time>0:
            loop_length=float(np.linalg.norm(np.diff(wall_xyz,axis=0),axis=1).sum())
            loop_speed=loop_length/minimum_loop_time
            if loop_speed<spd or (k==0 and loop_speed<first_spd):
                loop_time_limited+=1
            spd=min(spd,loop_speed)
            first_spd=min(first_spd,loop_speed)

        w.raw()
        w.raw("; CHANGE_LAYER")
        w.raw("; Z_HEIGHT: %.3f" % z_print)
        w.raw("; LAYER_HEIGHT: %.3f" % h)
        w.raw("; layer num/total_layer_count: %d/%d" % (k + 1, n_layers))
        w.raw(";LAYER:%d" % k)
        w.raw("M73 P%d" % int(round(100.0 * k / max(1, n_layers))))

        if zone != cur_zone:
            cur_zone = zone
            if k > 0:
                w.raw("M104 S%d ; 喷嘴（%s）" % (s.t_noz_at(zone), ZONE_CN[zone]))
                w.raw("M140 S%d ; 热床（%s）" % (s.t_bed_at(zone), ZONE_CN[zone]))
            w.raw("M106 S%d ; 风扇 %d%%（%s）"
                  % (fan_s(s.fan_at(zone)), int(round(s.fan_at(zone))), ZONE_CN[zone]))

        if k == 0:
            w.raw("; FEATURE: Outer wall（首层）")
            w.raw("; LINE_WIDTH: %.3f" % lw)
            # Establish an explicit hand-off from the machine start sequence.
            # Raise before XY travel, then descend at the Z axis speed limit.
            approach=min(pr["build"][2],max(2.0,z_print+1.0))
            zspeed=min(10.0,w.axis_limits[2]) if w.axis_limits else 10.0
            w.raw("G1 Z%.3f F%d ; vertical clearance before planar positioning" % (approach,round(zspeed*60)))
            w.raw("G1 X%.3f Y%.3f F%d ; planar approach at known clearance" % (P[0][0],P[0][1],round(s.travel_speed*60)))
            w.cur=(round(float(P[0][0]),3),round(float(P[0][1]),3),round(approach,3))
            w.travel(P[0][0],P[0][1],z_print,speed=zspeed)
            w.raw("; WALL_PATH_START")
            path_start=len(w.lines)
            path_start_xyz=w.cur
            _loop(w, P, z_print, first_spd, already_at_start=True)
            if is_base:
                print_fill(Q, z_print, first_spd)
                w.retract()
                w.travel(P[0][0], P[0][1], min(z_print + 0.25,pr["build"][2]))
                w.travel(P[0][0], P[0][1], z_print, speed=spd)
                w.unretract()
        elif is_base:
            w.raw("; FEATURE: Outer wall")
            w.raw("; LINE_WIDTH: %.3f" % lw)
            w.travel(P[0][0], P[0][1], z_print)
            _loop(w, P, z_print, spd, already_at_start=True)
            print_fill(Q, z_print, spd)
            w.retract()
            w.travel(P[0][0], P[0][1], min(z_print + 0.25,pr["build"][2]))
            w.travel(P[0][0], P[0][1], z_print, speed=spd)
            w.unretract()
        else:
            zz0 = k * h
            zz1 = z_print
            # The first actual connector starts at the previous emitted point,
            # not necessarily this contour's nominal seam P[0]. Compare to
            # the preceding actual deposited turn, with no invented closure.
            actual_wall_path=rounded_xy(np.vstack((np.asarray(w.cur[:2]),wall_xyz[1:,:2])))
            if support_mode!='off' and previous_wall_path is not None:
                row=analyze_turn(actual_wall_path,previous_wall_path,lw,mode=support_mode,layer=k+1)
                support_rows.append(row)
                spd*=row['speed_factor']
            w.raw("; FEATURE: Outer wall（螺旋花瓶模式）")
            w.raw("; LINE_WIDTH: %.3f" % lw)
            w.raw("; Z: %.3f -> %.3f" % (zz0, zz1))
            final_rise=zz1-zz0
            if not previous_spiral:
                w.raw("; first spiral above planar wall: extrusion height ramps from zero")
            if final_rise<h-1e-8:
                w.raw("; partial last spiral: final vertical separation %.5f" % final_rise)
            for i in range(1, m + 1):
                zz = float(wall_xyz[i,2])
                p = wall_xyz[i,:2]
                # Integrate vertical separation from the preceding turn.
                # Above a planar wall it starts at zero; above a normal
                # spiral it starts at h. Both end at this turn's rise.
                start_gap=h if previous_spiral else 0.0
                local_height=start_gap+(final_rise-start_gap)*(i-.5)/m
                area_scale=bead_cross_section(lw,local_height)/nominal_area
                w.move(p[0], p[1], zz, spd,extrusion_scale=area_scale)
            previous_spiral=True

        if k==0 or is_base:
            previous_wall_path=rounded_xy(np.vstack((P[0],P[np.arange(1,m+1)%m])))
        else:
            previous_wall_path=actual_wall_path

        prog((k + 1) / n_layers)
        if k % 40 == 0:
            say("已生成 %d/%d 层" % (k + 1, n_layers))

    # Validate actual serialized motion before writing any output file.
    support=summarize_support(support_mode,support_rows)
    if support['severe_turns']:
        say('承托辅助提示：%d 圈的投影偏移达到 0.75 倍线宽，属于大偏移；不自动减速，需核对跨度与实测工艺。' % support['severe_turns'])
    elif support['risk_length_mm']>0:
        say('承托辅助：投影承托不足风险估计 %.1f mm，轻度减速 %d 圈；此判断未经实机标定。' % (support['risk_length_mm'],support['slowed_turns']))
    continuity=inspect_wall_continuity(w.lines[path_start:],path_start_xyz,h)
    continuity["required"]=continuous_wall
    if continuous_wall and not continuity["passed"]:
        raise ValueError("连续单线检查未通过，已停止导出：" + str(continuity["first_errors"]))
    w.raw("; WALL_PATH_END")

    # ---------------- 收尾 ----------------
    w.raw()
    if not machine_program:w.retract()
    w.raw("; KERNEL_BODY_END")
    w.raw("; FEATURE: Custom")
    w.raw("; machine end gcode")
    if machine_program:
        for line in machine_program["end"].splitlines():w.raw(line)
    else:
        w.raw("M400")
        w.raw("G92 E0")
        w.raw("M140 S0")
        w.raw("M104 S0")
        w.raw("M107")
        w.raw("G91")
        lift=max(0.0,min(10.0,pr["build"][2]-model.height))
        w.raw("G1 Z%.3f F600 ; limited to machine Z travel" % lift)
        w.raw("G90")
        w.raw("G1 X10 Y%d F9000" % (pr["build"][1] - 5))
        w.raw("M84")
    w.raw("M73 P100 R0")
    w.raw("; EXECUTABLE_BLOCK_END")

    # ---------------- 统计 & 头部 ----------------
    vol = w.total_e * FIL_AREA / 1000.0
    weight = vol * s.density
    tsec = w.total_t
    tstr = "%dh %dm %ds" % (tsec // 3600, (tsec % 3600) // 60, int(tsec % 60))
    text = serialize_gcode(s, base_layers, w.lines, layers=n_layers,
                           height=model.height, filament_mm=w.total_e,
                           volume_cm3=vol, weight_g=weight, seconds=tsec)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)

    stats = {
        "path": out_path,
        "layers": n_layers,
        "length_mm": w.total_len,
        "filament_mm": w.total_e,
        "volume_cm3": vol,
        "weight_g": weight,
        "seconds": tsec,
        "time_str": tstr,
        "base_layers": base_layers,
        "continuous_wall":continuous_wall,
        "bottom_open":base_layers==0,
        "continuity":continuity,
        "axis_limited_moves":w.limited_moves,
        "support":support,
        "loop_time_limited_turns":loop_time_limited,
        "min_loop_s":minimum_loop_time,
        "machine_start":machine_program["metadata"] if machine_program else {"source":"basic","calibration_execution_verified":False},
    }
    say("G-code 已输出：%s（%d 层，约 %s，耗材 %.1f g）"
        % (os.path.basename(out_path), n_layers, tstr, weight))
    return stats


def _loop(w, P, z, speed, start_index=0, already_at_start=False):
    m = len(P)
    if not already_at_start:
        w.travel(P[start_index][0], P[start_index][1], z, speed=speed)
    for i in range(1, m + 1):
        p = P[(start_index + i) % m]
        w.move(p[0], p[1], z, speed)
