"""Offline playback of parsed G-code. This module never controls a printer."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import math
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, colorchooser

import numpy as np

from .gcode_simulation import load_gcode
from .simulation_animation import camera_at, project_points
from .animation_sizes import ASPECT_RATIOS, SIZE_LEVELS, preset_dimensions, validate_dimensions
from .numeric_input import disable_value_wheel

BG = '#f1f3ef'
PAPER = '#ffffff'
INK = '#24342e'
MUTED = '#5c6f65'
EXTRUDE = '#23796b'
TRAVEL = '#a36623'
GRID = '#dce3db'
FONT = 'Microsoft YaHei UI'
SPEEDS = {'10 指令/秒': 10, '100 指令/秒': 100,
          '1000 指令/秒': 1000, '10000 指令/秒': 10000}
KINDS = {'extrude': '挤出走线', 'travel': '空走', 'retract': '回抽',
         'prime': '原地送丝', 'control': '控制指令', 'wait': '等待指令',
         'unknown': '未解析指令', 'skipped': '未确定的条件分支'}


@dataclass
class SceneChunk:
    cursors: np.ndarray
    xyz: np.ndarray
    kind: str


@dataclass
class PlaybackScene:
    indices: list
    chunks: list
    bounds: object


def prepare_scene(events, indices, cancel=None):
    """Group real adjacent segments without inventing links at unknown moves."""
    chunks = []
    points = []
    cursors = []
    active_kind = None
    low, high = np.full(3, np.inf), np.full(3, -np.inf)

    def flush():
        if cursors:
            chunks.append(SceneChunk(np.asarray(cursors, dtype=np.int64),
                                     np.asarray(points, dtype=np.float64), active_kind))
        points.clear()
        cursors.clear()

    for cursor, index in enumerate(indices, 1):
        if cursor % 1024 == 0 and cancel is not None and cancel.is_set():
            return None
        event = events[index]
        start, end = event.start, event.end
        if start is None or end is None:
            flush()
            active_kind = None
            continue
        if (event.kind not in ('extrude', 'travel', 'retract')
                or start is None or end is None):
            if event.kind in ('unknown', 'skipped', 'prime', 'retract'):
                flush()
                active_kind = None
            continue
        start, end = np.asarray(start, dtype=float), np.asarray(end, dtype=float)
        if not (np.isfinite(start).all() and np.isfinite(end).all()):
            flush()
            active_kind = None
            continue
        if np.linalg.norm(end - start) <= 1e-10:
            if event.kind == 'retract':
                flush()
                active_kind = None
            continue
        kind = 'extrude' if event.kind == 'extrude' else 'travel'
        if (not cursors or kind != active_kind or len(cursors) >= 256
                or not np.array_equal(points[-1], start)):
            flush()
            active_kind = kind
            points.append(start)
        points.append(end)
        cursors.append(cursor)
        low = np.minimum(low, np.minimum(start, end))
        high = np.maximum(high, np.maximum(start, end))
    flush()
    return PlaybackScene(indices, chunks, None if not chunks else np.stack((low, high)))


class GcodeCanvas(tk.Frame):
    """Project cached chunks; playback updates only changed chunk prefixes."""
    def __init__(self, master):
        super().__init__(master, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, cursor='hand2')
        self.canvas.pack(fill='both', expand=True)
        self.scene = None
        self.cursor = 0
        self.show_travel = True
        self.view = 'perspective'
        self.yaw, self.elevation = math.radians(-32), math.radians(24)
        self.zoom = 1.0
        self.pan = (0., 0.)
        self.fit_yaw = self.fit_elevation = None
        self._drag = None
        self._after = None
        self._signature = None
        self._screens = []
        self._items = {}
        self._shown = {}
        self._tip = None
        self._tip_xyz = None
        self.extrusion_color = EXTRUDE
        self.travel_color = TRAVEL
        self.canvas.bind('<Configure>', lambda e: self.schedule())
        self.canvas.bind('<ButtonPress-1>', self._press)
        self.canvas.bind('<B1-Motion>', self._move)
        self.canvas.bind('<ButtonPress-2>', self._press)
        self.canvas.bind('<B2-Motion>', self._move)
        for sequence in ('<ButtonRelease-1>', '<ButtonRelease-2>', '<FocusOut>'):
            self.canvas.bind(sequence, self._release)
        self.canvas.bind('<MouseWheel>', self._wheel)
        self.bind('<Destroy>', self._destroy, add='+')

    def _destroy(self, event):
        if event.widget is self and self._after:
            try: self.after_cancel(self._after)
            except tk.TclError: pass
            self._after = None

    def set_scene(self, scene):
        self.scene = scene
        self.cursor = 0
        self._tip_xyz = None
        self.zoom = 1.0
        self.pan = (0., 0.)
        self.fit_yaw = self.fit_elevation = None
        self._signature = None
        self.schedule()

    def set_cursor(self, cursor, position=None):
        self.cursor = int(cursor)
        self._tip_xyz = position
        self.schedule()

    def set_view(self, name):
        self.view = name
        self.zoom = 1.0
        self.pan = (0., 0.)
        self.fit_yaw = self.fit_elevation = None
        self.schedule()

    def reset_view(self):
        self.view = 'perspective'
        self.yaw, self.elevation = math.radians(-32), math.radians(24)
        self.zoom = 1.0
        self.pan = (0., 0.)
        self.fit_yaw = self.fit_elevation = None
        self.schedule()

    def _press(self, event):
        mode = 'pan' if event.num == 2 or event.state & 0x0001 else 'rotate'
        self._drag = (event.x, event.y, mode)
        self.canvas.focus_set()
        self.canvas.configure(cursor='fleur' if mode == 'pan' else 'hand2')

    def _release(self, _event=None):
        self._drag = None
        self.canvas.configure(cursor='hand2')

    def _move(self, event):
        if self._drag is None: return
        old_x, old_y, mode = self._drag
        if mode == 'pan':
            self.pan = (float(np.clip(self.pan[0] + (event.x-old_x)/max(1,self.canvas.winfo_width()), -4, 4)),
                        float(np.clip(self.pan[1] + (event.y-old_y)/max(1,self.canvas.winfo_height()), -4, 4)))
        else:
            self.yaw += (event.x - old_x) * .009
            self.elevation = float(np.clip(self.elevation + (event.y - old_y) * .007,
                                         math.radians(5), math.radians(85)))
            self.view = 'perspective'
            self.fit_yaw = self.fit_elevation = None
        self._drag = (event.x, event.y, mode)
        self.schedule()

    def _wheel(self, event):
        self.zoom = float(np.clip(self.zoom * 1.12 ** (event.delta / 120), .25, 8))
        self.schedule()
        return 'break'

    def schedule(self):
        if self._after is None:
            self._after = self.after(24, self.draw)

    def _camera(self, points):
        bounds = self.scene.bounds
        p = np.asarray(points) - bounds.mean(axis=0)
        if self.view == 'top': return p[:, :2] * (1, -1)
        if self.view == 'front': return np.stack((p[:, 0], -p[:, 2]), axis=1)
        cy, sy = math.cos(self.yaw), math.sin(self.yaw)
        ce, se = math.cos(self.elevation), math.sin(self.elevation)
        u = p[:, 0] * cy - p[:, 1] * sy
        v = p[:, 0] * sy + p[:, 1] * cy
        depth = -v * ce + p[:, 2] * se
        distance = max(float(np.linalg.norm(bounds[1] - bounds[0])) / 2, 1) * 6
        perspective = distance / np.maximum(distance - depth, distance * .35)
        return np.stack((u, -(v * se + p[:, 2] * ce)), axis=1) * perspective[:, None]

    def camera_options(self):
        """A plain snapshot, safe to hand to the background exporter."""
        return dict(view=self.view, yaw=math.degrees(self.yaw),
                    elevation=math.degrees(self.elevation), zoom=self.zoom, pan=tuple(self.pan))

    def set_camera(self, options):
        self.view = options.get('view', self.view)
        self.yaw = math.radians(options.get('yaw', math.degrees(self.yaw)))
        self.elevation = math.radians(options.get('elevation', math.degrees(self.elevation)))
        self.zoom = float(options.get('zoom', self.zoom))
        self.pan = tuple(options.get('pan', self.pan))
        self.fit_yaw = options.get('fit_yaw')
        self.fit_elevation = options.get('fit_elevation')
        self.schedule()

    def _project(self, points, width, height):
        return project_points(points, self.scene.bounds, width, height,
                              **self.camera_options(), fit_yaw=self.fit_yaw,
                              fit_elevation=self.fit_elevation)

    def draw(self):
        self._after = None
        canvas = self.canvas
        width, height = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
        if self.scene is None or self.scene.bounds is None:
            canvas.delete('all')
            self._signature = None
            canvas.create_text(width / 2, height / 2, text='打开 G-code，查看实际指令路径',
                               fill=MUTED, font=(FONT, 12))
            return
        signature = (id(self.scene), width, height, self.view, self.yaw, self.elevation, self.zoom,
                     self.pan, self.fit_yaw, self.fit_elevation, self.extrusion_color, self.travel_color)
        if signature != self._signature:
            canvas.delete('all')
            self._screens = [self._project(c.xyz, width, height) for c in self.scene.chunks]
            self._items, self._shown = {}, {}
            self._tip = canvas.create_oval(0, 0, 0, 0, fill=INK, outline=PAPER, width=1.5, state='hidden')
            self._signature = signature
        for index, chunk in enumerate(self.scene.chunks):
            count = int(np.searchsorted(chunk.cursors, self.cursor, side='right'))
            visible = count > 0 and (self.show_travel or chunk.kind != 'travel')
            state = count if visible else 0
            if self._shown.get(index, 0) != state:
                item = self._items.get(index)
                if state:
                    xy = self._screens[index][:count + 1]
                    if item is None:
                        item = canvas.create_line(*xy.ravel().tolist(),
                            fill=self.extrusion_color if chunk.kind == 'extrude' else self.travel_color,
                            width=1.15 if chunk.kind == 'extrude' else .9,
                            dash=() if chunk.kind == 'extrude' else (4, 3),
                            joinstyle=tk.ROUND, capstyle=tk.ROUND)
                        self._items[index] = item
                    else:
                        canvas.coords(item, *xy.ravel().tolist())
                        canvas.itemconfigure(item, state='normal')
                elif item is not None:
                    canvas.itemconfigure(item, state='hidden')
                self._shown[index] = state
        if self._tip_xyz is not None:
            tip = self._project(np.asarray([self._tip_xyz]), width, height)[0]
            x, y = tip
            canvas.coords(self._tip, x - 3.5, y - 3.5, x + 3.5, y + 3.5)
            canvas.itemconfigure(self._tip, state='normal')
            canvas.tag_raise(self._tip)
        else:
            canvas.itemconfigure(self._tip, state='hidden')


class GcodeSimulator(tk.Toplevel):
    """File-backed instruction playback in an independent, nonmodal window."""
    def __init__(self, master, path=None):
        super().__init__(master)
        disable_value_wheel(self)
        from . import __version__
        self.title('KoroWeave v%s · G-code 仿真回放' % __version__)
        self.configure(bg=BG)
        self.geometry('1120x790')
        self.minsize(920, 650)
        self.data = None
        self.loading = False
        self.cursor = 0
        self.selected_indices = []
        self._scenes = {}
        self._queue = queue.Queue()
        self._token = 0
        self._cancel = threading.Event()
        self._closed = False
        self._playing = False
        self._poll_after = None
        self._play_after = None
        self._last_tick = 0.
        self._fractional_steps = 0.
        self._animation_cancel = threading.Event()
        self._animation_serial = 0
        self._animation_loading = False
        self._setting_scale = False
        self.scope_var = tk.StringVar(self, '模型成形段')
        self.travel_var = tk.BooleanVar(self, True)
        self.speed_var = tk.StringVar(self, '1000 指令/秒')
        self.progress_var = tk.DoubleVar(self, 0)
        self._build()
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.bind('<Destroy>', self._on_destroy, add='+')
        self.bind('<Escape>', lambda e: self.stop())
        self._poll_after = self.after(40, self._poll)
        self._set_actions()
        if path is not None: self.load_file(path)

    def _label(self, parent, text='', **kwargs):
        return tk.Label(parent, text=text, bg=kwargs.pop('bg', BG),
                        fg=kwargs.pop('fg', INK), font=kwargs.pop('font', (FONT, 10)),
                        anchor='w', justify='left', **kwargs)

    def _build(self):
        header = tk.Frame(self, bg=PAPER, padx=20, pady=14)
        header.pack(fill='x')
        self._label(header, 'G-code 仿真回放', bg=PAPER, font=(FONT, 17, 'bold')).pack(side='left')
        ttk.Button(header, text='打开 G-code…', command=self.choose_file).pack(side='right')
        ttk.Button(header, text='课程示例', command=self.open_sample).pack(side='right', padx=(0, 8))
        self.file_label = self._label(self, '读取实际文件，逐条观察挤出与空走。', fg=MUTED)
        self.file_label.pack(fill='x', padx=20, pady=(12, 5))
        self.scope_summary_label = self._label(self, '', fg=MUTED)
        self.scope_summary_label.pack(fill='x', padx=20, pady=(0,5))
        toolbar = tk.Frame(self, bg=BG)
        toolbar.pack(fill='x', padx=20, pady=(0, 7))
        self.scope_combo = ttk.Combobox(toolbar, textvariable=self.scope_var,
            values=('模型成形段', '全部已解析指令'), state='readonly', width=19)
        self.scope_combo.pack(side='left')
        self.scope_combo.bind('<<ComboboxSelected>>', lambda e: self._change_scope())
        self.travel_check = ttk.Checkbutton(toolbar, text='显示空走', variable=self.travel_var,
                                            command=self._change_travel)
        self.travel_check.pack(side='left', padx=12)
        for name, label in (('perspective', '透视'), ('top', '顶视'), ('front', '正视')):
            ttk.Button(toolbar, text=label, width=5, command=lambda n=name: self.view.set_view(n)).pack(side='left', padx=2)
        ttk.Button(toolbar, text='重置视角', command=lambda: self.view.reset_view()).pack(side='right')
        self.view = GcodeCanvas(self)
        self.view.pack(fill='both', expand=True, padx=20)
        legend = tk.Frame(self, bg=BG)
        legend.pack(fill='x', padx=20, pady=(3, 6))
        self.extrude_legend = self._label(legend, '实线：挤出走线', fg=EXTRUDE)
        self.extrude_legend.pack(side='left')
        self.travel_legend = self._label(legend, '虚线：空走', fg=TRAVEL)
        self.travel_legend.pack(side='left', padx=18)
        ttk.Button(legend, text='挤出颜色…', command=lambda:self.choose_color('extrude')).pack(side='left')
        ttk.Button(legend, text='空走颜色…', command=lambda:self.choose_color('travel')).pack(side='left', padx=6)
        self._label(legend, '左键旋转 · 中键/Shift+左键平移 · 滚轮缩放', fg=MUTED).pack(side='right')
        controls = tk.Frame(self, bg=BG)
        controls.pack(fill='x', padx=20)
        self.play_button = ttk.Button(controls, text='播放', command=self.toggle_play)
        self.play_button.pack(side='left')
        self.restart_button = ttk.Button(controls, text='从头', command=self.restart)
        self.restart_button.pack(side='left', padx=(6, 0))
        self.prev_button = ttk.Button(controls, text='上一条', command=lambda: self.step(-1))
        self.prev_button.pack(side='left', padx=(6, 0))
        self.next_button = ttk.Button(controls, text='下一条', command=lambda: self.step(1))
        self.next_button.pack(side='left', padx=(6, 12))
        ttk.Combobox(controls, textvariable=self.speed_var, values=list(SPEEDS),
                     state='readonly', width=18).pack(side='left')
        self.counter_label = self._label(controls, '0 / 0 条', fg=MUTED)
        self.counter_label.pack(side='right')
        self.scale = ttk.Scale(self, from_=0, to=100, variable=self.progress_var, command=self._scrub)
        self.scale.pack(fill='x', padx=20, pady=(7, 9))
        facts = tk.Frame(self, bg=PAPER, padx=14, pady=10)
        facts.pack(fill='x', padx=20)
        self.command_label = self._label(facts, '尚未打开 G-code', bg=PAPER, font=(FONT, 10, 'bold'), wraplength=1020)
        self.command_label.pack(fill='x')
        self.position_label = self._label(facts, 'XYZ 未知 · F 未知', bg=PAPER, fg=MUTED)
        self.position_label.pack(fill='x', pady=(4, 0))
        self.temperature_label = self._label(facts, '喷嘴目标：未知 · 热床目标：未知', bg=PAPER, fg=MUTED)
        self.temperature_label.pack(fill='x', pady=(3, 0))
        actions = tk.Frame(self, bg=BG)
        actions.pack(fill='x', padx=20, pady=(8, 0))
        self.warning_button = ttk.Button(actions, text='解析说明与未解析指令', command=self.show_warnings)
        self.warning_button.pack(side='left')
        self.animation_button = ttk.Button(actions, text='导出动画…', command=self.animation_dialog)
        self.animation_button.pack(side='right')
        self.cancel_animation_button = ttk.Button(actions, text='取消导出', command=self.cancel_animation)
        self.cancel_animation_button.pack(side='right', padx=6)
        self.status_label = self._label(self, '仅回放已解析轨迹；不模拟实际升温、碰撞或材料塌陷。',
                                        fg=MUTED, wraplength=1040)
        self.status_label.pack(fill='x', padx=20, pady=(7, 12))

    def choose_file(self):
        path = filedialog.askopenfilename(parent=self, title='打开 G-code 或 3MF 切片包',
            filetypes=[('G-code 与 3MF 切片包', '*.gcode *.gco *.gc *.3mf'),
                       ('G-code 文件', '*.gcode *.gco *.gc'), ('3MF 切片包', '*.3mf'), ('所有文件', '*.*')])
        if path: self.load_file(path)

    def open_sample(self):
        path = Path(__file__).resolve().parents[1] / '课程连续走线示例/P2S_0.4_PETG_连续单线_敞口容器3.gcode'
        self.load_file(path)

    def load_file(self, path):
        if self._closed: return
        self._close_animation_dialog()
        self.stop()
        self.cancel_animation()
        self._animation_loading = False
        self._animation_serial += 1
        self._cancel.set()
        self._cancel = threading.Event()
        self._token += 1
        token, cancel = self._token, self._cancel
        self.data = None
        self.loading = True
        self.cursor = 0
        self.selected_indices = []
        self._scenes = {}
        self.view.set_scene(None)
        self.file_label.configure(text=str(Path(path)))
        self.scope_summary_label.configure(text='')
        self.status_label.configure(text='正在解析实际 G-code…')
        self.command_label.configure(text='正在读取文件…')
        self.position_label.configure(text='XYZ 未知 · F 未知')
        self.temperature_label.configure(text='喷嘴目标：未知 · 热床目标：未知')
        self.counter_label.configure(text='0 / 0 条')
        self.progress_var.set(0)
        self._set_actions()
        threading.Thread(target=GcodeSimulator._load_worker, args=(path, token, cancel, self._queue),
                         name='gcode-playback-loader', daemon=True).start()

    @staticmethod
    def _load_worker(path, token, cancel, results):
        try:
            data = load_gcode(path, cancel=cancel,
                progress=lambda value: results.put(('progress', token, value)))
            if cancel.is_set(): return
            all_indices = list(range(len(data.events)))
            model_indices = [i for i, event in enumerate(data.events) if event.scope == 'model']
            model_scene = prepare_scene(data.events, model_indices, cancel)
            if cancel.is_set(): return
            all_scene = model_scene if model_indices == all_indices else prepare_scene(data.events, all_indices, cancel)
            if not cancel.is_set():
                results.put(('loaded', token, (data, model_scene, all_scene)))
        except Exception as error:
            if not cancel.is_set(): results.put(('error', token, str(error)))

    def _poll(self):
        self._poll_after = None
        if self._closed: return
        try:
            while True:
                kind, token, payload = self._queue.get_nowait()
                if kind.startswith('animation_'):
                    if token != (self._token, self._animation_serial): continue
                    if kind == 'animation_progress':
                        self.status_label.configure(text=f'正在导出动画… {float(payload)*100:.0f}%')
                    else:
                        self._animation_loading = False
                        self._set_actions()
                        if kind == 'animation_done':
                            self.status_label.configure(text='动画已保存：' + str(payload))
                        elif self._animation_cancel.is_set():
                            self.status_label.configure(text='动画导出已取消。')
                        else:
                            self.status_label.configure(text='动画导出失败：' + str(payload))
                    continue
                if token != self._token: continue
                if kind == 'progress':
                    self.status_label.configure(text='正在解析实际 G-code…')
                elif kind == 'error':
                    self.loading = False
                    self.status_label.configure(text='无法打开：' + payload)
                    self.command_label.configure(text='没有可回放的文件')
                    self._set_actions()
                elif kind == 'loaded':
                    self.loading = False
                    self.data, model, all_scene = payload
                    self._scenes = {'模型成形段': model, '全部已解析指令': all_scene}
                    self.scope_var.set('模型成形段' if model.indices else '全部已解析指令')
                    self._change_scope(show_all=True)
                    warning_count = len(self.data.warnings)
                    self.warning_button.configure(text=f'解析说明与未解析指令（{warning_count} 项）')
                    note = '模型范围来自文件标记。' if self.data.has_model_scope else '文件没有模型分段标记，模型范围按全文件显示。'
                    self.status_label.configure(text=note + ' 未解析宏不代表已执行；温度为目标值。')
        except queue.Empty:
            pass
        self._poll_after = self.after(40, self._poll)

    def _change_scope(self, show_all=False):
        self._close_animation_dialog()
        self.stop()
        scene = self._scenes.get(self.scope_var.get())
        self.selected_indices = scene.indices if scene else []
        self.view.set_scene(scene)
        counts = {}
        if self.data:
            for index in self.selected_indices:
                kind = self.data.events[index].kind
                counts[kind] = counts.get(kind, 0) + 1
        self.scope_summary_label.configure(text=(
            f'当前范围：挤出 {counts.get("extrude",0):,} · 空走 {counts.get("travel",0):,} · '
            f'回抽 {counts.get("retract",0):,} · 等待 {counts.get("wait",0):,} · '
            f'未解析/未确定 {counts.get("unknown",0)+counts.get("skipped",0):,}'))
        self._set_cursor(len(self.selected_indices) if show_all else 0)
        self._set_actions()

    def _change_travel(self):
        self.view.show_travel = self.travel_var.get()
        self.view.schedule()

    def _set_actions(self):
        ready = self.data is not None and not self.loading and bool(self.selected_indices)
        for widget in (self.play_button, self.restart_button, self.prev_button, self.next_button, self.scale):
            widget.configure(state='normal' if ready else 'disabled')
        self.scope_combo.configure(state='readonly' if self.data is not None and not self.loading else 'disabled')
        self.animation_button.configure(state='normal' if ready and not self._animation_loading else 'disabled')
        self.cancel_animation_button.configure(state='normal' if self._animation_loading else 'disabled')

    def choose_color(self, kind):
        initial = self.view.extrusion_color if kind == 'extrude' else self.view.travel_color
        _rgb, color = colorchooser.askcolor(initialcolor=initial, parent=self,
                                            title='选择挤出颜色' if kind == 'extrude' else '选择空走颜色')
        if color: self.set_color(kind, color)

    def set_color(self, kind, color):
        # Tk validates colors before either the label or path is updated.
        self.winfo_rgb(color)
        if kind == 'extrude':
            self.view.extrusion_color = color
            self.extrude_legend.configure(fg=color)
        elif kind == 'travel':
            self.view.travel_color = color
            self.travel_legend.configure(fg=color)
        else:
            raise ValueError('未知线条类别')
        self.view.schedule()

    def animation_dialog(self):
        if not self.data or not self.selected_indices or self._animation_loading: return
        from .simulation_animation import available_formats
        formats = tuple(name.upper() for name in available_formats())
        if not formats:
            self.status_label.configure(text='这台电脑当前没有可用的动画导出格式。')
            return
        existing = getattr(self, '_animation_dialog', None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return existing
        self.stop()
        dialog = tk.Toplevel(self)
        self._animation_dialog = dialog
        dialog.title('导出路径动画 · 画幅、画质与镜头')
        dialog.configure(bg=PAPER)
        dialog.resizable(False, False)
        panel = tk.Frame(dialog, bg=PAPER, padx=20, pady=18)
        panel.pack(fill='both', expand=True)
        settings = tk.Frame(panel, bg=PAPER)
        settings.grid(row=0, column=0, sticky='nw', padx=(0, 24))
        right = tk.Frame(panel, bg=PAPER)
        right.grid(row=0, column=1, sticky='nw')
        custom = '自定义像素'
        scale = max(.8, min(2., self.winfo_fpixels('1i') / 96.))
        views = {'透视': 'perspective', '顶视': 'top', '正视': 'front'}
        motions = {'固定镜头': 'fixed', '缓慢环绕': 'orbit', '轻微推进': 'push'}
        quality = {'高清（推荐）': 16, '较小体积': 20}
        snapshot = self.view.camera_options()
        values = {key: tk.StringVar(dialog, value) for key, value in {
            'format': 'MP4' if 'MP4' in formats else formats[0],
            'aspect': '16:9 横版',
            'resolution': '高清 · 短边1080' if 'MP4' in formats else '轻量 · 短边540',
            'width': '1920' if 'MP4' in formats else '960',
            'height': '1080' if 'MP4' in formats else '540',
            'duration': '12', 'fps': '30' if 'MP4' in formats else '15', 'quality': '高清（推荐）',
            'view': next(k for k, v in views.items() if v == snapshot['view']),
            'yaw': '%.9g' % snapshot['yaw'], 'elevation': '%.9g' % snapshot['elevation'],
            'zoom': '%.9g' % snapshot['zoom'], 'motion': '固定镜头', 'amount': '60',
            'rise_percent': '20'}.items()}
        rise_enabled = tk.BooleanVar(dialog, False)
        pan = [snapshot['pan']]
        self._label(settings, '画面输出', bg=PAPER, font=(FONT, 11, 'bold')).grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(0, 8))
        controls = {}
        def field(row, key, label, choices=None):
            self._label(settings, label, bg=PAPER).grid(row=row, column=0, sticky='w', pady=4, padx=(0,14))
            widget = (ttk.Combobox(settings, textvariable=values[key], values=choices,
                                  state='readonly', width=22) if choices else
                      ttk.Entry(settings, textvariable=values[key], width=23))
            widget.grid(row=row, column=1, sticky='ew', pady=4)
            controls[key] = widget
            return widget
        field(1, 'format', '动画格式', formats)
        field(2, 'aspect', '画幅比例', (*ASPECT_RATIOS, custom))
        field(3, 'resolution', '分辨率 · 短边', tuple(SIZE_LEVELS))
        self._label(settings, '宽 × 高 · 像素', bg=PAPER).grid(row=4,column=0,sticky='w',pady=4,padx=(0,14))
        dimensions = tk.Frame(settings,bg=PAPER)
        dimensions.grid(row=4,column=1,sticky='ew',pady=4)
        for key in ('width','height'):
            widget=ttk.Spinbox(dimensions,from_=240,to=2560,increment=2,textvariable=values[key],width=8)
            widget.pack(side='left',fill='x',expand=True)
            controls[key]=widget
            if key=='width':self._label(dimensions,' × ',bg=PAPER).pack(side='left')
        field(5, 'duration', '时长 · 秒')
        field(6, 'fps', '帧率 · 帧/秒', ('10', '15', '24', '30'))
        field(7, 'quality', 'MP4 画质', tuple(quality))
        self._label(settings, '镜头设置', bg=PAPER, font=(FONT, 11, 'bold')).grid(
            row=8, column=0, columnspan=2, sticky='w', pady=(16, 8))
        field(9, 'view', '投影视角', tuple(views))
        field(10, 'yaw', '水平角度 · °')
        field(11, 'elevation', '俯仰角度 · °')
        field(12, 'zoom', '缩放倍率')
        field(13, 'motion', '运镜方式', tuple(motions))
        amount_label = self._label(settings, '环绕角度 · °', bg=PAPER)
        amount_label.grid(row=14, column=0, sticky='w', pady=4, padx=(0,14))
        controls['amount'] = ttk.Entry(settings, textvariable=values['amount'], width=23)
        controls['amount'].grid(row=14, column=1, sticky='ew', pady=4)
        controls['rise_enabled']=ttk.Checkbutton(settings,text='缓缓上移 · 可与任意运镜叠加',variable=rise_enabled)
        controls['rise_enabled'].grid(row=15,column=0,columnspan=2,sticky='w',pady=(12,4))
        field(16,'rise_percent','上移量 · 画面%')
        self._label(right, '镜头预览', bg=PAPER, font=(FONT, 11, 'bold')).pack(anchor='w', pady=(0,8))
        preview_stage = tk.Frame(right,bg=GRID,width=round(352*scale),height=round(330*scale))
        preview_stage.pack(fill='x')
        preview_stage.pack_propagate(False)
        preview_host = tk.Frame(preview_stage, bg=BG)
        preview_host.place(relx=.5,rely=.5,anchor='center',width=round(352*scale),height=round(198*scale))
        preview_host.pack_propagate(False)
        preview = GcodeCanvas(preview_host)
        preview.pack(fill='both', expand=True)
        preview.set_scene(self.view.scene)
        preview.set_cursor(len(self.selected_indices))
        preview.show_travel = self.travel_var.get()
        preview.extrusion_color, preview.travel_color = self.view.extrusion_color, self.view.travel_color
        timeline = tk.DoubleVar(dialog, 0.)
        info = self._label(right, '0% · 起始镜头', bg=PAPER, fg=MUTED)
        info.pack(fill='x', pady=(8, 0))
        preview_state = {'after': None, 'started': 0., 'closed': False, 'refresh': None}
        wrap=round(352*scale)
        error_label = self._label(right, '', bg=PAPER, fg='#a53d32', wraplength=wrap)
        note = self._label(right,
            '预览显示完整路径，导出时会逐渐绘制。\n镜头继承回放窗口的角度、缩放和平移。\n画面比例变化时会重新适配取景范围。',
            bg=PAPER, fg=MUTED, wraplength=wrap)
        size_state={'updating':False}

        def output_size():
            if values['aspect'].get()!=custom:
                width,height=preset_dimensions(values['aspect'].get(),values['resolution'].get())
            else:
                try:width,height=(int(values[k].get()) for k in ('width','height'))
                except ValueError:raise ValueError('自定义宽度和高度请输入整数像素。')
            return validate_dimensions(width,height,format=values['format'].get().lower())

        def size_changed(*_):
            if size_state['updating']:return
            size_state['updating']=True
            try:
                is_custom=values['aspect'].get()==custom
                controls['resolution'].configure(state='disabled' if is_custom else 'readonly')
                for key in ('width','height'):
                    controls[key].configure(state='normal' if is_custom else 'disabled',
                        increment=2 if values['format'].get()=='MP4' else 1)
                if not is_custom:
                    width,height=preset_dimensions(values['aspect'].get(),values['resolution'].get())
                    values['width'].set(str(width));values['height'].set(str(height))
            finally:size_state['updating']=False
            schedule_refresh()

        def camera_options():
            yaw, elevation, zoom = (float(values[key].get()) for key in ('yaw','elevation','zoom'))
            amount = float(values['amount'].get())
            if not all(math.isfinite(v) for v in (yaw, elevation, zoom, amount)):
                raise ValueError('镜头参数请输入有限数值。')
            if not 5 <= elevation <= 85 or not .25 <= zoom <= 8:
                raise ValueError('俯仰角度为 5～85°；缩放为 0.25～8。')
            motion = motions[values['motion'].get()]
            if motion == 'orbit' and not -360 <= amount <= 360:
                raise ValueError('环绕角度应为 -360～360°。')
            if motion == 'push' and not -50 <= amount <= 50:
                raise ValueError('推进量应为 -50～50%。')
            if motion == 'orbit' and views[values['view'].get()] != 'perspective':
                raise ValueError('环绕运镜请选择透视视角。')
            return dict(view=views[values['view'].get()], yaw=yaw, elevation=elevation,
                        zoom=zoom, pan=pan[0], motion=motion,
                        orbit_degrees=amount if motion=='orbit' else 60.,
                        push_percent=amount if motion=='push' else 12.,
                        rise_enabled=rise_enabled.get(),rise_percent=rise_amount())

        def rise_amount():
            if not rise_enabled.get():return 20.
            try:value=float(values['rise_percent'].get())
            except ValueError:raise ValueError('上移量请输入 −100～100 的数字，单位为画面高度百分比。')
            if not math.isfinite(value) or not -100<=value<=100:
                raise ValueError('上移量应为 −100～100% 画面高度；负值向下移动。')
            return value

        def refresh(*_):
            if preview_state['refresh'] is not None:
                dialog.after_cancel(preview_state['refresh'])
            preview_state['refresh'] = None
            if preview_state['closed']: return
            try:
                options = camera_options()
                width,height=output_size()
                fit=min(352*scale/width,330*scale/height)
                preview_host.place_configure(width=round(width*fit),height=round(height*fit))
                fraction = float(timeline.get()) / 100.
                preview.set_camera(camera_at(fraction, **options))
                error_label.configure(text='')
                info.configure(text='%.0f%% · %s%s' % (timeline.get(), values['motion'].get(),
                    ' ＋ 缓缓上移' if rise_enabled.get() else ''))
                motion_note='上移以当前构图为中点；正值表示镜头上升。' if rise_enabled.get() else '可独立勾选上移，与环绕或推进叠加。'
                ffmpeg_note='' if 'MP4' in formats else '\n未检测到本机 FFmpeg，当前仅提供 GIF；如需 MP4，可将 ffmpeg.exe 放到程序目录或加入系统 PATH。'
                note.configure(text=(f'输出 {width} × {height} 像素，2 倍超采样抗锯齿。\n'
                    '预览显示完整路径，导出时会逐渐绘制。\n'
                    f'{motion_note}\n'
                    '比例变化时等比适配；可点击“居中适配”。' + ffmpeg_note))
                bounds=self.view.scene.bounds
                corners=np.array([[x,y,z] for x in bounds[:,0] for y in bounds[:,1] for z in bounds[:,2]])
                for t in (0.,.25,.5,.75,1.):
                    xy=project_points(corners,bounds,width,height,**camera_at(t,**options))
                    if np.any(xy<0) or np.any(xy[:,0]>width) or np.any(xy[:,1]>height):
                        note.configure(text=note.cget('text')+'\n部分边界可能出框：请减小缩放或移动量，并预览首尾。');break
            except (ValueError, KeyError) as error:
                error_label.configure(text=str(error))

        def schedule_refresh(*_):
            if preview_state['refresh'] is not None:
                dialog.after_cancel(preview_state['refresh'])
            preview_state['refresh'] = dialog.after(80, refresh)

        ttk.Scale(right, from_=0, to=100, variable=timeline, command=refresh).pack(fill='x', pady=(5,8))
        buttons = tk.Frame(right, bg=PAPER)
        buttons.pack(fill='x')
        def stop_preview():
            if preview_state['after'] is not None:
                dialog.after_cancel(preview_state['after'])
                preview_state['after'] = None
            preview_button.configure(text='播放运镜')
        def tick():
            preview_state['after'] = None
            if preview_state['closed']: return
            fraction = min(1., (time.monotonic() - preview_state['started']) / 4.)
            timeline.set(fraction * 100)
            refresh()
            if fraction < 1.:
                preview_state['after'] = dialog.after(60, tick)
            else:
                preview_button.configure(text='播放运镜')
        def play_preview():
            if preview_state['after'] is not None:
                stop_preview()
                return
            preview_state['started'] = time.monotonic()
            preview_button.configure(text='停止预览')
            tick()
        preview_button = ttk.Button(buttons, text='播放运镜', command=play_preview)
        preview_button.pack(side='left')
        def inherit_camera():
            stop_preview()
            snapshot = self.view.camera_options()
            values['view'].set(next(k for k,v in views.items() if v==snapshot['view']))
            for key in ('yaw','elevation','zoom'):
                values[key].set('%.3f' % snapshot[key])
            pan[0] = snapshot['pan']
            timeline.set(0.)
            refresh()
        ttk.Button(buttons, text='使用回放当前镜头', command=inherit_camera).pack(side='right')
        def center_camera():
            stop_preview();values['zoom'].set('1');pan[0]=(0.,0.)
            timeline.set(0.);refresh()
        ttk.Button(right,text='居中适配',command=center_camera).pack(anchor='w',pady=(8,0))
        note.pack(fill='x', pady=(14, 4))
        self._label(right, '镜头位置：在回放窗口中键拖动后，\n点击“使用回放当前镜头”。',
                    bg=PAPER, fg=MUTED, wraplength=wrap).pack(fill='x', pady=(4,6))
        error_label.pack(fill='x', pady=(4,0))

        def mode_changed(*_):
            mode = motions[values['motion'].get()]
            controls['amount'].configure(state='disabled' if mode=='fixed' else 'normal')
            amount_label.configure(text='推进量 · %' if mode=='push' else '环绕角度 · °')
            if mode=='orbit':
                values['view'].set('透视')
                values['amount'].set('60')
            elif mode=='push':
                values['amount'].set('12')
            schedule_refresh()
        def format_changed(*_):
            gif = values['format'].get() == 'GIF'
            values['resolution'].set('轻量 · 短边540' if gif else '高清 · 短边1080')
            values['fps'].set('15' if gif else '30')
            controls['quality'].configure(state='disabled' if gif else 'readonly')
            size_changed()
        values['motion'].trace_add('write', mode_changed)
        values['format'].trace_add('write', format_changed)
        values['aspect'].trace_add('write',size_changed)
        values['resolution'].trace_add('write',size_changed)
        for key in ('yaw','elevation','zoom','view','amount','width','height','rise_percent'):
            values[key].trace_add('write', schedule_refresh)
        def rise_changed(*_):
            controls['rise_percent'].configure(state='normal' if rise_enabled.get() else 'disabled')
            schedule_refresh()
        rise_enabled.trace_add('write',rise_changed)
        # Camera editing belongs to the playback view; avoid divergent preview-only drags.
        for sequence in ('<ButtonPress-1>','<B1-Motion>','<ButtonPress-2>','<B2-Motion>','<MouseWheel>'):
            preview.canvas.unbind(sequence)
        preview.canvas.configure(cursor='arrow')
        mode_changed()
        size_changed();rise_changed()
        refresh()

        def close_dialog():
            if preview_state['closed']: return
            stop_preview()
            preview_state['closed'] = True
            if preview_state['refresh'] is not None:
                dialog.after_cancel(preview_state['refresh'])
            dialog.destroy()
        def save():
            try:
                duration, fps = float(values['duration'].get()), int(values['fps'].get())
                width, height = output_size()
                if not math.isfinite(duration) or not 1 <= duration <= 60:
                    raise ValueError('动画时长应在 1～60 秒之间。')
                if not 1 <= fps <= 30: raise ValueError('每秒帧数应在 1～30 之间。')
                gif = values['format'].get() == 'GIF'
                if gif and width*height*max(2,round(duration*fps)) > 240_000_000:
                    raise ValueError('GIF 尺寸、帧率或时长过大，请降低一项或选择 MP4。')
                options = camera_options()
                suffix = '.gif' if gif else '.mp4'
                from .app_paths import export_directory
                output = filedialog.asksaveasfilename(parent=dialog, title='保存路径动画',
                    defaultextension=suffix, initialfile=Path(self.data.path).stem+'_路径动画'+suffix,
                    initialdir=export_directory(self.data.path),
                    filetypes=[(values['format'].get()+' 动画','*'+suffix)])
                if not output: return
                self.export_animation(output, duration_s=duration, fps=fps, width=width, height=height,
                                      crf=quality[values['quality'].get()], **options)
                close_dialog()
            except (ValueError, TypeError, KeyError) as error:
                error_label.configure(text=str(error))
        footer = tk.Frame(panel, bg=PAPER)
        footer.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(16,0))
        self._label(footer, '离线路径动画 · 不代表真实打印耗时', bg=PAPER, fg=MUTED).pack(side='left')
        ttk.Button(footer, text='保存动画…', command=save).pack(side='right')
        ttk.Button(footer, text='取消', command=close_dialog).pack(side='right', padx=8)
        dialog.protocol('WM_DELETE_WINDOW', close_dialog)
        dialog.bind('<Escape>', lambda e: close_dialog())
        # Named handles also make the release check drive the real controls.
        dialog.animation_values, dialog.animation_preview = values, preview
        dialog.animation_timeline = timeline
        dialog.animation_refresh, dialog.animation_save = refresh, save
        dialog.animation_close = close_dialog
        dialog.animation_controls,dialog.animation_size=controls,output_size
        dialog.animation_rise_enabled,dialog.animation_fit=rise_enabled,center_camera
        dialog.animation_error=error_label
        return dialog

    def _close_animation_dialog(self):
        dialog = getattr(self, '_animation_dialog', None)
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    dialog.animation_close()
            except tk.TclError:
                pass
        self._animation_dialog = None

    def export_animation(self, output_path, *, duration_s=12, fps=30, width=1920, height=1080,
                         view=None, yaw=None, elevation=None, zoom=None, pan=None,
                         motion='fixed', orbit_degrees=60., push_percent=12.,
                         rise_enabled=False,rise_percent=20.,crf=16):
        if not self.data or not self.selected_indices:
            raise ValueError('请先打开可回放的 G-code。')
        if self._animation_loading:
            raise ValueError('请等待当前动画完成或先取消导出。')
        self.stop()
        self._animation_cancel = threading.Event()
        self._animation_serial += 1
        token = (self._token, self._animation_serial)
        self._animation_loading = True
        self._set_actions()
        self.status_label.configure(text='正在导出动画…')
        results = self._queue
        camera = self.view.camera_options()
        overrides = dict(view=view,yaw=yaw,elevation=elevation,zoom=zoom,pan=pan)
        camera.update({k:v for k,v in overrides.items() if v is not None})
        options = dict(event_indices=list(self.selected_indices),
            extrusion_color=self.view.extrusion_color, travel_color=self.view.travel_color,
            width=width, height=height, duration_s=duration_s, fps=fps, **camera,
            camera_bounds=np.array(self.view.scene.bounds,copy=True),
            motion=motion,orbit_degrees=orbit_degrees,push_percent=push_percent,
            rise_enabled=rise_enabled,rise_percent=rise_percent,crf=crf,
            show_travel=self.travel_var.get(), cancel=self._animation_cancel,
            progress=lambda value:results.put(('animation_progress', token, value)))
        threading.Thread(target=GcodeSimulator._animation_worker, args=(self.data, output_path, token, options, results),
                         name='gcode-animation-export', daemon=True).start()

    @staticmethod
    def _animation_worker(data, output_path, token, options, results):
        try:
            from .simulation_animation import export_animation
            export_animation(data, output_path, **options)
            results.put(('animation_done', token, str(output_path)))
        except Exception as error:
            results.put(('animation_error', token, str(error)))

    def cancel_animation(self):
        self._animation_cancel.set()
        if self._animation_loading:
            self.status_label.configure(text='正在取消动画导出…')

    def _set_cursor(self, cursor):
        self.cursor = max(0, min(len(self.selected_indices), int(cursor)))
        self._setting_scale = True
        self.progress_var.set(100 * self.cursor / max(1, len(self.selected_indices)))
        self._setting_scale = False
        self.counter_label.configure(text=f'{self.cursor:,} / {len(self.selected_indices):,} 条')
        if not self.data or not self.cursor:
            self.view.set_cursor(self.cursor)
            self.command_label.configure(text='回放起点 · 下一条开始')
            self.position_label.configure(text='XYZ 未知 · F 未知')
            self.temperature_label.configure(text='喷嘴目标：未知 · 热床目标：未知')
            return
        event = self.data.events[self.selected_indices[self.cursor - 1]]
        self.view.set_cursor(self.cursor, event.end if event.kind not in ('unknown', 'skipped') else None)
        kind = KINDS.get(event.kind, event.kind)
        self.command_label.configure(text=f'第 {event.line_number:,} 行 · {kind}   {event.command}')
        position = 'XYZ 未知' if event.end is None else '  '.join(f'{a} {v:.3f}' for a, v in zip('XYZ', event.end)) + ' mm'
        feed = '未知' if event.feed_mm_min is None else f'{event.feed_mm_min:g} mm/min'
        extrusion = '未知' if event.extrusion_delta is None else f'{event.extrusion_delta:+.5f} mm'
        self.position_label.configure(text=position + '   ·   F ' + feed + '   ·   ΔE ' + extrusion)
        nozzle = '未知' if event.nozzle_target is None else f'{event.nozzle_target:g}°C'
        bed = '未知' if event.bed_target is None else f'{event.bed_target:g}°C'
        self.temperature_label.configure(text=f'喷嘴目标：{nozzle}   ·   热床目标：{bed}')

    def _scrub(self, percent):
        if not self._setting_scale:
            self.stop()
            self._set_cursor(round(float(percent) / 100 * len(self.selected_indices)))

    def step(self, delta):
        self.stop()
        self._set_cursor(self.cursor + int(delta))

    def restart(self):
        self.stop()
        self._set_cursor(0)

    def toggle_play(self):
        if self._playing:
            self.stop()
            return
        if not self.selected_indices or self.loading: return
        if self.cursor >= len(self.selected_indices): self._set_cursor(0)
        self._playing = True
        self._last_tick = time.monotonic()
        self._fractional_steps = 0.
        self.play_button.configure(text='暂停')
        self._tick()

    def _tick(self):
        self._play_after = None
        if not self._playing or self._closed: return
        now = time.monotonic()
        elapsed = min(now - self._last_tick, .25)
        self._last_tick = now
        self._fractional_steps += elapsed * SPEEDS.get(self.speed_var.get(), 1000)
        steps = int(self._fractional_steps)
        self._fractional_steps -= steps
        if steps: self._set_cursor(self.cursor + steps)
        if self.cursor >= len(self.selected_indices): self.stop()
        else: self._play_after = self.after(40, self._tick)

    def stop(self):
        self._playing = False
        if self._play_after is not None:
            try: self.after_cancel(self._play_after)
            except tk.TclError: pass
            self._play_after = None
        if hasattr(self, 'play_button'):
            try: self.play_button.configure(text='播放')
            except tk.TclError: pass

    def show_warnings(self):
        window = tk.Toplevel(self)
        window.title('G-code 解析说明')
        window.geometry('760x460')
        text = tk.Text(window, wrap='word', bg=PAPER, fg=INK, font=(FONT, 10), padx=16, pady=14)
        bar = ttk.Scrollbar(window, command=text.yview)
        bar.pack(side='right', fill='y')
        text.pack(fill='both', expand=True)
        text.configure(yscrollcommand=bar.set)
        lines = ['这是已解析指令的离线轨迹回放，不发送打印任务。',
                 '温度显示目标值；等待事件不代表喷嘴已经达到目标。',
                 '未知位置不画轨迹，未确定条件分支不按已执行处理。',
                 '未解析的曲线、私有宏和硬件动作不会补画为猜测直线。',
                 '播放速度按指令/秒计算，不对应实际加速度、加热或打印耗时。', '']
        lines.extend(self.data.warnings if self.data else ['尚未打开文件。'])
        text.insert('1.0', '\n\n'.join(lines))
        text.configure(state='disabled')

    def _on_destroy(self, event):
        if event.widget is self: self._cleanup()

    def _cleanup(self):
        if self._closed: return
        self._close_animation_dialog()
        self._closed = True
        self._cancel.set()
        self._animation_cancel.set()
        self.stop()
        if self._poll_after is not None:
            try: self.after_cancel(self._poll_after)
            except tk.TclError: pass
            self._poll_after = None

    def close(self):
        self._cleanup()
        self.destroy()


def open_simulator(master, path=None):
    return GcodeSimulator(master, path)
