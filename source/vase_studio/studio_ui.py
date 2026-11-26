# -*- coding: utf-8 -*-
"""Desktop presentation layer; the slicing, weave and G-code engines stay shared."""
from __future__ import annotations

import math
import os
import queue
import threading
import time
import traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, font as tkfont

import numpy as np

from . import __version__
from .app_paths import export_directory
from .model import VaseModel
from .weave import WeaveParams, validate, amp_limits, WAVES, wave_value
from .defaults import initial_parameters, course_parameters
from .gcode import generate,machine_program_for_model
from .preview import ToolpathPreview
from .file_drop import install_file_drop
from .numeric_input import PrecisionSpinbox, disable_value_wheel
from .parameter_feedback import ParameterFeedback
from .quick_texture import QuickTexture
from .profiles import (PRINTER_LABELS, PRINTER_KEYS, MATERIAL_LABELS, MATERIAL_KEYS,
                       NOZZLES, PrintSettings, default_settings, layer_options,
                       default_layer, nearest_layer, line_width_default,
                       line_width_range, speed_range, bed_range, nozzle_temp_range,
                       validate_settings, ZONE_CN, SettingIssue, OFFICIAL_MATERIALS)

BG = "#f1f3ef"
PAPER = "#ffffff"
INK = "#24342e"
MUTED = "#63736a"
LINE = "#dce3db"
ACCENT = "#23796b"
SOFT = "#e7f0e9"
WARN = "#916016"
ERROR = "#b73d35"
FONT = "Microsoft YaHei UI"
WAVE_NAMES = {"triangle": "三角波", "sine": "正弦波", "square": "方波", "sawtooth": "锯齿波"}
WAVE_LABELS = {v: k for k, v in WAVE_NAMES.items()}
def _combination_label(printer, nozzle, material):
    label = MATERIAL_LABELS[material] if material == "PLA-Translucent" else material
    return f"{PRINTER_LABELS[printer]} · {nozzle:.1f} mm · {label}"


COMBINATION_PRESETS={_combination_label(printer,nozzle,material):(printer,nozzle,material)
                     for printer in ("A1mini","A1","P2S") for nozzle in (.4,.8) for material in OFFICIAL_MATERIALS}
REPLAY_SPEEDS={"0.5 圈/秒":.5,"1 圈/秒":1.,"3 圈/秒":3.,"10 圈/秒":10.}
SUPPORT_MODES={"仅检查（默认）":"check","轻度减速（最多15%）":"gentle","关闭":"off"}


def _dpi():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _work_area(root):
    """Keep the default window inside the desktop area above the taskbar."""
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top
    except Exception:
        pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


class App(ParameterFeedback, QuickTexture):
    def __init__(self):
        _dpi()
        self.root = tk.Tk()
        disable_value_wheel(self.root)
        from . import __edition__
        self.root.title(f"KoroWeave v{__version__} · {__edition__} · 编织路径工作台")
        try:
            self.root.iconbitmap(default=os.path.join(os.path.dirname(os.path.dirname(__file__)), 'vase_studio.ico'))
        except tk.TclError:
            pass
        self.root.configure(bg=BG)
        self.ui_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.model = None
        self.busy = False
        self.issues = []
        self.q = queue.Queue()
        self._closed = False
        self._trace_job = None
        self._poll_job = None
        self._play_job = None
        self._playing = False
        self._setting_defaults = False
        self._settings_job = None
        self._model_unit = "auto"
        self._last_model_path = None
        self._last_nozzle = 0.4
        self.last_output = None
        self._simulator_window = None
        self._simulator_signature = None
        self._file_drop = None
        self._agent_bridge = None
        self._editors = []
        self._numeric_inputs = {}
        self._var = lambda value: tk.StringVar(master=self.root, value=value)
        initial=initial_parameters()
        self.var_unit = self._var("auto")
        self.var_n = self._var(str(initial.n))
        self.var_amp = self._var(f"{initial.amp:.2f}")
        self.var_amp_mode = self._var({"fixed":"固定毫米幅度","relative":"随截面缩放","none":"保留原始轮廓"}[initial.amp_mode])
        self.var_amp_ratio = self._var(f"{initial.amp_ratio*100:.2f}")
        self.var_rows = self._var(str(initial.band_rows))
        self.var_shift = self._var(f"{initial.band_shift:.2f}")
        self.var_shift_gradient = tk.BooleanVar(master=self.root, value=initial.band_shift_top is not None)
        self.var_shift_top = self._var(f"{initial.band_shift if initial.band_shift_top is None else initial.band_shift_top:.2f}")
        self.var_texture_frame = self._var("跟随截面" if initial.texture_frame=='follow' else "固定于打印床")
        self.var_blend = self._var(f"{initial.blend_turns:.2f}")
        self.var_top_ramp = self._var(f"{initial.top_ramp_h:.2f}")
        self.var_render_mode = self._var("线材体积")
        self.var_wave = self._var(WAVE_NAMES[initial.wave])
        self.var_flat = self._var(f"{initial.flat_h:.2f}")
        self.var_ramp = self._var(f"{initial.ramp_h:.2f}")
        self.var_hint = self._var("导入模型后显示幅度建议")
        self.var_advanced_summary = self._var("")
        self.var_fine_summary = self._var("")
        self._texture_advanced_open = False
        self._texture_fine_open = False
        self._texture_help_window = None
        self.var_progress = tk.DoubleVar(master=self.root, value=100)
        self.var_replay_speed = self._var("3 圈/秒")
        self.var_continuous = tk.BooleanVar(master=self.root, value=True)
        self.var_printer = self._var(PRINTER_LABELS["P2S"])
        self.var_nozzle = self._var("0.4")
        self.var_material = self._var(MATERIAL_LABELS["PETG"])
        self.var_layer = self._var("0.20")
        self.var_lw = self._var(f"{line_width_default(0.4):.2f}")
        self.var_flow = self._var("100")
        self.var_support = self._var("仅检查（默认）")
        self.var_min_loop = self._var("4.0")
        self.var_preset=self._var("拓竹 P2S · 0.4 mm · PETG")
        self.var_startup=self._var("厂商完整流程")
        self.var_bed_level=tk.BooleanVar(master=self.root,value=True)
        self.var_flow_cali=tk.BooleanVar(master=self.root,value=True)
        self.var_ts = self._var("2")
        self.var_te = self._var("10")
        self.var_t_noz = {z:self._var("") for z in ZONE_CN}
        self.var_t_bed = {z:self._var("") for z in ZONE_CN}
        self.var_fan = {z:self._var("") for z in ZONE_CN}
        self.var_spd = {z:self._var("") for z in ZONE_CN}
        self.var_print_hint = self._var("")
        self._configure_styles()
        self._build()
        self._init_parameter_feedback()
        self._write_settings(default_settings())
        self._refresh_print_hints()
        for v in (self.var_n, self.var_amp, self.var_amp_mode, self.var_amp_ratio,
                  self.var_rows, self.var_shift, self.var_shift_gradient, self.var_shift_top,
                  self.var_texture_frame, self.var_blend, self.var_top_ramp,
                  self.var_wave, self.var_flat, self.var_ramp):
            v.trace_add("write", self._params_changed)
        print_vars = [self.var_printer, self.var_nozzle, self.var_material,
                      self.var_layer, self.var_lw, self.var_flow, self.var_support, self.var_ts, self.var_te,
                      self.var_startup,self.var_bed_level,self.var_flow_cali,self.var_min_loop]
        for table in (self.var_t_noz,self.var_t_bed,self.var_fan,self.var_spd):
            print_vars.extend(table.values())
        for v in print_vars:v.trace_add("write",self._print_changed)
        self.var_continuous.trace_add("write",self._continuous_changed)
        self.var_render_mode.trace_add("write",self._render_mode_changed)
        self.root.bind("<Control-o>", lambda e: self.on_open())
        self.root.bind("<Control-s>", lambda e: self.on_generate())
        self.root.bind("<Escape>", lambda e: self._stop_play())
        self.root.update_idletasks()
        sx, sy, sw, sh = _work_area(self.root)
        w = min(round(1380*self.ui_scale), sw-round(32*self.ui_scale))
        h = min(round(900*self.ui_scale), sh-round(70*self.ui_scale))
        self.root.geometry(f"{w}x{h}+{sx+max(0,(sw-w)//2)}+{sy+max(0,(sh-h-round(32*self.ui_scale))//3)}")
        self.root.minsize(min(round(1080*self.ui_scale), w), min(round(700*self.ui_scale), h))
        self._set_actions()
        self._draw_wave()
        self._file_drop = install_file_drop(self.root, self.on_drop_files)
        if self._file_drop.supported:
            self.log("可将一个 STL 拖入窗口。Ctrl+O 导入，Ctrl+S 导出。")
        else:
            self.log("导入 STL，调整纹理后校验并导出。Ctrl+O 导入，Ctrl+S 导出。")
            if self._file_drop.error:
                self.log("拖入暂不可用，请使用“导入 STL…”："+self._file_drop.error,"warn")
        self._poll_job = self.root.after(80, self._poll)
        try:
            from .agent_bridge import StudioAgentBridge
            self._agent_bridge = StudioAgentBridge(self)
        except Exception as exc:
            self.log('本地 Agent 接入暂不可用：'+str(exc),'warn')

    def _configure_styles(self):
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            tkfont.nametofont(name).configure(family=FONT, size=10)
        self.style = ttk.Style(self.root)
        self.style.theme_use("clam")
        s = self.style
        s.configure(".", font=(FONT, 10), background=PAPER, foreground=INK)
        s.configure("TFrame", background=PAPER)
        s.configure("TLabel", background=PAPER, foreground=INK)
        s.configure("TCheckbutton",background=PAPER,foreground=INK)
        s.configure("Muted.TLabel", foreground=MUTED)
        s.configure("TButton", padding=(12, 7), background=PAPER, foreground=INK,
                    bordercolor=LINE, lightcolor=PAPER, darkcolor=PAPER, focusthickness=2,
                    focuscolor=ACCENT, relief="flat")
        s.map("TButton", background=[("disabled", "#f0f2ee"), ("pressed", SOFT), ("active", "#edf2ed")],
              foreground=[("disabled", "#7a867d")], bordercolor=[("focus", ACCENT)])
        s.configure("Primary.TButton", background=ACCENT, foreground=PAPER,
                    bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT, padding=(15, 10))
        s.map("Primary.TButton", background=[("disabled", "#dfe6df"), ("pressed", "#185e53"), ("active", "#1b6a5d")],
              foreground=[("disabled", "#6e7c72"), ("!disabled", PAPER)])
        s.configure("Tool.TButton", padding=(9, 4), borderwidth=0, background=BG)
        s.map("Tool.TButton", background=[("pressed", "#dce7de"), ("active", "#e2e9e1")])
        s.configure("Selected.Tool.TButton", background=SOFT, foreground=ACCENT)
        s.configure("TEntry", fieldbackground="#fbfcfa", foreground=INK, padding=(9, 7),
                    bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, insertcolor=INK)
        s.map("TEntry", bordercolor=[("focus", ACCENT)], fieldbackground=[("disabled", "#eef1ec")])
        s.configure("TSpinbox", fieldbackground="#fbfcfa", foreground=INK, padding=(9, 7),
                    bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, insertcolor=INK,
                    arrowcolor=ACCENT, arrowsize=round(12*self.ui_scale))
        s.map("TSpinbox", bordercolor=[("invalid", ERROR), ("focus", ACCENT)],
              fieldbackground=[("disabled", "#eef1ec"), ("invalid", "#fff1ef")],
              foreground=[("disabled", "#7a867d")], arrowcolor=[("disabled", "#7a867d")])
        s.configure("TCombobox", fieldbackground="#fbfcfa", background=PAPER, padding=(9, 6),
                    bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, arrowcolor=MUTED)
        s.map("TCombobox", bordercolor=[("invalid", ERROR), ("focus", ACCENT)],
              fieldbackground=[("disabled", "#eef1ec"), ("invalid", "#fff1ef"), ("readonly", "#fbfcfa")],
              foreground=[("disabled", "#7a867d"), ("!disabled", INK)],
              selectbackground=[("readonly", "#fbfcfa")], selectforeground=[("readonly", INK)])
        s.configure("TSeparator", background=LINE)
        s.configure("Horizontal.TProgressbar", troughcolor="#e2e8df", background=ACCENT,
                    borderwidth=0, lightcolor=ACCENT, darkcolor=ACCENT, thickness=3)
        s.configure("Horizontal.TScale", background=BG, troughcolor="#dce5db", borderwidth=0)
        s.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        s.configure("TNotebook.Tab", padding=(14, 7), background=BG, foreground=MUTED)
        s.map("TNotebook.Tab", background=[("selected", PAPER)], foreground=[("selected", INK)])
        self.root.option_add("*TCombobox*Listbox.font", (FONT, 10))
        self.root.option_add("*TCombobox*Listbox.background", PAPER)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)

    def _label(self, parent, text, size=10, color=INK, bold=False, bg=PAPER, **kwargs):
        kwargs.setdefault("anchor", "w")
        kwargs.setdefault("justify", "left")
        if "wraplength" in kwargs:
            kwargs["wraplength"] = round(kwargs["wraplength"] * self.ui_scale)
        return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                        fg=color, bg=bg, **kwargs)

    def _build(self):
        header = tk.Frame(self.root, bg=PAPER, padx=round(24*self.ui_scale), pady=round(15*self.ui_scale))
        header.pack(fill="x")
        brand = tk.Frame(header, bg=PAPER)
        brand.pack(side="left")
        self._label(brand, "KoroWeave", 19, bold=True).pack(side="left")
        self._label(brand, "编织路径工作台", 10, MUTED).pack(side="left", padx=(18, 0), pady=(5, 0))
        self.btn_open = ttk.Button(header, text="导入 STL…", command=self.on_open)
        self.btn_open.pack(side="right")
        self.btn_course = ttk.Button(header, text="课程示例", command=self.on_course_sample)
        self.btn_course.pack(side="right", padx=(0,8))
        self.btn_simulate = ttk.Button(header, text="G-code 回放…", command=self.on_simulate)
        self.btn_simulate.pack(side="right", padx=(0,8))
        self.lbl_profile = self._label(header, "", 10, MUTED)
        self.lbl_profile.pack(side="right", padx=24)
        tk.Frame(self.root, height=1, bg=LINE).pack(fill="x")

        main = tk.Frame(self.root, bg=BG)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.columnconfigure(1, weight=0, minsize=round(390*self.ui_scale))
        main.rowconfigure(0, weight=1)
        left = tk.Frame(main, bg=BG, padx=round(24*self.ui_scale), pady=round(18*self.ui_scale))
        left.grid(row=0, column=0, sticky="nsew")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(2, weight=1)

        model_header = tk.Frame(left, bg=BG)
        model_header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self.lbl_file = self._label(model_header, "从一个模型开始", 17, bold=True, bg=BG)
        self.lbl_file.pack(anchor="w")
        self.lbl_meta = self._label(model_header, "支持敞口容器、通筒与连续单壁曲面 · 可拖入 STL", 10, MUTED, bg=BG)
        self.lbl_meta.pack(anchor="w", pady=(5, 0))

        tools = tk.Frame(left, bg=BG)
        tools.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        self.cb_render_mode = ttk.Combobox(tools, textvariable=self.var_render_mode,
                                         values=["线材体积", "细线路径"], state="readonly", width=9)
        self.cb_render_mode.pack(side="left")
        self._view_buttons = {}
        for key, title in [("perspective", "透视"), ("top", "顶视"), ("front", "正视")]:
            b = ttk.Button(tools, text=title, style="Tool.TButton", command=lambda k=key: self._view(k))
            b.pack(side="left", padx=(12 if key == "perspective" else 2, 0))
            self._view_buttons[key] = b
        ttk.Button(tools, text="重置视角", style="Tool.TButton", command=self._reset_view).pack(side="right")
        self.btn_repair_header = ttk.Button(tools, text="修复模型", style="Tool.TButton", command=self.on_repair)
        self.btn_repair_header.pack(side="right",padx=(4,8))
        self.preview = ToolpathPreview(left, bg=BG)
        self.preview.set_render_mode("material")
        self.preview.set_material_dimensions(float(self.var_lw.get()), float(self.var_layer.get()))
        self.preview.set_continuous_wall(self.var_continuous.get())
        self.preview.grid(row=2, column=0, sticky="nsew")
        self.preview.bind("<<PreviewUpdated>>", self._sync_view_buttons)
        self._view_buttons["perspective"].configure(style="Selected.Tool.TButton")

        replay = tk.Frame(left, bg=BG)
        replay.grid(row=3, column=0, sticky="ew", pady=(10, 12))
        controls = tk.Frame(replay, bg=BG)
        controls.pack(fill="x")
        self.btn_play = ttk.Button(controls, text="播放路径", style="Tool.TButton", command=self._toggle_play)
        self.btn_play.pack(side="left")
        self.btn_previous = ttk.Button(controls, text="上一圈", style="Tool.TButton", command=lambda:self._step_turn(-1))
        self.btn_previous.pack(side="left", padx=(6,0))
        self.btn_next = ttk.Button(controls, text="下一圈", style="Tool.TButton", command=lambda:self._step_turn(1))
        self.btn_next.pack(side="left", padx=(2,12))
        self.cb_replay_speed = ttk.Combobox(controls, textvariable=self.var_replay_speed,
                                          values=list(REPLAY_SPEEDS), state="readonly", width=10)
        self.cb_replay_speed.pack(side="left")
        scrubber = tk.Frame(replay, bg=BG)
        scrubber.pack(fill="x", pady=(7,0))
        self.scale_progress = ttk.Scale(scrubber, from_=0, to=100, variable=self.var_progress, command=self._progress_changed)
        self.scale_progress.pack(side="left", fill="x", expand=True, padx=12)
        self.lbl_replay = self._label(scrubber, "100%", 10, MUTED, bg=BG, width=15, anchor="e")
        self.lbl_replay.pack(side="right")
        self.lbl_path_mode = self._label(replay, "全层外壁 · 连续单线（开底）", 9, MUTED, bg=BG)
        self.lbl_path_mode.pack(anchor="w", pady=(3,0))
        self._label(replay, ToolpathPreview.INTERACTION_HINT, 9, MUTED, bg=BG).pack(anchor="w", pady=(3,0))

        details = self.nb_details = ttk.Notebook(left, height=round(138*self.ui_scale))
        details.grid(row=4, column=0, sticky="ew")
        self.txt_info = self._text_tab(details, "模型检查")
        self.txt_log = self._text_tab(details, "运行日志")
        self.txt_parameters = self._text_tab(details, "参数诊断")
        for text in (self.txt_info, self.txt_log, self.txt_parameters):
            text.tag_configure("ok", foreground=ACCENT)
            text.tag_configure("err", foreground=ERROR)
            text.tag_configure("warn", foreground=WARN)
            text.tag_configure("title", font=(FONT, 10, "bold"), spacing1=8, spacing3=4)
            text.tag_configure("dim", foreground=MUTED)
        self.info("尚未导入模型", "title")
        self.info("导入后可查看尺寸、轮廓闭合情况与模型检查结果。", "dim")
        self.info("线材体积按设定线宽与圈高显示孔隙和遮挡，实际下垂与粘接需通过打印验证。", "dim")

        right = tk.Frame(main, bg=PAPER, width=round(390*self.ui_scale))
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_propagate(False)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.nb_settings = ttk.Notebook(right)
        self.nb_settings.grid(row=0,column=0,sticky="nsew")
        self.nb_settings.bind("<<NotebookTabChanged>>",self._settings_tab_changed)
        self._sidebar_canvases=[]
        panel=self._settings_tab("纹理设置")
        print_panel=self._settings_tab("打印设置")
        startup_panel=self._settings_tab("启动与校准")
        self.root.bind("<MouseWheel>",self._sidebar_wheel,add="+")

        self._label(panel, "编织纹理", 16, bold=True).pack(anchor="w")
        self._label(panel, "先拖动直观控制条，再按需精调基础数字。", 9, MUTED).pack(anchor="w", pady=(5, 16))
        unitrow = tk.Frame(panel, bg=PAPER)
        unitrow.pack(fill="x", pady=(0, 16))
        self._label(unitrow, "导入单位", 10).pack(side="left")
        self.cb_unit = ttk.Combobox(unitrow, textvariable=self.var_unit, values=["auto", "mm", "cm"], state="readonly", width=8)
        self.cb_unit.pack(side="right")
        self._editors.append((self.cb_unit, "readonly"))
        self._label(panel, "单位选择在下一次导入时生效", 9, MUTED).pack(anchor="w", pady=(0, 14))
        ttk.Separator(panel).pack(fill="x", pady=(0, 16))
        self._build_quick_texture(panel)
        self._build_basic_texture(panel)
        ttk.Button(panel, text="查看参数问题与范围", command=lambda:self.nb_details.select(self.txt_parameters.master)).pack(fill="x", pady=(0, 12))
        ttk.Button(panel, text="参数怎么调？查看教学", command=self.on_texture_help).pack(fill="x", pady=(0, 14))
        self.btn_texture_advanced = ttk.Button(panel, text="展开进阶纹理设置", command=self._toggle_texture_advanced)
        self.btn_texture_advanced.pack(fill="x", pady=(0, 6))
        self.lbl_advanced_summary = self._label(panel, "", 9, MUTED, wraplength=300)
        self.lbl_advanced_summary.configure(textvariable=self.var_advanced_summary)
        self.lbl_advanced_summary.pack(fill="x", pady=(0, 16))
        self.texture_advanced = advanced = tk.Frame(panel, bg=PAPER)
        self._label(advanced, "起伏方式与首尾控制", 11, bold=True).pack(anchor="w", pady=(2, 8))
        self._label(advanced, "起伏方式", 9, MUTED).pack(anchor="w", pady=(0, 6))
        self.cb_amp_mode = ttk.Combobox(advanced, textvariable=self.var_amp_mode,
                                       values=["随截面缩放", "固定毫米幅度", "保留原始轮廓"], state="readonly")
        self.cb_amp_mode.pack(fill="x", pady=(0, 12))
        self._editors.append((self.cb_amp_mode, "readonly"))
        self.lbl_amp_mode_help = self._label(advanced, "", 9, MUTED, wraplength=290)
        self.lbl_amp_mode_help.pack(anchor="w", pady=(0, 14))
        toprow = tk.Frame(advanced, bg=PAPER)
        toprow.pack(fill="x", pady=(0, 5))
        self._label(toprow, "顶部渐出 · mm", 9, MUTED).pack(side="left")
        self.e_top_ramp = self._numeric_entry(toprow, self.var_top_ramp, "top_ramp", width=9)
        self.e_top_ramp.pack(side="right")
        self._label(advanced, "在顶部这段高度内逐渐减弱起伏；0 为关闭。", 9, MUTED, wraplength=290).pack(anchor="w", pady=(0, 18))
        self._label(advanced, "纹理参照", 9, MUTED).pack(anchor="w", pady=(0, 6))
        self.cb_texture_frame = ttk.Combobox(advanced, textvariable=self.var_texture_frame,
                                            values=["跟随截面", "固定于打印床"], state="readonly")
        self.cb_texture_frame.pack(fill="x", pady=(0, 6))
        self._editors.append((self.cb_texture_frame, "readonly"))
        self._label(advanced, "跟随模型已有的截面扭转；不会额外扭转 STL。", 9, MUTED, wraplength=290).pack(anchor="w", pady=(0, 18))
        self.lbl_hint = tk.Label(advanced, textvariable=self.var_hint, font=(FONT, 9),
                                 fg=ACCENT, bg=SOFT, justify="left", anchor="w", padx=round(10*self.ui_scale), pady=round(10*self.ui_scale), wraplength=round(270*self.ui_scale))
        self.lbl_hint.pack(fill="x", pady=(0, 18))
        ttk.Separator(advanced).pack(fill="x", pady=(0, 17))
        self._label(advanced, "底部与渐入", 11, bold=True).pack(anchor="w", pady=(0, 5))
        self._label(advanced, "敞口容器可设置；通筒与单壁曲面保持端口开放。", 9, MUTED, wraplength=290).pack(anchor="w", pady=(0, 12))
        self.e_flat, self.e_ramp = self._entry_pair(advanced, "平壁高度 · mm", self.var_flat, "渐入高度 · mm", self.var_ramp, ("flat", "ramp"))
        self.e_flat.configure(state="disabled")
        self.e_ramp.configure(state="disabled")
        self.texture_fine_header = fine_header = tk.Frame(panel, bg=PAPER)
        fine_header.pack(fill="x")
        self.btn_texture_fine = ttk.Button(fine_header, text="展开精细纹理设置", command=self._toggle_texture_fine)
        self.btn_texture_fine.pack(fill="x", pady=(0, 6))
        self.lbl_fine_summary = self._label(fine_header, "", 9, MUTED, wraplength=300)
        self.lbl_fine_summary.configure(textvariable=self.var_fine_summary)
        self.lbl_fine_summary.pack(fill="x", pady=(0, 16))
        self.texture_fine = fine = tk.Frame(panel, bg=PAPER)
        self._label(fine, "沿高度细调错位", 11, bold=True).pack(anchor="w", pady=(2, 9))
        self._label(fine, "先用基础区确定花纹，再调整带与带之间的变化。", 9, MUTED, wraplength=290).pack(anchor="w", pady=(0, 12))
        self.check_shift_gradient = ttk.Checkbutton(fine, text="错位从底部向顶部渐变", variable=self.var_shift_gradient)
        self.check_shift_gradient.pack(anchor="w", pady=(0, 10))
        self._editors.append((self.check_shift_gradient, "normal"))
        self.e_shift_top, self.e_blend = self._entry_pair(fine, "顶部错位 · cell", self.var_shift_top, "换带过渡 · 圈", self.var_blend, ("shift", "blend"))
        self.lbl_shift_help = self._label(fine, "", 9, MUTED, wraplength=290)
        self.lbl_shift_help.pack(anchor="w", pady=(0, 16))
        self.texture_after_advanced = after = tk.Frame(panel, bg=PAPER)
        after.pack(fill="x")
        self.btn_repair = ttk.Button(after, text="修复模型并重新检查", command=self.on_repair)
        self.btn_repair.pack(fill="x", pady=(0, 6))
        self._label(after, "模型清理与连续走线检查；原始 STL 不会被改写。", 9, MUTED, wraplength=290).pack(anchor="w", pady=(0, 12))
        self._label(after, "机型、耗材与层高在「打印设置」中调整。", 9, MUTED, wraplength=310).pack(anchor="w", pady=(0, 10))
        self._build_print_tab(print_panel,startup_panel)

        footer = tk.Frame(right, bg=PAPER, padx=round(22*self.ui_scale), pady=round(17*self.ui_scale))
        footer.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.lbl_field_feedback = self._label(footer, "点击参数可查看当前值和范围；详细限制见「参数诊断」。", 9, MUTED, wraplength=300)
        self.lbl_field_feedback.pack(fill="x", pady=(0, 10))
        self.lbl_validation = self._label(footer, "先导入模型，再设置纹理", 9, MUTED, wraplength=290)
        self.lbl_validation.pack(anchor="w", pady=(0, 10))
        actions = tk.Frame(footer, bg=PAPER)
        actions.pack(fill="x")
        self.btn_check = ttk.Button(actions, text="校验参数", command=self.on_check)
        self.btn_check.pack(side="left")
        self.btn_gen = ttk.Button(actions, text="导出 G-code…", style="Primary.TButton", command=self.on_generate)
        self.btn_gen.pack(side="right")
        other_exports=tk.Frame(footer,bg=PAPER)
        other_exports.pack(fill="x",pady=(8,0))
        self.btn_3mf=ttk.Button(other_exports,text="导出切片 3MF…",command=self.on_export_3mf)
        self.btn_3mf.pack(side="left",fill="x",expand=True,padx=(0,4))
        self.btn_gh = ttk.Button(other_exports, text="导出 .gh…", command=self.on_export_gh)
        self.btn_gh.pack(side="right",fill="x",expand=True,padx=(4,0))

        self.pbar = ttk.Progressbar(self.root, mode="determinate", maximum=100)
        self.pbar.pack(fill="x")
        status = tk.Frame(self.root, bg=PAPER, padx=24, pady=8)
        status.pack(fill="x")
        self.lbl_state = self._label(status, "就绪 · 等待导入", 9, MUTED)
        self.lbl_state.pack(side="left")
        self.lbl_output = self._label(status, "本地处理 · G-code / 3MF / .gh", 9, MUTED)
        self.lbl_output.pack(side="right")
        ttk.Button(status,text="MCP / Agent 接入",command=self.on_mcp_help).pack(side="right",padx=(10,18))

    def on_mcp_help(self):
        from .agent_bridge import show_connection_help
        show_connection_help(self)

    def _build_basic_texture(self, panel):
        self.texture_basic = basic = tk.Frame(panel, bg=PAPER)
        basic.pack(fill="x")
        self._label(basic, "波形", 9, MUTED).pack(anchor="w", pady=(0, 6))
        self.cb_wave = ttk.Combobox(basic, textvariable=self.var_wave, state="readonly", values=list(WAVE_NAMES.values()))
        self.cb_wave.pack(fill="x")
        self._editors.append((self.cb_wave, "readonly"))
        self.wave_canvas = tk.Canvas(basic, height=round(45*self.ui_scale), bg=PAPER, highlightthickness=0)
        self.wave_canvas.pack(fill="x", pady=(8, 12))
        self.wave_canvas.bind("<Configure>", lambda e: self._draw_wave())

        def fields():
            row = tk.Frame(basic, bg=PAPER)
            row.pack(fill="x", pady=(0, 14))
            for col in (0, 1):
                row.columnconfigure(col, weight=1, uniform="basic-texture")
            result = []
            for col in (0, 1):
                field = tk.Frame(row, bg=PAPER)
                field.grid(row=0, column=col, sticky="nsew", padx=(0, 7) if col == 0 else (7, 0))
                result.append(field)
            return result

        left, right = fields()
        self._label(left, "单元数量 n", 9, MUTED).pack(anchor="w", pady=(0, 6))
        self.e_cells = self._numeric_entry(left, self.var_n, "cells")
        self.e_cells.pack(fill="x")
        self._label(left, "一圈重复多少个花纹。", 9, MUTED, wraplength=140).pack(anchor="w", pady=(5, 0))
        self._label(right, "每带圈数", 9, MUTED).pack(anchor="w", pady=(0, 6))
        self.e_rows = self._numeric_entry(right, self.var_rows, "rows")
        self.e_rows.pack(fill="x")
        self._label(right, "绕多少圈后换一带。", 9, MUTED, wraplength=140).pack(anchor="w", pady=(5, 0))

        left, right = fields()
        self.lbl_basic_amp = self._label(left, "起伏 · %", 9, MUTED)
        self.lbl_basic_amp.pack(anchor="w", pady=(0, 6))
        self.basic_amp_slot = tk.Frame(left, bg=PAPER)
        self.basic_amp_slot.pack(fill="x")
        # Both original variables/entries survive mode changes. Only the active
        # entry is mapped, avoiding any silent conversion or duplicate amplitude.
        self.e_amp = self._numeric_entry(self.basic_amp_slot, self.var_amp, "amplitude")
        self.e_ratio = self._numeric_entry(self.basic_amp_slot, self.var_amp_ratio, "ratio")
        self.lbl_basic_amp_off = self._label(self.basic_amp_slot, "原始轮廓", 10, MUTED, bg="#eef1ec", padx=9, pady=7)
        self.lbl_basic_amp_help = self._label(left, "", 9, MUTED, wraplength=140)
        self.lbl_basic_amp_help.pack(anchor="w", pady=(5, 0))
        self._label(right, "错位 · cell", 9, MUTED).pack(anchor="w", pady=(0, 6))
        self.e_shift = self._numeric_entry(right, self.var_shift, "shift")
        self.e_shift.pack(fill="x")
        self._label(right, "0 对齐；0.5 错半个花纹。", 9, MUTED, wraplength=140).pack(anchor="w", pady=(5, 0))
        self._label(basic, "幅度与错位共同影响孔隙，线宽和每圈升高也会影响结果。", 9, MUTED, wraplength=300).pack(anchor="w", pady=(0, 12))

    def _toggle_texture_advanced(self):
        self._texture_advanced_open = not self._texture_advanced_open
        if self._texture_advanced_open:
            self.texture_advanced.pack(fill="x", before=self.texture_fine_header, pady=(0, 14))
        else:
            self.texture_advanced.pack_forget()
        self.btn_texture_advanced.configure(text="收起进阶纹理设置" if self._texture_advanced_open else "展开进阶纹理设置")
        self.root.after_idle(self._draw_wave)

    def _toggle_texture_fine(self):
        self._texture_fine_open = not self._texture_fine_open
        if self._texture_fine_open:
            self.texture_fine.pack(fill="x", before=self.texture_after_advanced, pady=(0, 14))
        else:
            self.texture_fine.pack_forget()
        self.btn_texture_fine.configure(text="收起精细纹理设置" if self._texture_fine_open else "展开精细纹理设置")

    def on_texture_help(self):
        """Open local, non-modal lessons; all controls remain keyboard reachable."""
        if self._texture_help_window is not None:
            try:
                if self._texture_help_window.winfo_exists():
                    self._texture_help_window.deiconify()
                    self._texture_help_window.lift()
                    return
            except tk.TclError:
                pass
        window = self._texture_help_window = tk.Toplevel(self.root)
        window.title("纹理参数教学 · KoroWeave")
        window.configure(bg=PAPER)
        window.geometry(f"{round(690*self.ui_scale)}x{round(620*self.ui_scale)}")
        window.minsize(round(470*self.ui_scale), round(350*self.ui_scale))
        self._label(window, "从基础五项开始", 17, bold=True).pack(anchor="w", padx=22, pady=(20, 6))
        self._label(window, "每次只改一项，查看预览，再校验导出。", 10, MUTED).pack(anchor="w", padx=22, pady=(0, 15))
        tabs = ttk.Notebook(window)
        tabs.pack(fill="both", expand=True, padx=18, pady=(0, 12))
        lessons = [
            ("快速上手", "先完成一个基本流程\n\n"
             "1. 导入适合连续走线的花瓶或单壁模型，确认单位与模型检查结果。也可以先点击“课程示例”。\n\n"
             "直观调节可选两种模式：起伏＋错位分别调数字；镂空倾向在点击计算依据后，按本模型已测透空评分选择起伏＋错位组合。不是将错位线性推向0.5。先看计算范围，再拖动镂空条。\n\n"
             "2. 基础区只需关注五项：波形、单元数量、每带圈数、起伏、错位。先保留默认值，每次只改一项。\n\n"
             "3. 一圈花纹太碎，就减小单元数量；起伏太弱或太强，就调当前的起伏；相邻带过于对齐，就观察接近 0.5 cell 的错位。\n\n"
             "4. 用线材体积查看线宽、圈高与前后遮挡，用细线路径检查走线。视角变化不改变打印路径。\n\n"
             "5. 点击“校验参数”，处理错误和风险提示，再导出 G-code。预览不能代替实机试打。\n\n"
             "灰色字段为什么不能改？\n"
             "当前模式未使用该项、模型类型不适用，或程序正在处理任务时，字段会禁用。进阶与精细区独立折叠，只收起显示，不会关闭其中仍在生效的设置；各自摘要会列出它们。\n\n"
             "想继续用毫米调起伏？\n"
             "展开进阶纹理设置，将“起伏方式”选为“固定毫米幅度”，基础区起伏会显示 mm。切换模式会改变路径，不会自动换算或丢掉另一个模式的备用数值。"),
            ("基础参数", "波形\n"
             "三角波偏折线，正弦波较柔和，方波和锯齿波更尖锐。下方小图帮助理解单个周期，实际孔隙仍需在模型预览中观察。\n\n"
             "单元数量 n\n"
             "沿一圈基础轮廓重复多少次纹理。14 表示约 14 个起伏单元。调大后同一圈的花纹更多、更窄；细腰处需要检查局部回折。\n\n"
             "每带圈数\n"
             "多少圈组成一带，再进入下一带错位纹理。例如 3 表示每 3 圈一带。调大会让竖向换带变慢，不会改变打印层高。\n\n"
             "起伏 · mm（固定毫米幅度）\n"
             "控制路径沿原轮廓法线向内、向外偏移的名义幅度。2.10 mm 表示完整起伏区约 ±2.10 mm，位移峰谷差约 4.20 mm；渐入和渐出区会减弱。这不是孔洞大小。\n\n"
             "起伏 · %（随截面缩放）\n"
             "按当地轮廓尺寸计算，宽处较大、细处收小。幅度＝比例×基础轮廓周长÷2π。例如等效半径 20 mm 时，3% 对应名义 0.60 mm。百分比不是模型高度或线宽的百分比。\n\n"
             "错位 · cell\n"
             "相邻带错开多少个纹理周期，逐带累积。1 cell 是完整周期，不是固定毫米；一圈周长L、单元数n时，一周期约L/n。0.48与0.52排列不同；0.5不等于最大开孔率。无过渡的稳定带里0和1对齐；开启换带过渡后，两者中间路径不必相同。\n\n"
             "孔隙由哪些设置共同决定？\n"
             "起伏、错位、每带圈数、线宽、每圈升高和模型形状都会影响孔隙。加大起伏不保证更镂空，也可能先发生局部折返。"),
            ("进阶参数", "起伏方式\n"
             "固定毫米模式直接指定幅度；比例模式随截面变化；“保留原始轮廓”不额外添加纹理，适合本身已编织的 STL。此时基础区的新增纹理参数停用，备用数值保留。\n\n"
             "顶部渐出 · mm\n"
             "在顶部最后指定高度内逐渐将新增起伏减至零。2 mm 表示最后 2 mm 收弱，0 表示关闭。它不会自动封顶、密封或补孔。\n\n"
             "纹理参照\n"
             "“跟随截面”参照模型已有的截面扭转；“固定于打印床”以打印床方向为参照。它不额外扭转 STL。\n\n"
             "平壁高度 / 渐入高度\n"
             "在支持的敞口容器上，下部先保持平壁，再逐渐增加起伏。通筒和单壁曲面不使用实体底部参数；禁用的值不会覆盖其开放端口。\n\n"
             "怎样做可靠的对比？\n"
             "使用同一模型、同一视角、同一线宽与圈高，每次只改一个设置。先查看孔隙、回折和承托，再校验导出。"),
            ("精细参数", "什么时候需要精细设置？\n"
             "基础区已经决定了主要花纹。只有想让错位沿高度变化，或让换带更柔和时，再展开“精细纹理设置”；不必一次调整全部参数。\n\n"
             "错位从底部向顶部渐变 / 顶部错位 · cell\n"
             "开启后，相邻带之间的错位随高度逐渐变化到“顶部错位”。这是上部每次换带的错位终值，不是整个模型累计只转这么多。关闭后，顶部错位备用值不生效。\n\n"
             "练习：保留基础错位 0.50 cell，开启渐变，把顶部错位改为 0.25 cell。在同一视角下比较上部与下部的带间排列；不满意时取消渐变即可恢复恒定错位。\n\n"
             "换带过渡 · 圈\n"
             "用换带前的部分圈程逐渐移动波峰位置，0 保持分带切换。它独立于顶部错位渐变，渐变关闭时仍可使用；不会插入打印暂停。\n\n"
             "练习：保持其他参数不变，先比较 0 与较小的非零过渡值，观察带与带之间波峰位置如何衔接。参数必须通过校验，不能超出每带圈数允许的范围。\n\n"
             "折叠会取消效果吗？\n"
             "不会。精细区收起后仍显示自己的生效摘要；想关闭效果，应取消渐变并把换带过渡设为 0。进阶区与精细区可以分别展开，所有原数值都会保留。"),
        ]
        for name, content in lessons:
            frame = ttk.Frame(tabs)
            tabs.add(frame, text=name)
            bar = ttk.Scrollbar(frame, orient="vertical")
            bar.pack(side="right", fill="y")
            text = tk.Text(frame, wrap="word", bd=0, relief="flat", bg=PAPER, fg=INK,
                           font=(FONT, 10), padx=15, pady=14, spacing3=4,
                           selectbackground=SOFT, yscrollcommand=bar.set, takefocus=True)
            text.pack(fill="both", expand=True)
            bar.configure(command=text.yview)
            text.insert("1.0", content)
            text.configure(state="disabled")
        ttk.Button(window, text="关闭教学", command=window.destroy).pack(anchor="e", padx=18, pady=(0, 14))
        window.bind("<Escape>", lambda _event: window.destroy())

    def _settings_tab(self,name):
        tab=ttk.Frame(self.nb_settings)
        self.nb_settings.add(tab,text=name)
        tab.columnconfigure(0,weight=1)
        tab.rowconfigure(0,weight=1)
        canvas=tk.Canvas(tab,bg=PAPER,highlightthickness=0,width=round(390*self.ui_scale))
        canvas.grid(row=0,column=0,sticky="nsew")
        bar=ttk.Scrollbar(tab,orient="vertical",command=canvas.yview)
        bar.grid(row=0,column=1,sticky="ns")
        canvas.configure(yscrollcommand=bar.set)
        panel=tk.Frame(canvas,bg=PAPER,padx=round(22*self.ui_scale),pady=round(18*self.ui_scale))
        win=canvas.create_window((0,0),window=panel,anchor="nw")
        panel.bind("<Configure>",lambda e:canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",lambda e:canvas.itemconfigure(win,width=e.width))
        self._sidebar_canvases.append(canvas)
        return panel

    def _sidebar_wheel(self,event):
        for canvas in self._sidebar_canvases:
            if (canvas.winfo_viewable() and canvas.winfo_rootx()<=event.x_root<canvas.winfo_rootx()+canvas.winfo_width()
                    and canvas.winfo_rooty()<=event.y_root<canvas.winfo_rooty()+canvas.winfo_height()):
                canvas.yview_scroll(int(-event.delta/120),"units")
                return "break"

    def _settings_tab_changed(self,event=None):
        # Unmapped readonly comboboxes can retain a selection from their busy
        # state; clear it when a tab becomes visible so the value stays legible.
        self.root.after_idle(self._refresh_combobox_display)

    def _refresh_combobox_display(self):
        if self._closed:return
        for widget,state in self._editors:
            if isinstance(widget,ttk.Combobox) and state=="readonly" and widget.winfo_ismapped():
                widget.selection_clear()
                widget.icursor(0)

    def _build_print_tab(self,panel,startup_panel):
        self._label(panel,"打印配置",16,bold=True).pack(anchor="w")
        self._label(panel,"机型与材料决定可用范围和工艺默认值。",9,MUTED,wraplength=310).pack(anchor="w",pady=(5,12))
        self.check_continuous=ttk.Checkbutton(panel,text="连续单线（课程 · 底部开口）",variable=self.var_continuous)
        self.check_continuous.pack(anchor="w",pady=(0,6))
        self._editors.append((self.check_continuous,"normal"))
        self._label(panel,"第一圈贴床，之后持续挤出并缓慢升 Z；\n关闭后，容器恢复实心底填充。",9,MUTED,wraplength=310).pack(anchor="w",pady=(0,14))
        def combo(parent,label,var,values,state="readonly"):
            self._label(parent,label,9,MUTED).pack(anchor="w",pady=(0,6))
            widget=ttk.Combobox(parent,textvariable=var,values=values,state=state,width=10)
            widget.pack(fill="x")
            self._editors.append((widget,state))
            return widget
        self.cb_preset=combo(panel,"组合预设 · 18 组",self.var_preset,list(COMBINATION_PRESETS))
        self.cb_preset.bind("<<ComboboxSelected>>",self._on_preset)
        tk.Frame(panel,bg=PAPER,height=round(12*self.ui_scale)).pack()
        self.cb_printer=combo(panel,"打印机",self.var_printer,list(PRINTER_LABELS.values()))
        row=tk.Frame(panel,bg=PAPER)
        row.pack(fill="x",pady=(10,12))
        row.columnconfigure(0,weight=1,uniform="profile")
        row.columnconfigure(1,weight=1,uniform="profile")
        a=tk.Frame(row,bg=PAPER); a.grid(row=0,column=0,sticky="ew",padx=(0,7))
        b=tk.Frame(row,bg=PAPER); b.grid(row=0,column=1,sticky="ew",padx=(7,0))
        self.cb_nozzle=combo(a,"喷嘴直径 · mm",self.var_nozzle,[f"{n:.1f}" for n in NOZZLES])
        self.cb_material=combo(b,"耗材",self.var_material,list(MATERIAL_LABELS.values()))
        row=tk.Frame(panel,bg=PAPER)
        row.pack(fill="x",pady=(0,12))
        row.columnconfigure(0,weight=1,uniform="geometry")
        row.columnconfigure(1,weight=1,uniform="geometry")
        a=tk.Frame(row,bg=PAPER); a.grid(row=0,column=0,sticky="ew",padx=(0,7))
        b=tk.Frame(row,bg=PAPER); b.grid(row=0,column=1,sticky="ew",padx=(7,0))
        self.cb_layer=combo(a,"层高 · mm",self.var_layer,[f"{x:.2f}" for x in layer_options(.4)])
        self.cb_lw=combo(b,"线宽 · mm",self.var_lw,[],"normal")
        flowrow=tk.Frame(panel,bg=PAPER)
        flowrow.pack(fill="x",pady=(0,12))
        self._label(flowrow,"流量倍率 · %",9,MUTED).pack(side="left")
        self.e_flow=self._numeric_entry(flowrow,self.var_flow,"flow",width=9)
        self.e_flow.pack(side="right")
        self._label(panel,"100% 使用耗材基础流量；倍率只调整挤出量。",9,MUTED,wraplength=310).pack(anchor="w",pady=(0,12))
        self.cb_support=combo(panel,"承托辅助 · 几何估计",self.var_support,list(SUPPORT_MODES))
        self._label(panel,"导出时检查相邻圈的投影距离。轻度减速最多\n降低圈速 15%；大偏移仅提示，仍需实测。",9,MUTED,wraplength=310).pack(anchor="w",pady=(6,12))
        looprow=tk.Frame(panel,bg=PAPER)
        looprow.pack(fill="x",pady=(0,6))
        self._label(looprow,"每圈最短时间 · s",9,MUTED).pack(side="left")
        self.e_min_loop=self._numeric_entry(looprow,self.var_min_loop,"loop_time",width=9)
        self.e_min_loop.pack(side="right")
        self._label(panel,"小截面通过连续降速留出冷却时间；0 为关闭。",9,MUTED,wraplength=310).pack(anchor="w",pady=(0,14))
        ttk.Separator(panel).pack(fill="x",pady=(0,16))
        self._label(panel,"分层工艺",11,bold=True).pack(anchor="w")
        self._label(panel,"首层固定为第 1 层，过渡区由起止层号指定。\n其余层使用「其他层」工艺。",9,MUTED,wraplength=310).pack(anchor="w",pady=(6,10))
        self.spin_ts,self.spin_te=self._entry_pair(panel,"过渡区起始层",self.var_ts,"过渡区结束层",self.var_te,("transition_start","transition_end"))
        table=tk.Frame(panel,bg=PAPER)
        table.pack(fill="x",pady=(0,10))
        table.columnconfigure(0,weight=0)
        for col in range(1,4):table.columnconfigure(col,weight=1,uniform="zones")
        for col,text in enumerate(("参数","首层","过渡区","其他层")):
            self._label(table,text,9,MUTED,bold=True).grid(row=0,column=col,sticky="w",pady=(0,8),padx=(0,5))
        for row,(label,values,kind) in enumerate((("喷嘴 °C",self.var_t_noz,"nozzle_temperature"),("热床 °C",self.var_t_bed,"bed_temperature"),("风扇 %",self.var_fan,"fan"),("速度 mm/s",self.var_spd,"speed")),1):
            self._label(table,label,9).grid(row=row,column=0,sticky="w",padx=(0,5),pady=4)
            for col,z in enumerate(ZONE_CN,1):
                entry=self._numeric_entry(table,values[z],kind,width=5)
                entry.grid(row=row,column=col,sticky="ew",padx=(4,0),pady=4)
        tk.Label(panel,textvariable=self.var_print_hint,font=(FONT,9),fg=ACCENT,bg=SOFT,
                 justify="left",anchor="w",padx=round(10*self.ui_scale),pady=round(10*self.ui_scale),
                 wraplength=round(290*self.ui_scale)).pack(fill="x",pady=(0,16))
        self.btn_reset_print=ttk.Button(panel,text="恢复当前配置的默认工艺",command=self.on_reset_print)
        self.btn_reset_print.pack(fill="x")
        self._editors.append((self.btn_reset_print,"normal"))
        self._label(startup_panel,"打印前准备",16,bold=True).pack(anchor="w")
        self._label(startup_panel,"按机型、喷嘴和耗材渲染完整厂商启动与收尾流程。",9,MUTED,wraplength=310).pack(anchor="w",pady=(6,18))
        self.cb_startup=combo(startup_panel,"启动流程",self.var_startup,["厂商完整流程","简化流程（无自动校准）"])
        self._calibration_checks=[]
        for text,var in (("请求打印前调平",self.var_bed_level),("请求流量动态校准",self.var_flow_cali)):
            check=ttk.Checkbutton(startup_panel,text=text,variable=var)
            check.pack(anchor="w",pady=(8,0))
            self._editors.append((check,"normal"))
            self._calibration_checks.append(check)
        self._label(startup_panel,"厂商流程包含机械检查、擦嘴与清洗。校准是否执行还取决于机型、固件和发送打印时的任务开关。",9,MUTED,wraplength=310).pack(anchor="w",pady=(10,18))
        ttk.Separator(startup_panel).pack(fill="x",pady=(0,16))
        self._label(startup_panel,"当前模板的使用条件",11,bold=True).pack(anchor="w")
        self._label(startup_panel,"A1 mini / A1 / P2S · 0.4 / 0.8 mm\nGeneric PLA / PETG / Bambu PLA Translucent\n纹理 PEI 打印板（Textured PEI Plate）",9,MUTED,wraplength=310).pack(anchor="w",pady=(8,14))
        self._label(startup_panel,"A1 的调平开关需在发送任务时开启。\nP2S 不请求完整流量校准时，仍保留厂商的动态补偿分支。",9,MUTED,wraplength=310).pack(anchor="w",pady=(0,14))
        self._label(startup_panel,"输出为裸 .gcode。Bambu Studio 可传输文件后从机身启动；直接远程打印与 Handy 任务包尚未验证。",9,MUTED,wraplength=310).pack(anchor="w",pady=(0,14))
        for widget,handler in ((self.cb_printer,self._on_printer),(self.cb_nozzle,self._on_nozzle),
                               (self.cb_material,self._on_material),(self.cb_layer,self._on_layer),
                               (self.cb_lw,self._on_linewidth)):
            widget.bind("<<ComboboxSelected>>",handler)
        self.cb_lw.bind("<Return>",self._on_linewidth)
        self.cb_lw.bind("<FocusOut>",self._on_linewidth)

    def _entry_pair(self, parent, left_label, left_var, right_label, right_var, kinds):
        frame = tk.Frame(parent, bg=PAPER)
        frame.pack(fill="x", pady=(0, 14))
        frame.columnconfigure(0, weight=1, uniform="p")
        frame.columnconfigure(1, weight=1, uniform="p")
        result = []
        for col, label, var, kind in [(0,left_label,left_var,kinds[0]), (1,right_label,right_var,kinds[1])]:
            f = tk.Frame(frame, bg=PAPER)
            f.grid(row=0, column=col, sticky="ew", padx=(0, 7) if col==0 else (7, 0))
            self._label(f, label, 9, MUTED).pack(anchor="w", pady=(0, 6))
            e = self._numeric_entry(f, var, kind)
            e.pack(fill="x")
            result.append(e)
        return result

    def _numeric_entry(self, parent, var, kind, width=10):
        specs={"cells":("1",0),"amplitude":("0.01",2),"rows":("1",0),
               "shift":("0.01",2),"flat":("0.10",2),"ramp":("0.10",2),
               "ratio":("0.10",2),"blend":("0.01",2),"top_ramp":("0.10",2),"loop_time":("0.1",1),
               "flow":("1",1),"transition_start":("1",0),"transition_end":("1",0),
               "nozzle_temperature":("1",0),"bed_temperature":("1",0),
               "fan":("1",1),"speed":("0.1",1)}
        step,places=specs[kind]
        entry=PrecisionSpinbox(parent,textvariable=var,step=step,
            minimum="0",maximum="100000",decimal_places=places,
            bounds=lambda:self._numeric_limits(kind,places),
            on_wheel=self._sidebar_wheel,width=width)
        self._numeric_inputs[str(var)]=entry
        self._editors.append((entry,"normal"))
        return entry

    def _numeric_limits(self, kind, places):
        """Read live model/material limits only when the user steps a value."""
        ranges={"cells":(3,200),"amplitude":(.05,10),"rows":(1,40),
                "shift":(0,1),"flat":(0,500),"ramp":(0,500),
                "ratio":(.1,20),"blend":(0,1),"top_ramp":(0,self.model.height if self.model else 500),"loop_time":(0,120),
                "flow":(.1,300),"fan":(0,100)}
        if kind=="nozzle_temperature":
            limits=nozzle_temp_range(self._material_key())
        elif kind=="bed_temperature":
            limits=bed_range(self._printer_key(),self._material_key())
        elif kind=="speed":
            _,high=speed_range(self._printer_key(),self._nozzle(),self._material_key(),
                self._layer_h(),self._line_w(),self._number(self.var_flow,"流量倍率")/100)
            limits=(1,high)
        elif kind in ("transition_start","transition_end"):
            layers=self.model.n_layers if self.model else 100000
            limits=((2,min(layers,self._number(self.var_te,"过渡区结束层",True)))
                if kind=="transition_start" else
                (max(2,self._number(self.var_ts,"过渡区起始层",True)),layers))
        elif self.model is not None and kind=="amplitude":
            p=self._read_params(self.model)
            if p.amp_mode=="relative":p.amp_mode="fixed"
            limits=(.05,amp_limits(self.model,p)[2])
        elif self.model is not None and kind=="ratio":
            p=self._read_params(self.model)
            p.amp_mode="relative"
            limits=(.01,100*amp_limits(self.model,p)[2])
        elif self.model is not None and kind=="flat":
            limits=(self.model.solid_bottom_mm,self.model.height-self.model.layer_height)
        elif self.model is not None and kind=="cells":
            p=self._read_params(self.model)
            length=self.model.min_perimeter(from_layer=max(0,int(p.flat_h/self.model.layer_height))) or self.model.min_perimeter()
            limits=(3,min(200,int(length/2))) if p.amp_mode!="none" else (3,200)
        elif self.model is not None and kind=="ramp":
            limits=(0,self.model.height-self._number(self.var_flat,"平壁高度")-self.model.layer_height)
        else:
            limits=ranges[kind]
        # Do not round a flow/geometry limit up to a value the engine rejects.
        scale=10**places
        low=math.ceil((float(limits[0])-1e-9)*scale)/scale
        high=math.floor((float(limits[1])+1e-9)*scale)/scale
        return low,high

    def _text_tab(self, notebook, name):
        f = ttk.Frame(notebook)
        notebook.add(f, text=name)
        text = tk.Text(f, height=5, wrap="word", relief="flat", bd=0, bg=PAPER, fg=INK,
                       font=(FONT, 9), padx=14, pady=9, state="disabled", selectbackground=SOFT)
        sb = ttk.Scrollbar(f, command=text.yview)
        sb.pack(side="right", fill="y")
        text.pack(fill="both", expand=True)
        text.configure(yscrollcommand=sb.set)
        return text

    @staticmethod
    def _append(text, message, tag=None):
        text.configure(state="normal")
        text.insert("end", message+"\n", tag or ())
        text.configure(state="disabled")

    def log(self, message, tag=None):
        self._append(self.txt_log, message, tag)
        self.txt_log.see("end")

    def info(self, message, tag=None):
        self._append(self.txt_info, message, tag)

    def info_clear(self):
        self.txt_info.configure(state="normal")
        self.txt_info.delete("1.0", "end")
        self.txt_info.configure(state="disabled")

    def _set_actions(self):
        loaded = self.model is not None
        self.btn_open.configure(state="disabled" if self.busy else "normal")
        self.btn_course.configure(state="disabled" if self.busy else "normal")
        self.btn_simulate.configure(state="disabled" if self.busy else "normal")
        repairable=loaded or bool(self._last_model_path and os.path.isfile(self._last_model_path))
        for button in (self.btn_repair,self.btn_repair_header):
            button.configure(state="normal" if repairable and not self.busy else "disabled")
        self.btn_check.configure(state="normal" if loaded and not self.busy else "disabled")
        self.btn_gen.configure(state="normal" if loaded and self.model.printable and not self.busy else "disabled")
        self.btn_3mf.configure(state="normal" if loaded and self.model.printable and not self.busy else "disabled")
        self.btn_gh.configure(state="normal" if loaded and self.model.printable and not self.busy else "disabled")
        self.btn_play.configure(state="normal" if self._can_play() else "disabled")
        for button in (self.btn_previous,self.btn_next):
            button.configure(state="normal" if self._can_play() else "disabled")
        for widget, state in self._editors:
            widget.configure(state="disabled" if self.busy else state)
        editable_base = loaded and self.model.kind=="container" and not self.busy
        self.e_flat.configure(state="normal" if editable_base else "disabled")
        self.e_ramp.configure(state="normal" if editable_base else "disabled")
        self._sync_texture_controls()
        self._sync_startup_controls()

    def _sync_texture_controls(self):
        self._sync_quick_texture()
        if not hasattr(self,"e_ratio"):return
        relative=self.var_amp_mode.get()=="随截面缩放"
        fixed=self.var_amp_mode.get()=="固定毫米幅度"
        enabled = relative or fixed
        active_amp_widget = self.e_ratio if relative else self.e_amp if fixed else self.lbl_basic_amp_off
        for widget in (self.e_amp, self.e_ratio, self.lbl_basic_amp_off):
            if widget is not active_amp_widget and widget.winfo_manager():
                widget.pack_forget()
        if not active_amp_widget.winfo_manager():
            active_amp_widget.pack(fill="x")
        if relative:
            self.lbl_basic_amp.configure(text="起伏 · %")
            self.lbl_basic_amp_help.configure(text="按截面尺寸缩放起伏。")
            mode_help="比例以当地轮廓周长 ÷ 2π 为基准，细处自动收小。基础区调百分比，固定毫米备用值不生效。"
        elif fixed:
            self.lbl_basic_amp.configure(text="起伏 · mm")
            self.lbl_basic_amp_help.configure(text="向内、向外偏移的深浅。")
            mode_help="基础区直接调毫米幅度；相对幅度备用值不生效。渐入和顶部渐出区域仍会减弱。"
        else:
            self.lbl_basic_amp.configure(text="起伏 · 已关闭")
            self.lbl_basic_amp_help.configure(text="保留 STL，不添加纹理。")
            mode_help="保留模型原有轮廓，不额外添加波形、起伏或错位。基础纹理参数已停用，原数值仍保留。"
        self.lbl_amp_mode_help.configure(text=mode_help)
        self.e_amp.configure(state="normal" if not self.busy and fixed else "disabled")
        self.e_ratio.configure(state="normal" if not self.busy and relative else "disabled")
        for widget in (self.e_cells, self.e_rows, self.e_shift, self.e_top_ramp,
                       self.e_blend, self.check_shift_gradient):
            widget.configure(state="normal" if not self.busy and enabled else "disabled")
        for widget in (self.cb_wave, self.cb_texture_frame):
            widget.configure(state="readonly" if not self.busy and enabled else "disabled")
        base_editable = not self.busy and enabled and self.model is not None and self.model.kind=="container"
        for widget in (self.e_flat, self.e_ramp):
            widget.configure(state="normal" if base_editable else "disabled")
        self.e_shift_top.configure(state="normal" if not self.busy and enabled and self.var_shift_gradient.get() else "disabled")
        if self.var_shift_gradient.get():
            self.lbl_shift_help.configure(text="顶部错位渐变已启用；换带过渡可独立控制花纹位置的平滑移动。")
        else:
            self.lbl_shift_help.configure(text="顶部错位已停用，因为未开启渐变。换带过渡仍可独立使用，0 为不作平滑过渡。")
        if not enabled:
            self.var_advanced_summary.set("当前：保留原始轮廓 · 新增纹理参数已停用")
            self.var_fine_summary.set("当前：保留原始轮廓 · 精细纹理参数已停用")
            return
        summary=[self.var_amp_mode.get(), self.var_texture_frame.get()]
        def nonzero(var):
            try:return abs(float(var.get()))>1e-9
            except (ValueError, OverflowError):return bool(var.get())
        if nonzero(self.var_top_ramp):summary.append("顶部渐出 "+self.var_top_ramp.get()+" mm")
        if self.model is not None and self.model.kind=="container":
            if nonzero(self.var_flat):summary.append("平壁 "+self.var_flat.get()+" mm")
            if nonzero(self.var_ramp):summary.append("渐入 "+self.var_ramp.get()+" mm")
        self.var_advanced_summary.set("进阶生效："+" · ".join(summary))
        fine_summary=[]
        if self.var_shift_gradient.get():fine_summary.append("顶部错位 "+self.var_shift_top.get()+" cell")
        if nonzero(self.var_blend):fine_summary.append("换带过渡 "+self.var_blend.get()+" 圈")
        self.var_fine_summary.set("精细生效："+" · ".join(fine_summary) if fine_summary else "精细：恒定错位 · 换带过渡关闭")

    def _render_mode_changed(self,*_):
        self.preview.set_render_mode("material" if self.var_render_mode.get()=="线材体积" else "lines")

    def _sync_startup_controls(self):
        for widget in self._calibration_checks:
            widget.configure(state="normal" if self.var_startup.get()=="厂商完整流程" and not self.busy else "disabled")

    def _printer_key(self):
        return PRINTER_KEYS[self.var_printer.get()]

    def _material_key(self):
        return MATERIAL_KEYS[self.var_material.get()]

    def _nozzle(self):
        return self._number(self.var_nozzle,"喷嘴直径")

    def _layer_h(self):
        return self._number(self.var_layer,"层高")

    def _line_w(self):
        return self._number(self.var_lw,"线宽")

    def _write_settings(self,s):
        self.var_flow.set(f"{s.flow_multiplier*100:g}")
        self.var_support.set(next((label for label,mode in SUPPORT_MODES.items() if mode==getattr(s,'support_mode','check')),"仅检查（默认）"))
        self.var_startup.set("厂商完整流程" if s.startup_mode=="vendor" else "简化流程（无自动校准）")
        self.var_bed_level.set(s.bed_level)
        self.var_flow_cali.set(s.flow_cali)
        for target,source in ((self.var_t_noz,s.t_noz),(self.var_t_bed,s.t_bed),
                              (self.var_fan,s.fan),(self.var_spd,s.speed)):
            for z in ZONE_CN:target[z].set(f"{source[z]:g}")
        self.var_ts.set(str(s.trans_start))
        self.var_te.set(str(s.trans_end))
        self.var_min_loop.set(f"{getattr(s,'min_loop_s',4.0):g}")

    def _read_settings(self):
        fan={z:self._number(self.var_fan[z],ZONE_CN[z]+"风扇") for z in ZONE_CN}
        speed={z:self._number(self.var_spd[z],ZONE_CN[z]+"速度") for z in ZONE_CN}
        for z in ZONE_CN:
            if not 0<=fan[z]<=100:raise ValueError(ZONE_CN[z]+"风扇必须在 0～100% 之间")
            if speed[z]<1:raise ValueError(ZONE_CN[z]+"打印速度必须 ≥ 1 mm/s")
        return PrintSettings(
            printer=self._printer_key(),nozzle=self._nozzle(),material=self._material_key(),
            layer_h=self._layer_h(),line_w=self._line_w(),
            trans_start=self._number(self.var_ts,"过渡区起始层",True),
            trans_end=self._number(self.var_te,"过渡区结束层",True),
            flow_multiplier=self._number(self.var_flow,"流量倍率")/100,
            support_mode=SUPPORT_MODES[self.var_support.get()],
            startup_mode="vendor" if self.var_startup.get()=="厂商完整流程" else "basic",
            bed_level=self.var_bed_level.get(),flow_cali=self.var_flow_cali.get(),
            continuous_wall=self.var_continuous.get(),
            min_loop_s=self._number(self.var_min_loop,"每圈最短时间",nonnegative=True),
            t_noz={z:self._number(self.var_t_noz[z],ZONE_CN[z]+"喷嘴温度",True) for z in ZONE_CN},
            t_bed={z:self._number(self.var_t_bed[z],ZONE_CN[z]+"热床温度",True) for z in ZONE_CN},
            fan=fan,speed=speed)

    def _continuous_changed(self,*_):
        if self._closed:return
        self._stop_play()
        self.preview.set_continuous_wall(self.var_continuous.get())
        self._print_changed()
        self._update_replay_hint()
        if self.model:self._show_model_info(self.model)

    def _print_changed(self,*_):
        if self._closed or self._setting_defaults:return
        self._sync_quick_texture()
        self._sync_startup_controls()
        self.issues=[]
        if self.model:self.lbl_validation.configure(text="打印参数已修改 · 导出时会重新校验",fg=MUTED)
        if self._settings_job:self.root.after_cancel(self._settings_job)
        self._settings_job=self.root.after(180,self._refresh_print_hints)

    def _refresh_print_hints(self):
        if self._settings_job:self.root.after_cancel(self._settings_job)
        self._settings_job=None
        try:
            pr,nz,mt=self._printer_key(),self._nozzle(),self._material_key()
            lh,lw=self._layer_h(),self._line_w()
            if lw<=0:raise ValueError("线宽必须大于 0")
            tl,th=nozzle_temp_range(mt)
            bl,bh=bed_range(pr,mt)
            multiplier=self._number(self.var_flow,"流量倍率")/100
            sl,sh=speed_range(pr,nz,mt,lh,lw,multiplier)
            lo,hi=line_width_range(nz)
            self.var_print_hint.set(f"喷嘴 {tl}～{th}°C · 热床 {bl}～{bh}°C\n"
                                    f"风扇 0～100% · 速度 {sl:.0f}～{sh:.1f} mm/s\n"
                                    f"线宽 {lo:.2f}～{hi:.2f} mm · 有效流量系数 {PrintSettings(material=mt,flow_multiplier=multiplier).effective_flow_ratio:.3f}")
            self.lbl_profile.configure(text=f"{pr}  /  {mt}  /  {nz:.1f} mm")
            label=_combination_label(pr,nz,mt)
            self.var_preset.set(label if label in COMBINATION_PRESETS else "自定义组合")
            widths={round(lo+i*.05,2) for i in range(int((hi-lo)/.05)+1)}
            widths.update((lo,hi,line_width_default(nz)))
            self.cb_lw.configure(values=[f"{v:.2f}" for v in sorted(widths)])
        except (ValueError,KeyError,OverflowError) as e:
            self.var_print_hint.set("请完成有效的机型、喷嘴、层高和线宽设置。"+str(e))
        if hasattr(self,"_feedback_registry"):
            if self.model and not self.busy:self._update_preview()
            else:self._parameter_live_feedback()

    def _clamp_speeds(self):
        _,hi=speed_range(self._printer_key(),self._nozzle(),self._material_key(),self._layer_h(),self._line_w(),self._number(self.var_flow,"流量倍率")/100)
        # Round down so displaying a single decimal cannot exceed the cap.
        hi=math.floor((hi+1e-9)*10)/10
        for z in ZONE_CN:
            try:v=self._number(self.var_spd[z],"速度")
            except ValueError:continue
            if v>hi:self.var_spd[z].set(f"{hi:.1f}")

    def _settings_error(self,e):
        self.lbl_validation.configure(text=str(e),fg=ERROR)
        self.log("打印设置："+str(e),"err")
        self._show_parameter_exception(e)

    def _apply_geometry(self):
        if not self.model:return
        if self.model.printer!=self._printer_key() or abs(self.model.layer_height-self._layer_h())>1e-6:
            self._reanalyze()
        else:
            self.model.set_line_width(self._line_w())
            self.preview.set_material_dimensions(self._line_w(),self._layer_h())
            self._update_preview()
            self._show_model_info(self.model)
            self._set_actions()

    def _on_printer(self,event=None):
        if self.busy:return
        try:
            self._apply_print_defaults()
            self._apply_geometry()
            self.log("打印机切换为 "+self.var_printer.get())
        except (ValueError,KeyError) as e:self._settings_error(e)

    def _on_preset(self,event=None):
        if self.busy:return
        printer,nozzle,material=COMBINATION_PRESETS[self.var_preset.get()]
        self._setting_defaults=True
        try:
            self.var_printer.set(PRINTER_LABELS[printer])
            self.var_nozzle.set(f"{nozzle:.1f}")
            self.var_material.set(MATERIAL_LABELS[material])
            defaults=default_settings(printer,nozzle,material,n_layers=self.model.n_layers if self.model else 200)
            self.var_layer.set(f"{defaults.layer_h:.2f}")
            self.var_lw.set(f"{defaults.line_w:.2f}")
            self.cb_layer.configure(values=[f"{v:.2f}" for v in layer_options(nozzle)])
            self._last_nozzle=nozzle
            self._write_settings(defaults)
        finally:self._setting_defaults=False
        self._refresh_print_hints()
        self._sync_startup_controls()
        self.lbl_validation.configure(text="已应用组合默认工艺 · 请重新校验",fg=MUTED)
        self._apply_geometry()
        self.log("已应用预设："+self.var_preset.get())

    def _on_nozzle(self,event=None):
        if self.busy:return
        try:
            nz,old=self._nozzle(),self._last_nozzle
            opts=layer_options(nz)
            self.cb_layer.configure(values=[f"{x:.2f}" for x in opts])
            try:lh=self._layer_h()
            except ValueError:
                lh=default_layer(nz)
                self.log("原层高无效，使用新喷嘴的默认层高","warn")
            try:lw=self._line_w()
            except ValueError:
                lw=line_width_default(nz)
                self.log("原线宽无效，使用新喷嘴的默认线宽","warn")
            lh=default_layer(nz) if abs(lh-default_layer(old))<1e-6 else nearest_layer(nz,lh)
            self.var_layer.set(f"{lh:.2f}")
            lo,hi=line_width_range(nz)
            lw=line_width_default(nz) if abs(lw-line_width_default(old))<.02 else min(max(lw,lo),hi)
            self.var_lw.set(f"{lw:.2f}")
            self._last_nozzle=nz
            defaults=default_settings(self._printer_key(),nz,self._material_key(),lh,lw,flow_multiplier=self._number(self.var_flow,"流量倍率")/100)
            self.var_startup.set("厂商完整流程" if defaults.startup_mode=="vendor" else "简化流程（无自动校准）")
            for z in ZONE_CN:self.var_spd[z].set(f"{defaults.speed[z]:.1f}")
            self._clamp_speeds()
            self._refresh_print_hints()
            self._sync_startup_controls()
            self._apply_geometry()
            self.log(f"喷嘴切换为 {nz:.1f} mm，层高 {lh:.2f} mm，线宽 {lw:.2f} mm")
        except (ValueError,KeyError) as e:self._settings_error(e)

    def _on_material(self,event=None):
        if self.busy:return
        try:
            self._apply_print_defaults()
            self._apply_geometry()
            self.log("耗材切换为 "+self.var_material.get()+"，已更新温度、风扇与速度默认值")
        except (ValueError,KeyError) as e:self._settings_error(e)

    def _on_layer(self,event=None):
        if self.busy:return
        try:
            self._clamp_speeds()
            self._refresh_print_hints()
            self._apply_geometry()
        except (ValueError,KeyError) as e:self._settings_error(e)

    def _on_linewidth(self,event=None):
        if self.busy:return
        try:
            lw=self._line_w()
            lo,hi=line_width_range(self._nozzle())
            if not lo<=lw<=hi:raise ValueError(f"线宽应在 {lo:.2f}～{hi:.2f} mm 之间")
            self._clamp_speeds()
            self._refresh_print_hints()
            self._apply_geometry()
        except (ValueError,KeyError) as e:self._settings_error(e)

    def _apply_print_defaults(self,reset_trans=False):
        nozzle=self._nozzle()
        if reset_trans:
            self.var_layer.set(f"{default_layer(nozzle):.2f}")
            self.var_lw.set(f"{line_width_default(nozzle):.2f}")
        else:
            # A model imported with an old or invalid value must not restore
            # that value when switching printer/material or resetting a preset.
            try:lh=self._layer_h()
            except ValueError:lh=None
            if lh not in layer_options(nozzle):
                self.var_layer.set(f"{default_layer(nozzle):.2f}")
            try:lw=self._line_w()
            except ValueError:lw=0.
            lo,hi=line_width_range(nozzle)
            if not lo<=lw<=hi or lw<=self._layer_h():
                self.var_lw.set(f"{line_width_default(nozzle):.2f}")
        d=default_settings(self._printer_key(),self._nozzle(),self._material_key(),self._layer_h(),self._line_w(),
                           n_layers=self.model.n_layers if self.model else 200)
        if not reset_trans:
            # Keep raw transition text so unrelated changes do not hide bad input.
            start,end=self.var_ts.get(),self.var_te.get()
        self._write_settings(d)
        if not reset_trans:self.var_ts.set(start);self.var_te.set(end)
        self._clamp_speeds()
        self._refresh_print_hints()
        self._sync_startup_controls()

    def on_reset_print(self):
        if self.busy:return
        try:
            self._apply_print_defaults(reset_trans=True)
            self._apply_geometry()
            self.log("已恢复当前机型、耗材与喷嘴的默认工艺")
        except (ValueError,KeyError) as e:self._settings_error(e)

    def set_busy(self, value, text="处理中…"):
        self.busy = value
        self.lbl_state.configure(text=text, fg=MUTED)
        self._set_actions()
        if value:
            self._stop_play()
            self.pbar.configure(value=0)

    def on_open(self):
        if self.busy:return
        path = filedialog.askopenfilename(parent=self.root, title="选择 STL 模型", filetypes=[("STL 模型", "*.stl")])
        if path:self.load_model(path)

    def on_drop_files(self, paths):
        """Use the ordinary import checks for a single local STL drop."""
        if self._closed:return
        if self.busy:
            self.log("当前任务仍在处理，请完成后再拖入 STL。","warn")
            return
        if len(paths)!=1:
            message="请每次拖入一个 STL 模型。"
        elif not os.path.isfile(paths[0]):
            message="拖入的文件不可读取，请确认文件仍在原位置。"
        elif os.path.splitext(paths[0])[1].lower()!=".stl":
            message="模型导入支持 STL，请拖入 .stl 文件。"
        else:
            self.load_model(os.path.abspath(paths[0]))
            return
        self.lbl_state.configure(text=message,fg=WARN)
        self.log(message,"warn")

    def on_simulate(self):
        """Inspect a saved output; geometry edits never masquerade as a file."""
        from .simulator_ui import open_simulator
        path=self.last_output if self.last_output and os.path.isfile(self.last_output) else None
        if path:
            stat=os.stat(path)
            signature=(os.path.abspath(path),stat.st_mtime_ns,stat.st_size)
        else:signature=None
        window=self._simulator_window
        if window is not None and window.winfo_exists():
            displayed=getattr(window.data,"path",None)
            if path and (signature!=self._simulator_signature or
                         displayed and os.path.abspath(displayed)!=os.path.abspath(path)):
                window.load_file(path)
            self._simulator_signature=signature
            window.deiconify()
            window.lift()
            return window
        self._simulator_window=open_simulator(self.root,path=path)
        self._simulator_signature=signature
        return self._simulator_window

    def on_course_sample(self):
        if self.busy:return
        self._stop_play()
        self._setting_defaults=True
        try:
            # This known model needs its separately validated preset. The
            # Opening defaults remain the initial texture profile.
            initial=course_parameters()
            self.var_printer.set(PRINTER_LABELS['P2S'])
            self.var_nozzle.set('0.4')
            self.var_material.set(MATERIAL_LABELS['PETG'])
            process=default_settings('P2S',.4,'PETG',continuous_wall=True)
            self.var_layer.set(f'{process.layer_h:.2f}')
            self.var_lw.set(f'{process.line_w:.2f}')
            self.cb_layer.configure(values=[f'{v:.2f}' for v in layer_options(.4)])
            self._last_nozzle=.4
            self._write_settings(process)
            self.var_unit.set("cm")
            self.var_continuous.set(True)
            self.var_n.set(str(initial.n))
            self.var_amp.set(f"{initial.amp:.2f}")
            self.var_amp_mode.set({"fixed":"固定毫米幅度","relative":"随截面缩放","none":"保留原始轮廓"}[initial.amp_mode])
            self.var_amp_ratio.set(f"{initial.amp_ratio*100:.2f}")
            self.var_rows.set(str(initial.band_rows))
            self.var_shift.set(f"{initial.band_shift:.2f}")
            self.var_shift_gradient.set(initial.band_shift_top is not None)
            self.var_shift_top.set(f"{initial.band_shift if initial.band_shift_top is None else initial.band_shift_top:.2f}")
            self.var_texture_frame.set("跟随截面" if initial.texture_frame=='follow' else "固定于打印床")
            self.var_top_ramp.set(f"{initial.top_ramp_h:.2f}")
            self.var_blend.set(f"{initial.blend_turns:.2f}")
            self.var_wave.set(WAVE_NAMES[initial.wave])
        finally:self._setting_defaults=False
        self._refresh_print_hints()
        self._sync_startup_controls()
        path=os.path.join(os.path.dirname(os.path.dirname(__file__)),"示例模型","敞口容器3.stl")
        self.load_model(path)
        self.log("课程示例：P2S / 0.4 mm / PETG，层高 0.20 mm、线宽 0.42 mm；底部开口、连续走线。相对起伏 3.5%、错位 0.50 cell、跟随截面、顶部渐出 2 mm。实际打印前请选择自己的设备组合并重新校验。")

    def load_model(self, path):
        """Capture UI inputs on the main thread, then analyze without blocking it."""
        self._start_analysis(path,keep_tex=False)

    def _reanalyze(self):
        if self.model and not self.busy:
            self.log("按当前机型与层高重新分析，保留纹理设置")
            self._start_analysis(self.model.path,keep_tex=True)

    def on_repair(self):
        if self.busy:return
        path=self.model.path if self.model else self._last_model_path
        if not path:return
        self.log("开始内存修复：清理网格并重新核对闭合截面。")
        self._start_analysis(path,keep_tex=self.model is not None,repair=True)

    def _start_analysis(self,path,keep_tex,repair=None):
        if self.busy:return
        try:
            unit=self._model_unit if keep_tex else self.var_unit.get()
            printer,layer,lw=self._printer_key(),self._layer_h(),self._line_w()
            if layer not in layer_options(self._nozzle()):raise ValueError("请选择当前喷嘴支持的层高")
            lo,hi=line_width_range(self._nozzle())
            if not lo<=lw<=hi:raise ValueError(f"线宽应在 {lo:.2f}～{hi:.2f} mm 之间")
        except (ValueError,KeyError) as e:
            self._settings_error(e)
            return
        kept=(self.var_flat.get(),self.var_ramp.get()) if keep_tex else None
        repair=bool(getattr(self.model,"repair_requested",False)) if repair is None and keep_tex else bool(repair)
        self._last_model_path=path
        self.model = None
        self.issues = []
        self.last_output = None
        self.preview.set_model(None)
        self.lbl_file.configure(text=os.path.basename(path))
        self.lbl_meta.configure(text="正在读取截面并分析模型…")
        self.lbl_validation.configure(text="模型分析中", fg=MUTED)
        self.lbl_output.configure(text="本地处理 · G-code / 3MF / .gh")
        self.info_clear()
        self.set_busy(True, "正在分析模型…")
        self.log("导入："+path)
        threading.Thread(target=self._load_worker, args=(path,unit,printer,layer,lw,kept,repair), daemon=True).start()

    def _load_worker(self,path,unit,printer,layer,lw,kept,repair=False):
        try:
            m = VaseModel(path,unit=unit,printer=printer,layer_height=layer,line_width=lw,repair=repair)
            m.analyze(progress=lambda p:self.q.put(("prog", p)))
            # Resolve auto once, so later analysis uses the same physical size.
            actual_unit="cm" if abs(m.scale-10)<1e-9 else "mm"
            self.q.put(("model", (m,kept,actual_unit)))
        except Exception as e:
            self.q.put(("load_error", "模型分析失败："+str(e)))

    @staticmethod
    def _number(var, name, integer=False, nonnegative=False):
        try:value=float(var.get())
        except (ValueError, OverflowError):raise ValueError(name+"请输入数字")
        if not math.isfinite(value):raise ValueError(name+"必须是有限数值")
        if integer and value!=int(value):raise ValueError(name+"必须是整数")
        if nonnegative and value<0:raise ValueError(name+"不能小于 0")
        return int(value) if integer else value

    def _read_params(self, model):
        n=self._number(self.var_n,"单元数量",True)
        amp=self._number(self.var_amp,"起伏幅度")
        rows=self._number(self.var_rows,"每带圈数",True)
        shift=self._number(self.var_shift,"带间错位")
        wave=WAVE_LABELS.get(self.var_wave.get(),"triangle")
        flat=self._number(self.var_flat,"平壁高度",nonnegative=True) if model.kind=="container" else 0.0
        ramp=self._number(self.var_ramp,"渐入高度",nonnegative=True) if model.kind=="container" else 0.0
        return WeaveParams(n=n,amp=amp,band_rows=rows,band_shift=shift,wave=wave,flat_h=flat,ramp_h=ramp,
            amp_mode={"随截面缩放":"relative","固定毫米幅度":"fixed","保留原始轮廓":"none"}[self.var_amp_mode.get()],
            amp_ratio=self._number(self.var_amp_ratio,"相对幅度")/100,
            band_shift_top=self._number(self.var_shift_top,"顶部错位") if self.var_shift_gradient.get() else None,
            top_ramp_h=self._number(self.var_top_ramp,"顶部渐出",nonnegative=True),
            blend_turns=self._number(self.var_blend,"换带过渡",nonnegative=True),
            texture_frame="follow" if self.var_texture_frame.get()=="跟随截面" else "bed")

    def _params_changed(self, *_):
        if self._setting_defaults or self._closed:return
        if getattr(self,"_quick_job",None):
            self.root.after_cancel(self._quick_job)
            self._quick_job=None
        self._sync_texture_controls()
        self.issues=[]
        self._draw_wave()
        if self.model:self.lbl_validation.configure(text="参数已修改 · 导出时会重新校验",fg=MUTED)
        if self._trace_job:self.root.after_cancel(self._trace_job)
        self._trace_job=self.root.after(350,self._update_preview)

    def _update_preview(self):
        self._trace_job=None
        if not self.model or self.busy:return
        try:
            p=self._read_params(self.model)
            issues,notes,_=validate(self.model,p,check_geometry=False)
            all_issues=self._parameter_live_feedback(issues,notes)
            errors=[issue for issue in (all_issues or issues) if issue.level=="error"]
            if errors:
                self.lbl_validation.configure(text=errors[0].msg+" · 预览保留上次有效参数；详见参数诊断",fg=ERROR)
                return
            self.preview.set_params(p)
            self.preview.set_material_dimensions(self._line_w(),self._layer_h())
            self._update_hint(p)
            self.lbl_validation.configure(text="预览已更新 · 导出前仍会完整校验，提示见参数诊断",fg=ACCENT)
        except (ValueError, OverflowError) as e:
            self.lbl_validation.configure(text=str(e)+" · 预览保留上次有效参数",fg=ERROR)
            self._show_parameter_exception(e,select=False)

    def _update_hint(self,p):
        amax,why,_,_=amp_limits(self.model,p)
        unit="%.2f%%" % (amax*100) if p.amp_mode=="relative" else "%.2f mm" % amax
        low,high=p.amplitude_range(self.model)
        self.var_hint.set("幅度尺度粗估 ≤ %s（%s）\n本模型有效起伏 %.2f～%.2f mm\n导出时逐圈检查局部回折与自交" %
                          (unit,why,low,high))

    def _draw_wave(self):
        if not hasattr(self,"wave_canvas"):return
        c=self.wave_canvas
        c.delete("all")
        w=max(c.winfo_width(),250)
        h=max(c.winfo_height(),round(45*self.ui_scale))
        c.create_line(0,h/2,w,h/2,fill=LINE)
        values=wave_value(WAVE_LABELS.get(self.var_wave.get(),"triangle"),np.linspace(0,3,180))
        xy=[]
        for i,v in enumerate(values):xy.extend((i*(w-4)/179+2,h/2-float(v)*13*self.ui_scale))
        c.create_line(*xy,fill=ACCENT,width=1.6)

    def _validate_all(self):
        p=self._read_params(self.model)
        s=self._read_settings()
        if s.printer!=self.model.printer or abs(s.layer_h-self.model.layer_height)>1e-6:
            raise ValueError("当前机型或层高尚未完成模型分析，请重新选择后等待分析完成")
        settings_issues=validate_settings(s,self.model)
        if not any(i.level=="error" for i in settings_issues):
            self.model.set_line_width(s.line_w)
            self._show_model_info(self.model)
            self._set_actions()
        weave_issues,notes,_=validate(self.model,p)
        if not any(i.level=="error" for i in settings_issues+weave_issues):
            try:
                program=machine_program_for_model(self.model,p,s)
                if program and not program["metadata"]["bed_level_request_applied"]:
                    notes.append("A1 的调平执行需在发送打印任务时开启对应开关。")
            except ValueError as e:settings_issues.append(SettingIssue("error",str(e)))
        return p,s,list(settings_issues)+list(weave_issues),notes

    def on_check(self):
        if self.busy or not self.model:return
        try:
            p,s,issues,notes=self._validate_all()
        except Exception as e:
            self.lbl_validation.configure(text=str(e),fg=ERROR)
            self.log("参数校验失败："+str(e),"err")
            self._show_parameter_exception(e)
            return
        self.issues=issues
        self._write_parameter_report(issues,notes,select=bool(issues))
        self.log("纹理与打印参数校验")
        for i in issues:self.log(("错误：" if i.level=="error" else "提示：")+i.msg,"err" if i.level=="error" else "warn")
        for note in notes:self.log(note,"ok")
        errors=sum(i.level=="error" for i in issues)
        warnings=sum(i.level=="warn" for i in issues)
        first_error=next((i.msg for i in issues if i.level=="error"),"")
        text=(f"{errors} 项错误：{first_error} · 点击参数诊断定位" if errors else f"参数可导出 · {warnings} 项提示" if warnings else "参数校验通过，可导出")
        if not errors and not self.model.printable:text="参数校验通过；模型检查仍未通过"
        self.lbl_validation.configure(text=text,fg=ERROR if errors else WARN if warnings else ACCENT)
        self.lbl_state.configure(text=text)
        if not errors:
            self.preview.set_params(p)
            self._update_hint(p)

    def on_generate(self):
        self._export_task("gcode")

    def on_export_gh(self):
        self._export_task("gh")

    def on_export_3mf(self):
        if self.busy or self.model is None:return
        self._export_task("sliced3mf")

    def _export_task(self,format_name):
        if format_name not in ('gcode','gh','sliced3mf'):
            self.lbl_validation.configure(text="不支持的导出格式",fg=ERROR)
            return
        if self.busy or not self.model:return
        try:
            p,s,issues,notes=self._validate_all()
        except Exception as e:
            self.lbl_validation.configure(text=str(e),fg=ERROR)
            self.log("参数校验失败："+str(e),"err")
            self._show_parameter_exception(e)
            return
        self._write_parameter_report(issues,notes,select=any(i.level=="error" for i in issues))
        if not self.model.printable:
            self.lbl_validation.configure(text="模型有未通过的检查，请查看左侧明细",fg=ERROR)
            return
        errors=[i for i in issues if i.level=="error"]
        if errors:
            self.lbl_validation.configure(text=errors[0].msg,fg=ERROR)
            for i in errors:self.log(i.msg,"err")
            return
        is_gh=format_name=="gh"
        is_sliced=format_name=="sliced3mf"
        if is_sliced:
            from .three_mf import _validate_sliced_settings
            try:_validate_sliced_settings(s)
            except ValueError as error:
                self.lbl_validation.configure(text=str(error),fg=ERROR)
                self.log(str(error),'err')
                return
        extension=".gh" if is_gh else ".gcode.3mf" if is_sliced else ".gcode"
        title="导出 .gh" if is_gh else "导出切片任务包（保留原始路径）" if is_sliced else "导出 G-code"
        filetypes=[("Grasshopper 文件","*.gh")] if is_gh else [("切片任务包","*.gcode.3mf")] if is_sliced else [("G-code 文件","*.gcode")]
        name=os.path.splitext(os.path.basename(self.model.path))[0]+("_continuous" if s.continuous_wall else "_weave")+extension
        out=filedialog.asksaveasfilename(parent=self.root,title=title,defaultextension=extension,
                                         initialdir=export_directory(self.model.path),initialfile=name,
                                         filetypes=filetypes)
        if not out:return
        if self._trace_job:
            self.root.after_cancel(self._trace_job)
            self._trace_job=None
        self.preview.set_params(p)
        self._update_hint(p)
        for i in issues:
            if i.level=="warn":self.log(i.msg,"warn")
        model=self.model
        self.set_busy(True,"正在导出 .gh…" if is_gh else "正在生成切片任务包…" if is_sliced else "正在生成 G-code…")
        self.log("开始导出："+out)
        worker=self._gh_worker if is_gh else self._sliced_3mf_worker if is_sliced else self._gen_worker
        args=(model,p,s,out)
        threading.Thread(target=worker,args=args,daemon=True).start()

    def _gh_worker(self,model,params,settings,out):
        try:
            from .gh_export import export_grasshopper
            result=export_grasshopper(model,params,settings,out,
                progress=lambda p:self.q.put(("prog",p)),log=lambda msg:self.q.put(("log",msg)))
            self.q.put(("gh_done",result))
        except Exception:
            self.q.put(("error","GH 导出失败：\n"+traceback.format_exc()))

    def _gen_worker(self,model,params,settings,out):
        try:
            stats=generate(model,params,out,progress=lambda p:self.q.put(("prog",p)),log=lambda msg:self.q.put(("log",msg)),settings=settings)
            self.q.put(("done",stats))
        except Exception:
            self.q.put(("error","生成失败：\n"+traceback.format_exc()))

    def _sliced_3mf_worker(self,model,params,settings,out):
        try:
            from .three_mf import export_sliced_3mf
            stats=export_sliced_3mf(model,params,settings,out,
                progress=lambda p:self.q.put(("prog",p)),log=lambda msg:self.q.put(("log",msg)))
            self.q.put(("sliced3mf_done",stats))
        except Exception:
            self.q.put(("error","切片任务包导出失败：\n"+traceback.format_exc()))

    def _on_model(self,m,kept=None,unit="auto"):
        self.model=m
        self._model_unit=unit
        self._setting_defaults=True
        try:
            initial=initial_parameters(m)
            flat,ramp=initial.flat_h,initial.ramp_h
            if kept and m.kind=="container":
                try:
                    old_flat,old_ramp=map(float,kept)
                    if math.isfinite(old_flat) and old_flat>=m.solid_bottom_mm:flat=old_flat
                    if math.isfinite(old_ramp):ramp=max(0,min(old_ramp,m.height-flat-2*m.layer_height))
                except (ValueError,TypeError):pass
            self.var_flat.set(f"{flat:.2f}")
            self.var_ramp.set(f"{ramp:.2f}")
            if kept:
                # Valid ranges follow the new number of layers; malformed text remains visible for correction.
                try:
                    ts=self._number(self.var_ts,"过渡区起始层",True)
                    te=self._number(self.var_te,"过渡区结束层",True)
                    ts=max(2,min(ts,max(2,m.n_layers)))
                    te=max(ts,min(te,max(2,m.n_layers)))
                    self.var_ts.set(str(ts));self.var_te.set(str(te))
                except ValueError:pass
            else:
                try:
                    ts=self._number(self.var_ts,"过渡区起始层",True)
                    te=self._number(self.var_te,"过渡区结束层",True)
                    self.var_ts.set(str(max(2,min(ts,max(2,m.n_layers)))))
                    self.var_te.set(str(max(2,min(te,max(2,m.n_layers)))))
                except ValueError:pass
        finally:self._setting_defaults=False
        self.set_busy(False,"模型已就绪" if m.printable else "模型检查未通过")
        self.pbar.configure(value=100)
        self.lbl_file.configure(text=m.name)
        sx,sy,sz=m.mesh.size
        kind={"container":"敞口容器","tube":"通筒","surface":"单壁曲面","unsupported":"暂不支持的多轮廓模型"}.get(m.kind,"未知类型")
        self.lbl_meta.configure(text=f"{kind}   ·   {sx:.1f} × {sy:.1f} × {sz:.1f} mm   ·   {m.n_layers} 层")
        first_issue = m.errors[0].split("：", 1)[0] if m.errors else "模型检查未通过"
        self.lbl_validation.configure(text="模型检查通过，调整纹理后校验参数" if m.printable else
                                      f"未通过：{first_issue}；共 {len(m.errors)} 项，详见模型检查。",
                                      fg=ACCENT if m.printable else ERROR)
        self._show_model_info(m)
        self._refresh_print_hints()
        try:
            p=self._read_params(m)
            self.preview.set_material_dimensions(m.line_width,m.layer_height)
            self.preview.set_model(m,p)
            self._update_hint(p)
        except Exception as e:
            self.preview.set_model(m)
            self.log("预览参数："+str(e),"warn")
        self.var_progress.set(100)
        self._progress_changed(100)
        self.log(f"模型分析完成：{kind}，{m.n_layers} 层，层高 {m.layer_height:.2f} mm。", "ok" if m.printable else "warn")
        report=getattr(m,"repair_report",None)
        if getattr(m,"repair_requested",False) and report:
            if report.get("rolled_back"):
                self.log("网格清理未改善，已回退到原始网格："+str(report.get("rollback_reason", "候选网格质量未通过")), "warn")
            elif m.printable:
                self.log("网格清理后模型检查通过，处理明细见模型检查。", "ok")
            else:
                self.log(f"网格清理已执行，仍有 {len(m.errors)} 项未通过；结构限制需调整模型，详见模型检查。", "warn")
        if m.kind=="surface":
            self.log("单壁曲面：若 STL 已包含编织，请将起伏方式设为「保留原始轮廓」，避免重复添加。","dim")

    def _show_model_info(self,m):
        self.info_clear()
        self.info("模型信息", "title")
        for line in m.summary_lines():self.info(line)
        self.info("当前走线策略", "title")
        if self.var_continuous.get():
            self.info(f"连续单线：底部开口，无实心底填充；每圈升高 {m.layer_height:.2f} mm。", "ok")
            self.info("首圈定位与预出料后，模型走线将检查回抽、空走和暂停。")
        else:
            self.info("常规容器：底填充包含空走与回抽，预览仅显示外壁。", "warn")
        self.info("模型检查", "title")
        for check in m.checks:
            state="通过" if check.ok else "提示" if check.level=="warn" else "未通过"
            self.info(f"{state}  {check.name} — {check.detail}","ok" if check.ok else "warn" if check.level=="warn" else "err")
        self.txt_info.see("1.0")

    def _poll(self):
        if self._closed:return
        try:
            while True:
                kind,data=self.q.get_nowait()
                if kind.startswith("openness_"):self._openness_event(kind,data)
                elif kind=="prog":self.pbar.configure(value=max(0,min(100,data*100)))
                elif kind=="log":self.log(data)
                elif kind in ("load_error","error"):
                    self.set_busy(False,"处理失败，请查看日志")
                    if kind=="load_error":
                        self.lbl_meta.configure(text="读取失败，请重新导入 STL")
                        self.lbl_validation.configure(text="当前没有可导出的模型",fg=ERROR)
                    self.log(str(data),"err")
                    if kind=="error":
                        # Workers retain tracebacks in the log; show the actual
                        # actionable exception rather than a traceback to users.
                        message=next((line.strip() for line in reversed(str(data).splitlines()) if line.strip()),str(data))
                        if message.startswith("ValueError: "):message=message[len("ValueError: "):]
                        self._show_parameter_exception(message)
                        self.lbl_validation.configure(text=message,fg=ERROR)
                    self.lbl_state.configure(text=str(data).splitlines()[0][:90],fg=ERROR)
                elif kind=="model":self._on_model(*data)
                elif kind=="gh_done":
                    self.last_output=data["gcode_path"]
                    self.set_busy(False,".gh 已导出")
                    self.pbar.configure(value=100)
                    self.lbl_validation.configure(text=".gh 已导出 · 完整源文件包已保存",fg=ACCENT)
                    self.lbl_output.configure(text="对应 G-code 可在上方「G-code 回放…」查看")
                    self.log("已保存："+data["gh_path"],"ok")
                    self.log("完整源文件包："+data["zip_path"],"ok")
                    self.log("复制或提交时，请一起携带源文件夹，或使用完整源文件压缩包。","dim")
                    self._show_support_result(data.get("support"))
                elif kind=="sliced3mf_done":
                    self.last_output=data['path']
                    self.set_busy(False,"切片任务包已导出")
                    self.pbar.configure(value=100)
                    self.lbl_validation.configure(text="切片任务包已导出 · 保留原始 G-code，无需重新切片",fg=ACCENT)
                    self.lbl_output.configure(text="可在 Bambu Studio 预览，发送前核对机型与耗材")
                    self.log("已保存切片任务包："+data['path'],"ok")
                    self._show_support_result(data.get("support"))
                elif kind=="done":
                    self.last_output=data["path"]
                    self.set_busy(False,"G-code 已导出")
                    self.pbar.configure(value=100)
                    self.lbl_validation.configure(text="已导出 · 可继续调整纹理",fg=ACCENT)
                    self.lbl_output.configure(text=f'{data["layers"]} 层 · 模型耗材 {data["weight_g"]:.1f} g · 运动估计 {data["time_str"]}')
                    self.log("已保存："+data["path"],"ok")
                    self._show_support_result(data.get("support"))
                    if data.get("continuous_wall"):
                        self.log("连续性检查通过：模型外壁无回抽、无空走、无等待；底部开口。", "ok")
                    self.log(f'模型运动时间估计 {data["time_str"]}，不含启动校准、加热、清洗和回抽。',"dim")
        except queue.Empty:pass
        except Exception:
            self.log(traceback.format_exc(),"err")
            self.set_busy(False,"界面更新失败，请查看日志")
        finally:
            if not self._closed:self._poll_job=self.root.after(80,self._poll)

    def _show_support_result(self,support):
        if not support or support.get("mode")=="off":return
        text=(f"承托辅助：检查 {support['checked_turns']} 圈 · 大偏移 {support['severe_turns']} 圈 · "
              f"减速 {support['slowed_turns']} 圈 · 最大采样偏移 {support['max_offset_mm']:.2f} mm")
        self.log(text,"warn" if support['severe_turns'] else "dim")
        self.info("本次导出 · 承托辅助", "title")
        self.info(text,"warn" if support['severe_turns'] else "dim")
        self.info("仅为几何估计和可选轻度减速，未模拟材料下垂。")

    def _view(self,name):
        self.preview.set_view(name)
        self._sync_view_buttons()

    def _sync_view_buttons(self,event=None):
        for key,button in self._view_buttons.items():button.configure(style="Selected.Tool.TButton" if key==self.preview.view_name else "Tool.TButton")
        if not self._can_play():self._stop_play()
        self.btn_play.configure(state="normal" if self._can_play() else "disabled")
        for button in (self.btn_previous,self.btn_next):
            button.configure(state="normal" if self._can_play() else "disabled")
        self._update_replay_hint()

    def _reset_view(self):
        self.preview.reset_view()
        self._sync_view_buttons()

    def _progress_changed(self,value):
        p=max(0,min(100,float(value)))
        turns=self.model.n_layers if self.model else 0
        self.lbl_replay.configure(text=f"{p*turns/100:.1f}/{turns} 圈" if turns else f"{p:.0f}%")
        self.preview.set_progress(p/100)

    def _update_replay_hint(self):
        mode="连续单线（开底）" if self.var_continuous.get() else "常规底填充另计"
        height=f" · 圈高 {self.model.layer_height:.2f} mm" if self.model else ""
        self.lbl_path_mode.configure(text="全层外壁 · "+mode+height)

    def _step_turn(self,direction):
        if not self._can_play():return
        self._stop_play()
        turns=self.model.n_layers
        position=self.var_progress.get()*turns/100
        target=(math.floor(position+1e-7)+1) if direction>0 else (math.ceil(position-1e-7)-1)
        p=max(0.,min(100.,target/turns*100))
        self.var_progress.set(p)
        self._progress_changed(p)

    def _toggle_play(self):
        if not self._can_play():return
        if self._playing:self._stop_play();return
        if self.var_progress.get()>=99.9:self.var_progress.set(0)
        self._playing=True
        self._play_last=time.monotonic()
        self.btn_play.configure(text="暂停回放")
        self._play_tick()

    def _can_play(self):
        return (self.model is not None and not self.busy
                and not self.preview.is_loading and self.preview.point_count > 0
                and not self.preview.last_error)

    def _play_tick(self):
        if not self._playing or self._closed:return
        now=time.monotonic()
        elapsed=min(now-self._play_last,.25)
        self._play_last=now
        rate=REPLAY_SPEEDS.get(self.var_replay_speed.get(),3.)
        p=min(100,self.var_progress.get()+100*rate*elapsed/max(1,self.model.n_layers))
        self.var_progress.set(p)
        self._progress_changed(p)
        if p>=100:self._stop_play()
        else:self._play_job=self.root.after(40,self._play_tick)

    def _stop_play(self):
        self._playing=False
        if self._play_job:
            self.root.after_cancel(self._play_job)
            self._play_job=None
        if hasattr(self,"btn_play"):self.btn_play.configure(text="播放路径")

    def close(self):
        self._closed=True
        if getattr(self,"_openness_cancel",None) is not None:self._openness_cancel.set()
        if self._agent_bridge is not None:
            self._agent_bridge.close()
            self._agent_bridge=None
        if self._file_drop is not None:
            self._file_drop.close()
            self._file_drop=None
        self._stop_play()
        for job in (self._poll_job,self._trace_job,self._settings_job,getattr(self,"_quick_job",None)):
            if job:
                try:self.root.after_cancel(job)
                except tk.TclError:pass
        self.preview.close()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    App().run()
