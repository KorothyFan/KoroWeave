# -*- coding: utf-8 -*-
"""命令行入口：分析模型、校验参数、批量生成 G-code。

用法示例：
    python -m vase_studio.cli 某模型.stl -o 输出目录 --printer P2S --nozzle 0.4 --material PETG
    python -m vase_studio.cli 某模型.stl --analyze-only
"""

from __future__ import annotations

import argparse
import math
import os
import sys

from .model import VaseModel
from .weave import WeaveParams, validate, WAVES
from .gcode import generate
from .profiles import (PRINTERS, MATERIALS, NOZZLES, default_settings,
                       default_layer, line_width_default, validate_settings)


def _triple(text, conv=float):
    parts = [p.strip() for p in str(text).split(",") if p.strip()]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("需要三个用逗号分隔的数值（首层,过渡区,其他层）")
    return [conv(x) for x in parts]


def _flow(text):
    try:value=float(text)
    except ValueError:raise argparse.ArgumentTypeError("流量倍率必须是数字")
    if not math.isfinite(value) or not .001<=value<=3:
        raise argparse.ArgumentTypeError("流量倍率必须在 0.001～3 之间（1.0=100%）")
    return value


def build_parser():
    ap = argparse.ArgumentParser(description="花瓶/容器编织纹理 G-code 生成器")
    ap.add_argument("model", help="STL 模型路径")
    ap.add_argument("-o", "--out", default=None, help="输出 gcode 路径或目录")
    ap.add_argument("--n", type=int, default=14, help="cells 数（圆周上的单元数）")
    ap.add_argument("--amp", type=float, default=1.9, help="振幅 A (mm)")
    ap.add_argument("--rows", type=int, default=3, help="每个带的行数 band_rows")
    ap.add_argument("--shift", type=float, default=0.57, help="带间相位错位 band_shift（cell）")
    ap.add_argument("--wave", default="triangle", choices=list(WAVES.keys()), help="波形")
    ap.add_argument("--flat", type=float, default=None, help="无纹理平壁高度 (mm)，仅敞口容器")
    ap.add_argument("--ramp", type=float, default=None, help="渐入区高度 (mm)，仅敞口容器")
    ap.add_argument("--unit", default="auto", choices=["auto", "cm", "mm"], help="模型单位")
    ap.add_argument("--printer", default="P2S", choices=list(PRINTERS.keys()), help="打印机型号")
    ap.add_argument("--nozzle", type=float, default=0.4, choices=NOZZLES, help="喷嘴直径")
    ap.add_argument("--material", default="PETG", choices=list(MATERIALS.keys()), help="耗材")
    ap.add_argument("--layer", type=float, default=None, help="层高 (mm)，默认按喷嘴推荐")
    ap.add_argument("--line-width", type=float, default=None, help="走线宽度 (mm)")
    ap.add_argument("--flow-multiplier",type=_flow,default=1.0,help="相对材料基础流量的倍率，1.0=100%%")
    ap.add_argument("--startup",choices=("vendor","basic"),default=None,help="完整厂商流程或无校准的简化流程")
    ap.add_argument("--no-bed-level",action="store_true",help="不请求打印前调平（实际执行仍由固件/任务开关决定）")
    ap.add_argument("--no-flow-cali",action="store_true",help="不请求完整流量动态校准（保留厂商分支行为）")
    ap.add_argument("--trans", default="2,10", help="低层过渡区起止层，如 2,10")
    ap.add_argument("--t-noz", default=None, help="喷嘴温度 首层,过渡区,其他层")
    ap.add_argument("--t-bed", default=None, help="热床温度 首层,过渡区,其他层")
    ap.add_argument("--fan", default=None, help="风扇速度%% 首层,过渡区,其他层")
    ap.add_argument("--speed", default=None, help="打印速度 mm/s 首层,过渡区,其他层")
    ap.add_argument("--analyze-only", action="store_true", help="只分析模型，不生成")
    return ap


def main(argv=None):
    # Windows pipes otherwise inherit a legacy code page that cannot encode
    # model-check units such as mm². Keep CLI reports readable and exportable.
    if os.name=="nt":
        for stream in (sys.stdout,sys.stderr):
            if hasattr(stream,"reconfigure"):
                stream.reconfigure(encoding="utf-8",errors="replace")
    args = build_parser().parse_args(argv)
    layer_h = args.layer if args.layer is not None else default_layer(args.nozzle)
    line_w = args.line_width if args.line_width is not None else line_width_default(args.nozzle)
    print("读取模型：", args.model)
    m = VaseModel(args.model, layer_height=layer_h, unit=args.unit,
                  printer=args.printer, line_width=line_w)
    m.analyze()
    for s in m.summary_lines():
        print("  " + s)
    print("  可打印性检查：")
    for c in m.checks:
        print("   [%s] %s -- %s" % ("OK" if c.ok else c.level.upper(), c.name, c.detail))
    if not m.printable:
        print("模型不可打印，终止。")
        return 2
    if args.analyze_only:
        return 0

    ts, te = (int(x) for x in args.trans.split(","))
    d = default_settings(args.printer, args.nozzle, args.material,
                         layer_h, args.line_width, m.n_layers, trans_end=te,flow_multiplier=args.flow_multiplier)
    if args.t_noz:
        d.t_noz = dict(zip(("first", "mid", "other"), _triple(args.t_noz, int)))
    if args.t_bed:
        d.t_bed = dict(zip(("first", "mid", "other"), _triple(args.t_bed, int)))
    if args.fan:
        d.fan = dict(zip(("first", "mid", "other"), _triple(args.fan)))
    if args.speed:
        d.speed = dict(zip(("first", "mid", "other"), _triple(args.speed)))
    d.trans_start = ts
    if args.startup is not None:d.startup_mode=args.startup
    d.bed_level=not args.no_bed_level
    d.flow_cali=not args.no_flow_cali

    flat = args.flat if args.flat is not None else (m.solid_bottom_mm + 1.0 if m.kind == "container" else 0.0)
    ramp = args.ramp if args.ramp is not None else (11.0 if m.kind == "container" else 0.0)
    p = WeaveParams(n=args.n, amp=args.amp, band_rows=args.rows, band_shift=args.shift,
                    wave=args.wave, flat_h=flat, ramp_h=ramp)

    print("打印设置：", d.describe())
    iss = list(validate_settings(d, m)) + list(validate(m, p)[0])
    print("参数校验：")
    for i in iss:
        print("   [%s] %s" % (i.level, i.msg))
    if any(i.level == "error" for i in iss):
        print("参数冲突，终止。")
        return 3

    out = args.out
    if out is None:
        out = os.path.splitext(args.model)[0] + ".gcode"
    elif os.path.isdir(out) or not os.path.splitext(out)[1]:
        base = os.path.splitext(os.path.basename(args.model))[0]
        out = os.path.join(out, base + "_weave.gcode")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    st = generate(m, p, out, log=lambda s: print("  " + s), settings=d)
    print("完成：%s" % out)
    print("  %d 层 / %s / 耗材 %.1f g" % (st["layers"], st["time_str"], st["weight_g"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
