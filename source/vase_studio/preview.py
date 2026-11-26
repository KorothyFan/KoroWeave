# -*- coding: utf-8 -*-
"""Interactive, full-layer outer-wall view with cached OpenGL strand rendering.

Geometry is prepared in one background worker.  Canvas operations and polling
stay on the Tk thread.  The input model must already have completed analyze();
params is a plain WeaveParams object, never a collection of Tk variables.
Every outer-wall turn is retained; bottom infill and machine moves are omitted.
"""

from __future__ import annotations

import copy
import math
import queue
import threading
import time
import tkinter as tk

import numpy as np
from PIL import Image, ImageDraw, ImageTk

from .bead_render import render_beads, project_points


class ToolpathPreview(tk.Frame):
    """STL contour preview with every displaced layer and progressive motion.

    Public state for a containing GUI: view_name, progress, zoom, pan, is_loading,
    status, last_error, sample_count and point_count.  ``<<PreviewUpdated>>``
    fires after geometry/status changes.  Call public methods on the Tk thread.
    """

    BACKGROUND = "#f1f3ef"
    PATH_COLOR = "#287c71"
    GRID_COLOR = "#dce2db"
    TEXT_COLOR = "#61766e"
    VIEWS = ("perspective", "top", "front")
    INTERACTION_HINT = "左键旋转 · 中键 / Shift+左键平移 · 滚轮缩放"

    def __init__(self, master, **kwargs):
        kwargs.setdefault("background", self.BACKGROUND)
        super().__init__(master, **kwargs)
        self.canvas = tk.Canvas(
            self, background=self.BACKGROUND, highlightthickness=0,
            borderwidth=0, cursor="hand2", takefocus=True,
        )
        self.canvas.pack(fill="both", expand=True)

        self.view_name = "perspective"
        self.progress = 1.0
        self.zoom = 1.0
        self.pan = np.zeros(2, dtype=np.float64)
        self.is_loading = False
        self.status = ""
        self.last_error = ""
        self.sample_count = 0
        self.point_count = 0
        self.continuous_wall = False
        self.render_mode = "material"
        self.material_line_width = 0.42
        self.material_layer_height = 0.2
        self.render_stats = {}
        self.rendered_progress = 0.0
        self.rendered_camera_signature = None
        self.is_rendering = False
        self._material_error = ""
        self._yaw = math.radians(-32)
        self._elevation = math.radians(24)
        self._drag = None
        self._drag_mode = None
        self._drag_button = None
        self._model_token = 0
        self._model = None
        self._params = None
        self._paths = []
        self._bounds = None
        self._center = np.zeros(3)
        self._n_layers = 0
        self._closed = threading.Event()
        self._model_cancel = threading.Event()
        self._params_cancel = threading.Event()
        self._jobs = queue.Queue()
        self._results = queue.Queue()
        self._draw_after = None
        self._poll_after = None
        self._fit_signature = None
        self._fit_scale = 1.0
        self._screen_origin = np.zeros(2)
        self._scene_signature = None
        self._screen_paths = []
        self._line_ids = {}
        self._shown_layers = set()
        self._partial_item = None
        self._tip_item = None
        self._message_item = None
        self._material_scene_signature = None
        self._material_request_signature = None
        self._material_photo = None
        self._material_image_item = None
        self._material_cancel = threading.Event()
        self._material_jobs = queue.Queue()
        self._material_results = queue.Queue()
        self._material_request_id = 0
        self._material_presented_id = -1
        self._material_quick_until = 0.0
        self._material_settle_after = None

        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<ButtonPress-2>", self._on_press)
        self.canvas.bind("<B2-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-2>", self._on_release)
        self.canvas.bind("<FocusOut>", self._cancel_drag)
        self.canvas.bind("<Escape>", self._cancel_drag)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", self._on_wheel)
        self.canvas.bind("<Button-5>", self._on_wheel)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._thread = threading.Thread(
            target=self._worker, name="vase-path-preview", daemon=True,
        )
        self._thread.start()
        self._material_thread = threading.Thread(
            target=self._material_worker, name="vase-material-render", daemon=True,
        )
        self._material_thread.start()
        self._poll_after = self.after(12, self._poll)
        self._schedule_draw()

    def set_model(self, model, params=None):
        """Start contour preparation without blocking the GUI; None clears it."""
        if self._closed.is_set():
            return
        self._model_cancel.set()
        self._params_cancel.set()
        self._model_cancel = threading.Event()
        self._params_cancel = threading.Event()
        self._model_token += 1
        self._model = model
        if model is not None:
            self.material_line_width = float(model.line_width)
            self.material_layer_height = float(model.layer_height)
        self._material_cancel.set()
        self._material_scene_signature = None
        self._material_request_signature = None
        self._params = copy.copy(params) if params is not None else None
        self._paths = []
        self._bounds = None
        self.sample_count = 0
        self.point_count = 0
        self.last_error = ""
        self._n_layers = 0
        self._fit_signature = None
        self.zoom = 1.0
        self.pan[:] = 0.0
        self._cancel_drag()
        self.is_loading = model is not None
        self.status = "正在读取 STL 轮廓…" if model is not None else ""
        if model is not None:
            self._jobs.put((
                "model", self._model_token, model, self._params,
                self._model_cancel, self._params_cancel, self.continuous_wall,
            ))
        self._notify()
        self._schedule_draw()

    def set_params(self, params):
        """Rebuild displacement from cached NumPy contours, without re-slicing."""
        if self._closed.is_set():
            return
        self._params = copy.copy(params) if params is not None else None
        self._params_cancel.set()
        self._params_cancel = threading.Event()
        if self._model is None:
            return
        self.is_loading = True
        self.last_error = ""
        self.status = "正在更新编织路径…"
        self._jobs.put((
            "params", self._model_token, None, self._params,
            self._model_cancel, self._params_cancel, self.continuous_wall,
        ))
        self._notify()
        self._schedule_draw()

    def set_continuous_wall(self, enabled):
        """Match export's open-bottom mode, rebuilding cached geometry only."""
        enabled = bool(enabled)
        if enabled == self.continuous_wall:
            return
        self.continuous_wall = enabled
        self.set_params(self._params)

    def set_render_mode(self, mode):
        """Choose opaque strand volume or the original fine-line path view."""
        if mode not in ("material", "lines"):
            raise ValueError("未知预览模式：%s" % mode)
        if mode == self.render_mode:
            return
        self.render_mode = mode
        self._material_cancel.set()
        self._material_scene_signature = None
        self._material_request_signature = None
        self._scene_signature = None
        self.canvas.delete("all")
        self._material_photo = None
        self._notify()
        self._schedule_draw()

    def set_material_dimensions(self, line_width, layer_height):
        """Update physical display dimensions without reslicing the model."""
        line_width, layer_height = float(line_width), float(layer_height)
        if not all(math.isfinite(v) and v > 0 for v in (line_width, layer_height)):
            raise ValueError("预览线宽与圈高必须为正有限数值")
        if (line_width, layer_height) == (self.material_line_width, self.material_layer_height):
            return
        self.material_line_width, self.material_layer_height = line_width, layer_height
        self._material_request_signature = None
        self._notify()
        self._schedule_draw()

    def set_progress(self, fraction):
        """Reveal every turn progressively, including its partial current move."""
        value = float(fraction)
        if not math.isfinite(value):
            value = 0.0
        previous = self.progress
        self.progress = max(0.0, min(1.0, value))
        if self.progress < previous-1e-9 and self.render_mode == "material":
            # A backwards seek must not retain a picture of future deposition.
            if self._material_image_item is not None:
                try:
                    self.canvas.itemconfigure(self._material_image_item, image="")
                except tk.TclError:
                    pass
            self._material_photo = None
        self._material_quick_until = time.monotonic()+.22
        self._schedule_material_settle()
        self._schedule_draw()

    def reset_view(self):
        self.view_name = "perspective"
        self._yaw = math.radians(-32)
        self._elevation = math.radians(24)
        self.zoom = 1.0
        self.pan[:] = 0.0
        self._cancel_drag()
        self._fit_signature = None
        self._notify()
        self._schedule_draw()

    def set_view(self, name):
        if name not in self.VIEWS:
            raise ValueError("未知预览视图：%s" % name)
        self.view_name = name
        self.zoom = 1.0
        self.pan[:] = 0.0
        self._cancel_drag()
        self._fit_signature = None
        self._notify()
        self._schedule_draw()

    def close(self):
        """Cancel pending work; safe to call more than once or before destroy."""
        if self._closed.is_set():
            return
        self._cancel_drag()
        self._closed.set()
        self._model_cancel.set()
        self._params_cancel.set()
        self._material_cancel.set()
        self._jobs.put(None)
        self._material_jobs.put(None)
        for handle in (self._draw_after, self._poll_after):
            if handle is not None:
                try:
                    self.after_cancel(handle)
                except tk.TclError:
                    pass
        self._draw_after = self._poll_after = None
        if self._material_settle_after is not None:
            try:
                self.after_cancel(self._material_settle_after)
            except tk.TclError:
                pass
            self._material_settle_after = None

    @staticmethod
    def _sample_layers(n_layers, base_layers):
        # Kept as a compatibility name for existing host code. No Z turns
        # are sampled out: omitted turns falsely suggest millimetre gaps.
        return list(range(n_layers))

    def _build_base(self, model, cancel, token):
        # VaseModel.contour writes its cache. A shallow clone shares immutable
        # analyzed mesh/layers while keeping preview cache writes independent
        # of G-code generation and model validation.
        local_model = copy.copy(model)
        if hasattr(local_model, "_contour_cache"):
            local_model._contour_cache = {}
        n_layers = int(local_model.n_layers)
        if n_layers <= 0:
            raise ValueError("模型没有可预览的切片")
        layer_h = getattr(local_model, "layer_h", None)
        h = float(local_model.layer_height if layer_h is None else layer_h)
        kind = local_model.kind
        base_layers = int(local_model.bottom_layers) if kind == "container" else 0
        samples = self._sample_layers(n_layers, base_layers)
        needed = set(samples)
        needed.update(k - 1 for k in samples if k > 0 and k >= base_layers)
        contours = {}
        for index, k in enumerate(sorted(needed)):
            if cancel.is_set() or self._closed.is_set():
                return None
            Q, nrm, _length, _spacing = local_model.contour(k)
            Q = np.array(Q, dtype=np.float64, copy=True)
            nrm = np.array(nrm, dtype=np.float64, copy=True)
            if Q.ndim != 2 or Q.shape[1] != 2 or len(Q) < 3:
                raise ValueError("第 %d 层轮廓无效" % (k + 1))
            if nrm.shape != Q.shape or not np.isfinite(Q).all() or not np.isfinite(nrm).all():
                raise ValueError("第 %d 层含无效坐标或法线" % (k + 1))
            Q.setflags(write=False)
            nrm.setflags(write=False)
            contours[k] = (
                Q, nrm, float(local_model.layer_z(k)),
                float(local_model.print_z(k)), k < base_layers,
            )
            if index % 16 == 0:
                self._results.put(("status", token, cancel,
                                   "正在读取 STL 轮廓 %d/%d…" % (index + 1, len(needed))))
        return {
            "samples": samples, "contours": contours, "h": h,
            "n_layers": n_layers, "kind": kind, "height": float(local_model.height),
        }

    def _make_paths(self, base, params, cancel, continuous_wall=False):
        from .path_geometry import PreparedPath
        prepared = PreparedPath.from_contours(base["contours"], base["h"],
            base["height"], params, cancel=cancel)
        paths = []
        lower, upper = np.full(3, np.inf), np.full(3, -np.inf)
        point_count = 0
        for k in base["samples"]:
            if cancel.is_set() or self._closed.is_set():
                return None
            is_base = base["contours"][k][4] and not continuous_wall
            xyz = prepared.turn(k, spiral=(k > 0 and not is_base))
            # Match Writer's scalar 0.001 mm rounding, including half ties.
            xyz = np.fromiter((round(float(v), 3) for v in xyz.flat),
                dtype=np.float64, count=xyz.size).reshape(xyz.shape)
            lower = np.minimum(lower, xyz.min(axis=0))
            upper = np.maximum(upper, xyz.max(axis=0))
            paths.append((k, xyz))
            point_count += len(xyz)
        return paths, np.stack((lower, upper)), base["n_layers"], point_count

    def _worker(self):
        cached_base = None
        cached_token = None
        cached_error = ""
        while not self._closed.is_set():
            job = self._jobs.get()
            if job is None:
                break
            kind, token, model, params, model_cancel, params_cancel, continuous_wall = job
            if model_cancel.is_set():
                continue
            stage = "base" if kind == "model" else "params"
            try:
                if kind == "model":
                    cached_base = None
                    cached_token = None
                    cached_error = ""
                    cached_base = self._build_base(model, model_cancel, token)
                    cached_token = token
                    if cached_base is None:
                        continue
                    # Publish the actual STL contours first. Even expensive
                    # texture changes can then keep the base geometry visible.
                    plain = self._make_paths(cached_base, None, model_cancel, continuous_wall)
                    if plain is not None:
                        self._results.put(("base", token, model_cancel, plain))
                stage = "params"
                if params_cancel.is_set():
                    continue
                if cached_token != token or cached_base is None:
                    self._results.put(("error", token, params_cancel,
                                       cached_error or "模型轮廓尚不可用，请重新导入 STL"))
                    continue
                result = self._make_paths(cached_base, params, params_cancel, continuous_wall)
                if result is not None and not model_cancel.is_set():
                    self._results.put(("paths", token, params_cancel, result))
            except Exception as exc:
                if stage == "base":
                    cached_error = str(exc)
                event = model_cancel if stage == "base" else params_cancel
                self._results.put(("error", token, event, str(exc)))

    def _poll(self):
        self._poll_after = None
        if self._closed.is_set():
            return
        changed = False
        try:
            while True:
                kind, token, event, payload = self._results.get_nowait()
                if token != self._model_token or event.is_set():
                    continue
                changed = True
                if kind in ("base", "paths"):
                    self._paths, self._bounds, self._n_layers, self.point_count = payload
                    self.sample_count = len(self._paths)
                    self._center = self._bounds.mean(axis=0)
                    self._fit_signature = None
                    self._material_quick_until = time.monotonic()+.22
                    self._schedule_material_settle()
                    self.last_error = ""
                    if kind == "paths":
                        self.is_loading = False
                        self.status = ""
                    else:
                        self.status = "正在更新编织路径…"
                elif kind == "status":
                    self.status = payload
                elif kind == "error":
                    self.last_error = payload
                    self.status = "预览暂不可用：" + payload
                    self.is_loading = False
        except queue.Empty:
            pass
        try:
            while True:
                kind, request_id, event, signature, progress, payload = self._material_results.get_nowait()
                if (event.is_set() or self.render_mode != "material"
                        or self._material_family(signature) != self._material_family(self._material_scene_signature)
                        or request_id <= self._material_presented_id
                        or progress > self.progress+1e-9):
                    continue
                if kind == "image":
                    picture, self.render_stats = payload
                    self.rendered_progress = self.render_stats.get("progress", progress)
                    self.rendered_camera_signature = signature
                    self._material_photo = ImageTk.PhotoImage(picture, master=self.canvas)
                    if self._material_image_item is not None:
                        self.canvas.itemconfigure(self._material_image_item, image=self._material_photo)
                    self._material_presented_id = request_id
                    self.is_rendering = request_id != self._material_request_id
                    changed = True
                else:
                    self.is_rendering = False
                    self.last_error = "线材预览："+str(payload)
                    self._material_error = self.last_error
                    changed = True
        except queue.Empty:
            pass
        if changed:
            self._notify()
            self._schedule_draw()
        self._poll_after = self.after(12, self._poll)

    def _notify(self):
        if not self._closed.is_set():
            self.event_generate("<<PreviewUpdated>>", when="tail")

    def _schedule_draw(self):
        if not self._closed.is_set() and self._draw_after is None:
            self._draw_after = self.after(12, self._draw)

    def _schedule_material_settle(self):
        if self._material_settle_after is not None:
            self.after_cancel(self._material_settle_after)
        self._material_settle_after = self.after(240, self._material_settled)

    def _material_settled(self):
        self._material_settle_after = None
        self._schedule_draw()

    def _on_resize(self, _event):
        self._fit_signature = None
        self._schedule_draw()

    def _on_press(self, event):
        # Keep the first active gesture if another button is pressed mid-drag.
        if self._drag is not None:
            return "break"
        self.canvas.focus_set()
        self._drag = (event.x, event.y)
        self._drag_button = getattr(event, "num", 1)
        self._drag_mode = "pan" if (self._drag_button == 2 or
                                    getattr(event, "state", 0) & 0x0001) else "rotate"
        self.canvas.configure(cursor="fleur")
        return "break"

    def _on_drag(self, event):
        if self._drag is None:
            return
        old_x, old_y = self._drag
        dx, dy = event.x - old_x, event.y - old_y
        if self._drag_mode == "pan":
            self.pan += (dx, dy)
        else:
            self.view_name = "perspective"
            self._yaw += dx * 0.009
            self._elevation = float(np.clip(
                self._elevation + dy * 0.007,
                math.radians(5), math.radians(85),
            ))
            self._fit_signature = None
        self._drag = (event.x, event.y)
        self._schedule_draw()
        return "break"

    def _on_release(self, event):
        if self._drag is not None and getattr(event, "num", self._drag_button) != self._drag_button:
            return
        self._cancel_drag()

    def _cancel_drag(self, _event=None):
        """A lost focus/release ends the gesture; the next press starts fresh."""
        was_dragging = self._drag is not None
        self._drag = None
        self._drag_mode = None
        self._drag_button = None
        try:
            self.canvas.configure(cursor="hand2")
        except tk.TclError:
            pass
        if was_dragging:
            self._material_quick_until = time.monotonic()+.18
            self._schedule_material_settle()
            self._notify()
            self._schedule_draw()

    def _on_wheel(self, event):
        if getattr(event, "num", None) == 4:
            amount = 1.0
        elif getattr(event, "num", None) == 5:
            amount = -1.0
        else:
            amount = float(getattr(event, "delta", 0)) / 120.0
        if amount:
            self.zoom = float(np.clip(self.zoom * 1.12 ** amount, 0.25, 8.0))
            self._material_quick_until = time.monotonic()+.18
            self._schedule_material_settle()
            self._schedule_draw()
        return "break"

    def _on_destroy(self, event):
        if event.widget is self:
            self.close()

    def _camera(self, points):
        P = np.asarray(points, dtype=np.float64) - self._center
        if self.view_name == "top":
            return P[:, :2] * np.array([1.0, -1.0]), P[:, 2]
        if self.view_name == "front":
            return np.stack((P[:, 0], -P[:, 2]), axis=1), -P[:, 1]
        cy, sy = math.cos(self._yaw), math.sin(self._yaw)
        ce, se = math.cos(self._elevation), math.sin(self._elevation)
        u = P[:, 0] * cy - P[:, 1] * sy
        v = P[:, 0] * sy + P[:, 1] * cy
        depth = -v * ce + P[:, 2] * se
        radius = max(float(np.linalg.norm(self._bounds[1] - self._bounds[0])) / 2, 1.0)
        distance = radius * 6.0
        perspective = distance / np.maximum(distance - depth, distance * 0.35)
        projected = np.stack((u, -(v * se + P[:, 2] * ce)), axis=1)
        return projected * perspective[:, None], depth

    def _fit(self, width, height):
        signature = (width, height, self.view_name, self._yaw, self._elevation)
        if signature == self._fit_signature:
            return
        mn, mx = self._bounds
        corners = np.array([[x, y, z] for x in (mn[0], mx[0])
                            for y in (mn[1], mx[1]) for z in (mn[2], mx[2])])
        xy, _depth = self._camera(corners)
        low, high = xy.min(axis=0), xy.max(axis=0)
        span = np.maximum(high - low, 1.0)
        self._fit_scale = min(max(width - 80, 1) / span[0], max(height - 84, 1) / span[1]) * 0.87
        self._screen_origin = (low + high) / 2
        self._fit_signature = signature

    def _project(self, points, width, height):
        xy, depth = self._camera(points)
        xy = (xy - self._screen_origin) * (self._fit_scale * self.zoom)
        xy += np.array([width / 2, height / 2 + 4]) + self.pan
        return xy, depth

    @staticmethod
    def _grid_step(span):
        raw = max(span / 9.0, 0.01)
        unit = 10.0 ** math.floor(math.log10(raw))
        for multiple in (1, 2, 5, 10):
            if multiple * unit >= raw:
                return multiple * unit
        return 10 * unit

    def _draw_grid(self, width, height):
        mn, mx = self._bounds
        step = self._grid_step(max(mx[0] - mn[0], mx[1] - mn[1], 1.0))
        low = np.floor(mn[:2] / step) * step - step
        high = np.ceil(mx[:2] / step) * step + step
        z = mn[2]
        lines = []
        for x in np.arange(low[0], high[0] + step * 0.5, step):
            lines.append(np.array([[x, low[1], z], [x, high[1], z]]))
        for y in np.arange(low[1], high[1] + step * 0.5, step):
            lines.append(np.array([[low[0], y, z], [high[0], y, z]]))
        for line in lines:
            xy, _ = self._project(line, width, height)
            self.canvas.create_line(*xy.ravel().tolist(), fill=self.GRID_COLOR, width=1)

    def _draw(self):
        self._draw_after = None
        if self._closed.is_set():
            return
        canvas = self.canvas
        width, height = max(canvas.winfo_width(), 1), max(canvas.winfo_height(), 1)
        if not self._paths or self._bounds is None:
            canvas.delete("all")
            self._scene_signature = None
            if self._model is None:
                text = "拖入或导入 STL，查看模型与编织路径"
            elif self.last_error:
                text = "暂时无法绘制路径\n" + self.last_error
            else:
                text = "正在准备真实模型轮廓…"
            canvas.create_text(width / 2, height / 2, text=text,
                               fill=self.TEXT_COLOR, font=("Microsoft YaHei UI", 11),
                               width=max(120, width - 80), justify="center")
            return

        self._fit(width, height)
        if self.render_mode == "material":
            self._draw_material(width, height)
            return
        signature = (id(self._paths), width, height, self.view_name,
                     self._yaw, self._elevation, self.zoom, tuple(self.pan))
        if signature != self._scene_signature:
            # Projection and finished turns stay cached during playback.
            # A 490-turn model therefore does not re-project/recreate its
            # entire 200k-point drawing on every progress frame.
            canvas.delete("all")
            self._draw_grid(width, height)
            self._screen_paths = [self._project(path, width, height)[0]
                                  for _k, path in self._paths]
            self._line_ids = {}
            self._shown_layers = set()
            self._partial_item = canvas.create_line(0, 0, 0, 0,
                fill=self.PATH_COLOR, width=1.7, joinstyle=tk.ROUND,
                capstyle=tk.ROUND, state="hidden")
            self._tip_item = canvas.create_oval(0, 0, 0, 0,
                fill=self.PATH_COLOR, outline=self.BACKGROUND,
                width=1.5, state="hidden")
            self._message_item = canvas.create_text(18, 18, anchor="nw",
                fill=self.TEXT_COLOR, font=("Microsoft YaHei UI", 9),
                width=max(120, width - 36))
            self._scene_signature = signature

        position = self.progress * self._n_layers
        complete = min(int(math.floor(position + 1e-10)), self._n_layers)
        desired = set(range(complete))
        for k in self._shown_layers - desired:
            canvas.itemconfigure(self._line_ids[k], state="hidden")
        for k in sorted(desired - self._shown_layers):
            if k not in self._line_ids:
                self._line_ids[k] = canvas.create_line(
                    *self._screen_paths[k].ravel().tolist(),
                    fill=self.PATH_COLOR, width=1.1,
                    joinstyle=tk.ROUND, capstyle=tk.ROUND)
            else:
                canvas.itemconfigure(self._line_ids[k], state="normal")
        self._shown_layers = desired

        fraction = max(0.0, min(1.0, position - complete))
        last_point = None
        if complete < self._n_layers and fraction > 1e-10:
            visible = self._visible_path(self._paths[complete][1], fraction)
            xy, _depth = self._project(visible, width, height)
            canvas.coords(self._partial_item, *xy.ravel().tolist())
            canvas.itemconfigure(self._partial_item, state="normal")
            last_point = xy[-1]
        else:
            canvas.itemconfigure(self._partial_item, state="hidden")
            if complete and complete < self._n_layers:
                last_point = self._screen_paths[complete - 1][-1]
        if last_point is not None:
            x, y = last_point
            canvas.coords(self._tip_item, x - 3.5, y - 3.5, x + 3.5, y + 3.5)
            canvas.itemconfigure(self._tip_item, state="normal")
        else:
            canvas.itemconfigure(self._tip_item, state="hidden")
        canvas.itemconfigure(self._message_item, text=self.status)
        canvas.tag_raise(self._partial_item)
        canvas.tag_raise(self._tip_item)
        canvas.tag_raise(self._message_item)

    def _material_worker(self):
        gpu = None
        tried_gpu = False
        gpu_error = ""
        try:
            while not self._closed.is_set():
                job = self._material_jobs.get()
                if job is None:
                    return
                # Consume only the newest pending camera/progress request.
                try:
                    while True:
                        newer = self._material_jobs.get_nowait()
                        if newer is None:
                            return
                        job = newer
                except queue.Empty:
                    pass
                request_id, cancel, signature, paths, progress, camera, dimensions, size = job
                if cancel.is_set():
                    continue
                try:
                    if not tried_gpu:
                        tried_gpu = True
                        try:
                            from .gpu_render import GpuBeadRenderer
                            gpu = GpuBeadRenderer()
                        except Exception as exc:
                            gpu_error = str(exc)
                    if gpu is not None:
                        try:
                            result = gpu.render(paths, dimensions[0], dimensions[1], camera,
                                size=size, progress=progress, cancel=cancel)
                        except Exception as exc:
                            gpu_error = str(exc)
                            failed_gpu, gpu = gpu, None
                            try:
                                failed_gpu.close()
                            except Exception:
                                pass
                            result = render_beads(paths, dimensions[0], dimensions[1], camera,
                                size=size, progress=progress, cancel=cancel)
                    else:
                        result = render_beads(paths, dimensions[0], dimensions[1], camera,
                            size=size, progress=progress, cancel=cancel)
                    if result is None or cancel.is_set():
                        continue
                    picture, stats = result
                    if gpu is None:
                        stats.update(backend="软件兼容预览", gpu_error=gpu_error)
                    viewport = tuple(int(v) for v in camera["viewport"])
                    if picture.size != viewport:
                        quality = Image.Resampling.LANCZOS if picture.width >= viewport[0] else Image.Resampling.BILINEAR
                        picture = picture.resize(viewport, quality)
                    # Tk's per-frame upload of a sparse RGBA image can cost
                    # tens of milliseconds on Windows. Composite the fixed
                    # background/grid off the Tk thread, then upload opaque RGB.
                    compose_started=time.perf_counter()
                    picture=self._compose_material_frame(picture,camera)
                    stats['display_format']='RGB'
                    stats['compose_seconds']=time.perf_counter()-compose_started
                    if not cancel.is_set():
                        self._material_results.put(("image", request_id, cancel, signature,
                                                    progress, (picture, stats)))
                except Exception as exc:
                    self._material_results.put(("error", request_id, cancel, signature, progress, str(exc)))
        finally:
            if gpu is not None:
                try:
                    gpu.close()
                except Exception:
                    pass

    @classmethod
    def _compose_material_frame(cls,picture,camera):
        background=Image.new('RGB',picture.size,cls.BACKGROUND)
        grid=ImageDraw.Draw(background)
        mn,mx=np.asarray(camera['bounds'])
        step=cls._grid_step(max(mx[0]-mn[0],mx[1]-mn[1],1.))
        low=np.floor(mn[:2]/step)*step-step
        high=np.ceil(mx[:2]/step)*step+step
        segments=[]
        for x in np.arange(low[0],high[0]+step*.5,step):
            segments.append(((x,low[1],mn[2]),(x,high[1],mn[2])))
        for y in np.arange(low[1],high[1]+step*.5,step):
            segments.append(((low[0],y,mn[2]),(high[0],y,mn[2])))
        if segments:
            xy,_=project_points(np.asarray(segments).reshape(-1,3),camera)
            ratio=np.asarray(picture.size)/np.asarray(camera['viewport'])
            for line in (xy*ratio).reshape(-1,2,2):
                grid.line(tuple(line.ravel()),fill=cls.GRID_COLOR,width=1)
        background.paste(picture,(0,0),picture.getchannel('A'))
        return background

    @staticmethod
    def _material_family(signature):
        """Camera frames may lag; model, viewport and dimensions may not."""
        if signature is None:
            return None
        return signature[0], signature[1:3], signature[-2:]

    def _draw_material(self, width, height):
        canvas = self.canvas
        scene = (id(self._paths), width, height, self.view_name, self._yaw,
                 self._elevation, self.zoom, tuple(self.pan), self.material_line_width,
                 self.material_layer_height)
        if scene != self._material_scene_signature:
            previous_scene = self._material_scene_signature
            previous_photo = self._material_photo
            previous_request = self._material_request_signature
            same_family = self._material_family(previous_scene) == self._material_family(scene)
            # Let an in-flight interactive camera frame finish, then consume
            # the newest queued camera. Cancelling every mouse event starves
            # software rendering during continuous rotation. Full-resolution
            # work and changed model/dimensions are still cancelled immediately.
            if not same_family or previous_request is None or not previous_request[2]:
                self._material_cancel.set()
                self._material_cancel = threading.Event()
            self._material_request_signature = None
            self._material_error = ""
            self._material_scene_signature = scene
            self._scene_signature = None
            canvas.delete("all")
            self._draw_grid(width, height)
            self._material_image_item = canvas.create_image(0, 0, anchor="nw")
            if (previous_scene is not None and previous_scene[0] == scene[0]
                    and previous_scene[-2:] == scene[-2:] and previous_photo is not None):
                # Keep the last camera frame while a new view is being rendered.
                canvas.itemconfigure(self._material_image_item, image=previous_photo)
            else:
                previous_photo = None
            self._message_item = canvas.create_text(18, 18, anchor="nw",
                fill=self.TEXT_COLOR, font=("Microsoft YaHei UI", 9),
                width=max(120, width-36))
            self._tip_item = canvas.create_oval(0, 0, 0, 0, fill=self.PATH_COLOR,
                outline=self.BACKGROUND, width=1.5, state="hidden")
            # Never display the previous parameter/model image as current geometry.
            self._material_photo = previous_photo
        interactive = self._drag is not None or time.monotonic() < self._material_quick_until
        request = (scene, self.progress, interactive)
        if request != self._material_request_signature:
            previous = self._material_request_signature
            if previous is not None and (self.progress < previous[1]-1e-9
                    or (interactive and not previous[2])):
                self._material_cancel.set()
                self._material_cancel = threading.Event()
            self._material_request_signature = request
            self._material_request_id += 1
            self.is_rendering = True
            # GPU camera frames reuse every strand, at useful display resolution.
            # Keep the old low-resolution path only for explicit software fallback.
            software = self.render_stats.get("backend") == "软件兼容预览"
            limit = (280 if interactive else 1400) if software else (1280 if interactive else 1600)
            factor = (.6 if interactive else 1.45) if software else (1.0 if interactive else 1.25)
            scale = min(factor, limit/max(width, height))
            render_size = (max(1, round(width*scale)), max(1, round(height*scale)))
            camera = {"view_name": self.view_name, "yaw": self._yaw,
                "elevation": self._elevation, "center": self._center.copy(),
                "bounds": self._bounds.copy(), "scale": self._fit_scale*self.zoom,
                "origin": self._screen_origin.copy(), "viewport": (width, height),
                "pan": self.pan.copy()}
            self._material_jobs.put((self._material_request_id, self._material_cancel,
                scene, self._paths, self.progress, camera,
                (self.material_line_width, self.material_layer_height), render_size))
        message = self.status
        if not message and self._material_error:
            message = self._material_error
        if not message and self.is_rendering:
            message = "正在更新线材体积…"
        if not message:
            backend = self.render_stats.get("backend", "正在初始化显卡")
            message = "线材体积 · %s · 线宽 %.2f mm · 圈高 %.2f mm" % (
                backend, self.material_line_width, self.material_layer_height)
            if backend == "软件兼容预览":
                message += "\n显卡加速不可用，当前兼容显示较慢；可切换细线路径。"
        canvas.itemconfigure(self._message_item, text=message)
        position = self.progress*self._n_layers
        if 0 < position < self._n_layers:
            index = min(int(position), len(self._paths)-1)
            fraction = position-index
            path = self._paths[index][1]
            tip = self._visible_path(path, fraction)[-1]
            xy, _ = self._project(tip[None, :], width, height)
            x, y = xy[0]
            canvas.coords(self._tip_item, x-3.5, y-3.5, x+3.5, y+3.5)
            canvas.itemconfigure(self._tip_item, state="normal")
        else:
            canvas.itemconfigure(self._tip_item, state="hidden")
        canvas.tag_raise(self._tip_item)
        canvas.tag_raise(self._message_item)

    @staticmethod
    def _visible_path(path, fraction):
        """Return a real XYZ prefix, interpolating only the current segment."""
        fraction = max(0.0, min(1.0, float(fraction)))
        if fraction >= 1.0:
            return path
        position = fraction * (len(path) - 1)
        index = int(position)
        tip = path[index] + (path[min(index + 1, len(path) - 1)] - path[index]) * (position - index)
        return np.vstack((path[:index + 1], tip))
