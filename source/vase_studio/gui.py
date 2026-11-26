# -*- coding: utf-8 -*-
"""Tkinter 图形界面。"""

from __future__ import annotations

import os
import queue
import threading
import traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from .model import VaseModel, BEAD
from .weave import WeaveParams, validate, amp_limits, WAVES
from .gcode import generate
from .numeric_input import disable_value_wheel

WAVE_KEYS = list(WAVES.keys())
WAVE_LABELS = {v: k for k, v in WAVES.items()}


def _dpi():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


class App:
    def __init__(self):
        _dpi()
        self.root = tk.Tk()
        disable_value_wheel(self.root)
        self.root.title("KoroWeave · 花瓶/容器编织纹理 G-code 生成器（P2S · PETG · 0.4mm）")
        self.root.geometry("1280x840")
        self.root.minsize(1180, 700)

        self.style = ttk.Style()
        try:
            self.style.theme_use("vista")
        except Exception:
            pass
        self.style.configure(".", font=("Microsoft YaHei UI", 10))
        self.style.configure("Treeview", rowheight=22)

        self.model: VaseModel | None = None
        self.q = queue.Queue()
        self.busy = False
        self.issues = []

        self.var_unit = tk.StringVar(value="auto")
        self.var_n = tk.StringVar(value="14")
        self.var_amp = tk.StringVar(value="1.9")
        self.var_rows = tk.StringVar(value="3")
        self.var_shift = tk.StringVar(value="0.57")
        self.var_wave = tk.StringVar(value=WAVES["triangle"])
        self.var_flat = tk.StringVar(value="5")
        self.var_ramp = tk.StringVar(value="11")
        self.var_hint = tk.StringVar(value="")

        self._build()
        self.root.after(80, self._poll)

    # ------------------------------------------------------------------
    def _build(self):
        top = ttk.Frame(self.root, padding=(12, 10, 12, 6))
        top.pack(fill="x")
        self.btn_open = ttk.Button(top, text="导入 STL 模型…", command=self.on_open)
        self.btn_open.pack(side="left")
        self.lbl_file = ttk.Label(top, text="未导入模型", foreground="#666666")
        self.lbl_file.pack(side="left", padx=12)
        ttk.Label(top, text="单位").pack(side="right", padx=(0, 6))
        cb = ttk.Combobox(top, textvariable=self.var_unit, values=["auto", "cm", "mm"],
                          width=6, state="readonly")
        cb.pack(side="right")

        body = ttk.Frame(self.root, padding=(12, 0, 12, 6))
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        # ---- 左：模型分析 --------------------------------------------
        lf = ttk.LabelFrame(body, text=" 模型分析 / 可打印性检测 ", padding=8)
        lf.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        lf.rowconfigure(0, weight=1)
        lf.columnconfigure(0, weight=1)
        self.txt_info = tk.Text(lf, wrap="word", width=58, height=22, relief="flat",
                                background="#ffffff", padx=10, pady=8)
        self.txt_info.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.txt_info.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.txt_info.configure(yscrollcommand=sb.set, state="disabled")
        self.txt_info.tag_configure("ok", foreground="#1a7f37")
        self.txt_info.tag_configure("err", foreground="#c62828")
        self.txt_info.tag_configure("warn", foreground="#b26a00")
        self.txt_info.tag_configure("title", font=("Microsoft YaHei UI", 10, "bold"),
                                    spacing1=6, spacing3=4)
        self.txt_info.tag_configure("dim", foreground="#555555")

        # ---- 右：参数 ------------------------------------------------
        rf = ttk.LabelFrame(body, text=" 纹理参数 ", padding=10)
        rf.grid(row=0, column=1, sticky="nsew")
        rf.columnconfigure(1, weight=0)
        rf.columnconfigure(2, weight=1)

        rows = [
            ("n（cells）", self.var_n, "圆周上的编织单元数，3~200"),
            ("A（amp, mm）", self.var_amp, "径向振幅，建议不超过壁厚"),
            ("band_rows", self.var_rows, "每个带包含的层数，1~40"),
            ("band_shift", self.var_shift, "相邻带的错位量，0~1.0 cell"),
        ]
        r = 0
        for label, var, tip in rows:
            ttk.Label(rf, text=label).grid(row=r, column=0, sticky="w", pady=5)
            ttk.Entry(rf, textvariable=var, width=12).grid(row=r, column=1, sticky="w", padx=8)
            ttk.Label(rf, text=tip, foreground="#777777", wraplength=300,
                      justify="left").grid(row=r, column=2, sticky="w")
            r += 1

        ttk.Label(rf, text="波形").grid(row=r, column=0, sticky="w", pady=4)
        self.cb_wave = ttk.Combobox(rf, textvariable=self.var_wave, state="readonly",
                                    values=[WAVES[k] for k in WAVE_KEYS], width=16)
        self.cb_wave.grid(row=r, column=1, columnspan=2, sticky="w", padx=8)
        r += 1

        ttk.Separator(rf, orient="horizontal").grid(row=r, column=0, columnspan=3,
                                                   sticky="ew", pady=10)
        r += 1
        ttk.Label(rf, text="（以下两项仅“敞口容器”可设置）", foreground="#777777"
                  ).grid(row=r, column=0, columnspan=3, sticky="w")
        r += 1
        self.lbl_flat = ttk.Label(rf, text="无纹理平壁高度 mm")
        self.lbl_flat.grid(row=r, column=0, sticky="w", pady=4)
        self.e_flat = ttk.Entry(rf, textvariable=self.var_flat, width=14)
        self.e_flat.grid(row=r, column=1, sticky="w", padx=8)
        self.lbl_flat_tip = ttk.Label(rf, text="底部到纹理起点的高度", foreground="#777777",
                                      wraplength=300, justify="left")
        self.lbl_flat_tip.grid(row=r, column=2, sticky="w")
        r += 1
        self.lbl_ramp = ttk.Label(rf, text="渐入区高度 mm")
        self.lbl_ramp.grid(row=r, column=0, sticky="w", pady=4)
        self.e_ramp = ttk.Entry(rf, textvariable=self.var_ramp, width=14)
        self.e_ramp.grid(row=r, column=1, sticky="w", padx=8)
        self.lbl_ramp_tip = ttk.Label(rf, text="振幅从 0 线性增长到 A", foreground="#777777",
                                      wraplength=300, justify="left")
        self.lbl_ramp_tip.grid(row=r, column=2, sticky="w")
        r += 1

        ttk.Separator(rf, orient="horizontal").grid(row=r, column=0, columnspan=3,
                                                   sticky="ew", pady=10)
        r += 1
        ttk.Label(rf, text="打印机 Bambu Lab P2S ｜ 耗材 PETG ｜ 喷嘴 0.4mm\n"
                           f"层高 0.20 mm ｜ 走线 {BEAD:.2f} mm ｜ 螺旋单壁花瓶模式",
                  foreground="#555555", wraplength=460,
                  justify="left").grid(row=r, column=0, columnspan=3, sticky="w")
        r += 1
        ttk.Label(rf, textvariable=self.var_hint, foreground="#1a5fb4",
                  wraplength=460).grid(row=r, column=0, columnspan=3, sticky="w", pady=(8, 2))
        r += 1

        btns = ttk.Frame(rf)
        btns.grid(row=r, column=0, columnspan=3, sticky="w", pady=10)
        self.btn_check = ttk.Button(btns, text="校验参数", command=self.on_check)
        self.btn_check.pack(side="left")
        self.btn_gen = ttk.Button(btns, text="生成 G-code…", command=self.on_generate)
        self.btn_gen.pack(side="left", padx=8)
        rf.rowconfigure(r + 1, weight=1)

        # ---- 底部：进度 + 日志 ---------------------------------------
        bottom = ttk.Frame(self.root, padding=(12, 0, 12, 10))
        bottom.pack(side="bottom", fill="x")
        pf = ttk.Frame(bottom)
        pf.pack(fill="x")
        self.pbar = ttk.Progressbar(pf, mode="determinate", maximum=100)
        self.pbar.pack(side="left", fill="x", expand=True)
        self.lbl_state = ttk.Label(pf, text="就绪", width=26, anchor="e")
        self.lbl_state.pack(side="right", padx=(10, 0))

        logf = ttk.LabelFrame(bottom, text=" 运行日志 ", padding=6)
        logf.pack(fill="both", expand=True, pady=(8, 0))
        self.txt_log = tk.Text(logf, height=8, wrap="word", relief="flat",
                               background="#ffffff", padx=8, pady=6, state="disabled")
        self.txt_log.pack(side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(logf, orient="vertical", command=self.txt_log.yview)
        lsb.pack(side="right", fill="y")
        self.txt_log.configure(yscrollcommand=lsb.set)
        self.txt_log.tag_configure("err", foreground="#c62828")
        self.txt_log.tag_configure("warn", foreground="#b26a00")
        self.txt_log.tag_configure("ok", foreground="#1a7f37")

        body.pack(fill="both", expand=True)
        self.root.update_idletasks()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w = min(max(1240, self.root.winfo_reqwidth() + 8), sw - 60)
        h = min(max(800, self.root.winfo_reqheight() + 8), sh - 100)
        self.root.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 3)))
        self.root.minsize(min(1100, w), min(680, h))

    # ------------------------------------------------------------------
    def log(self, msg, tag=None):
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", msg + "\n", tag or ())
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def info(self, text, tag=None):
        self.txt_info.configure(state="normal")
        self.txt_info.insert("end", text + "\n", tag or ())
        self.txt_info.configure(state="disabled")

    def info_top(self):
        self.txt_info.configure(state="normal")
        self.txt_info.see("1.0")
        self.txt_info.configure(state="disabled")

    def info_clear(self):
        self.txt_info.configure(state="normal")
        self.txt_info.delete("1.0", "end")
        self.txt_info.configure(state="disabled")

    def set_busy(self, busy, text="处理中…"):
        self.busy = busy
        st = "disabled" if busy else "normal"
        self.btn_open.configure(state=st)
        self.btn_check.configure(state=st)
        self.btn_gen.configure(state=st)
        self.lbl_state.configure(text=text)
        if busy:
            self.pbar.configure(value=0)

    # ------------------------------------------------------------------
    def on_open(self):
        path = filedialog.askopenfilename(
            title="选择 STL 模型",
            filetypes=[("STL 模型", "*.stl"), ("所有文件", "*.*")])
        if not path:
            return
        self.lbl_file.configure(text=path, foreground="#222222")
        self.set_busy(True, "正在分析模型…")
        self.log("导入：%s" % path)
        threading.Thread(target=self._load_worker, args=(path,), daemon=True).start()

    def _load_worker(self, path):
        try:
            m = VaseModel(path, unit=self.var_unit.get())
            m.analyze(progress=lambda p: self.q.put(("prog", p)))
            self.q.put(("model", m))
        except Exception as e:
            self.q.put(("err", "模型分析失败：%s" % e))

    # ------------------------------------------------------------------
    def _read_params(self, model):
        n = int(float(self.var_n.get()))
        amp = float(self.var_amp.get())
        rows = int(float(self.var_rows.get()))
        shift = float(self.var_shift.get())
        wave = self.var_wave.get()
        wave_key = WAVE_LABELS.get(wave, wave)
        if model.kind == "container":
            flat = float(self.var_flat.get())
            ramp = float(self.var_ramp.get())
        else:
            flat = 0.0
            ramp = 0.0
        return WeaveParams(n=n, amp=amp, band_rows=rows, band_shift=shift,
                           wave=wave_key, flat_h=flat, ramp_h=ramp)

    def on_check(self):
        if not self.model:
            messagebox.showwarning("提示", "请先导入 STL 模型")
            return
        try:
            p = self._read_params(self.model)
        except ValueError:
            messagebox.showerror("参数错误", "参数必须是数字")
            return
        iss, notes, amax = validate(self.model, p)
        self.issues = iss
        self.log("---- 参数校验 ----")
        for i in iss:
            self.log(("[错误] " if i.level == "error" else "[警告] ") + i.msg,
                     "err" if i.level == "error" else "warn")
        for t in notes:
            self.log("[提示] " + t, "ok")
        if not iss:
            self.log("[通过] 参数与模型无冲突", "ok")
        nbad = sum(1 for i in iss if i.level == "error")
        self.lbl_state.configure(text="校验完成：%d 处错误" % nbad if nbad else "校验通过")

    # ------------------------------------------------------------------
    def on_generate(self):
        if not self.model:
            messagebox.showwarning("提示", "请先导入 STL 模型")
            return
        if not self.model.printable:
            messagebox.showerror("模型不可打印", "该模型未通过可打印性检测，请更换模型。")
            return
        try:
            p = self._read_params(self.model)
        except ValueError:
            messagebox.showerror("参数错误", "参数必须是数字")
            return
        iss, notes, amax = validate(self.model, p)
        errs = [i for i in iss if i.level == "error"]
        if errs:
            for i in iss:
                self.log(("[错误] " if i.level == "error" else "[警告] ") + i.msg,
                         "err" if i.level == "error" else "warn")
            messagebox.showerror("参数冲突", "参数与模型存在冲突，无法生成：\n\n" +
                                 "\n".join(i.msg for i in errs))
            return

        base = os.path.splitext(self.model.path)[0]
        default = base + "_weave.gcode"
        out = filedialog.asksaveasfilename(
            title="保存 G-code", defaultextension=".gcode",
            initialdir=os.path.dirname(self.model.path),
            initialfile=os.path.basename(default),
            filetypes=[("G-code 文件", "*.gcode")])
        if not out:
            return

        for i in iss:
            if i.level == "warn":
                self.log("[警告] " + i.msg, "warn")
        self.set_busy(True, "正在生成 G-code…")
        self.log("开始生成：%s" % out)
        threading.Thread(target=self._gen_worker, args=(self.model, p, out),
                         daemon=True).start()

    def _gen_worker(self, model, params, out):
        try:
            st = generate(model, params, out,
                          progress=lambda v: self.q.put(("prog", v)),
                          log=lambda s: self.q.put(("log", s)))
            self.q.put(("done", st))
        except Exception:
            self.q.put(("err", "生成失败：\n" + traceback.format_exc()))

    # ------------------------------------------------------------------
    def _poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "prog":
                    self.pbar.configure(value=data * 100)
                elif kind == "log":
                    self.log(data)
                elif kind == "err":
                    self.set_busy(False, "出错")
                    self.log(str(data), "err")
                    messagebox.showerror("出错了", str(data)[:1200])
                elif kind == "model":
                    self._on_model(data)
                elif kind == "done":
                    self.set_busy(False, "生成完成")
                    self.pbar.configure(value=100)
                    st = data
                    self.log("完成：%d 层 ｜ 路径 %.1f mm ｜ 耗材 %.1f g ｜ 预计 %s"
                             % (st["layers"], st["length_mm"], st["weight_g"], st["time_str"]),
                             "ok")
                    messagebox.showinfo("生成完成",
                                        "G-code 已保存：\n%s\n\n%d 层 / 预计 %s / 耗材 %.1f g"
                                        % (st["path"], st["layers"], st["time_str"], st["weight_g"]))
        except queue.Empty:
            pass
        self.root.after(80, self._poll)

    def _on_model(self, m: VaseModel):
        self.model = m
        self.set_busy(False, "模型已就绪")
        self.pbar.configure(value=100)
        self.info_clear()
        self.info("模型分析", "title")
        for s in m.summary_lines():
            self.info("  " + s)
        self.info("")
        if m.printable:
            self.info("结论：可以打印，可继续设置纹理参数。", "ok")
        else:
            self.info("结论：不可打印，请修正模型（%d 项错误）。" % len(m.errors), "err")
        self.info("")
        self.info("可打印性检测", "title")
        for c in m.checks:
            if c.ok:
                self.info("  ✔ %s — %s" % (c.name, c.detail), "ok")
            else:
                self.info("  ✘ %s — %s" % (c.name, c.detail),
                          "err" if c.level == "error" else "warn")
        self.info("")
        self.info_top()

        # 默认参数
        if m.kind == "container":
            self.var_flat.set("%.2f" % (m.solid_bottom_mm + 1.0))
            self.var_ramp.set("%.1f" % min(11.0, max(2.0, m.height - m.solid_bottom_mm - 6.0)))
            for w in (self.lbl_flat, self.e_flat, self.lbl_flat_tip,
                      self.lbl_ramp, self.e_ramp, self.lbl_ramp_tip):
                w.configure(state="normal")
            self.e_flat.configure(state="normal")
            self.e_ramp.configure(state="normal")
        else:
            self.var_flat.set("0")
            self.var_ramp.set("0")
            self.e_flat.configure(state="disabled")
            self.e_ramp.configure(state="disabled")

        try:
            p = self._read_params(m)
            amax, why, ahard, _hwhy = amp_limits(m, p)
            self.var_hint.set("建议：A ≤ %.2f mm（%s）；n 上限约 %d（单元宽 ≥ 2.5mm）"
                              % (amax, why, int(m.min_perimeter() / 2.5)))
        except Exception:
            self.var_hint.set("")
        self.log("模型分析完成：" + ("敞口容器" if m.kind == "container" else
                                  "通筒" if m.kind == "tube" else "未知") +
                 "，%d 层" % m.n_layers)

    # ------------------------------------------------------------------
    def run(self):
        self.log("提示：导入 STL 后先看左侧可打印性检测，再设置参数并生成 G-code。")
        self.root.mainloop()


def main():
    App().run()
