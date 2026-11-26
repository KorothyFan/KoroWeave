"""Offline, antialiased G-code timelapses with a camera shared by the viewer."""
from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import numpy as np
from .animation_sizes import validate_dimensions


class AnimationCancelled(Exception):
    pass


def _cancelled(cancel):
    return bool(cancel and (cancel() if callable(cancel) else cancel.is_set()))


def find_ffmpeg_exe() -> str | None:
    """Locate an optional FFmpeg binary without bundling GPL binaries in frozen builds."""
    for env_name in ('VASE_FFMPEG_EXE', 'IMAGEIO_FFMPEG_EXE'):
        configured = os.environ.get(env_name, '').strip()
        if configured and Path(configured).is_file():
            return str(Path(configured))
    exe_name = 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'
    candidates = []
    if getattr(sys, 'frozen', False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend((exe_dir / exe_name, exe_dir.parent / exe_name))
    source_root = Path(__file__).resolve().parents[1]
    candidates.extend((source_root / exe_name, source_root.parent / exe_name))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    which = shutil.which('ffmpeg')
    if which and Path(which).is_file():
        return which
    if not getattr(sys, 'frozen', False):
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and Path(exe).is_file():
                return str(Path(exe))
        except (ImportError, RuntimeError, OSError):
            pass
    return None


class _FfmpegPipeWriter:
    """Stream raw RGB24 frames to an external FFmpeg executable."""

    def __init__(self, ffmpeg_exe: str, output_path: Path, width: int, height: int, fps: float, crf: int):
        cmd = [
            ffmpeg_exe, '-y',
            '-f', 'rawvideo', '-vcodec', 'rawvideo',
            '-s', f'{width}x{height}', '-pix_fmt', 'rgb24',
            '-r', f'{fps:.6f}', '-i', '-',
            '-an', '-vcodec', 'libx264', '-pix_fmt', 'yuv420p',
            '-crf', str(crf), '-preset', 'medium', '-movflags', '+faststart',
            '-v', 'error', str(output_path),
        ]
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        self._closed = False

    def _read_stderr(self) -> str:
        if self._proc.stderr is None:
            return ''
        try:
            return self._proc.stderr.read().decode('utf-8', errors='replace').strip()
        except OSError:
            return ''

    def send(self, frame_bytes: bytes) -> None:
        if self._closed or self._proc.stdin is None:
            raise RuntimeError('FFmpeg 写入通道已关闭。')
        try:
            self._proc.stdin.write(frame_bytes)
        except (BrokenPipeError, OSError) as exc:
            detail = self._read_stderr() or str(exc)
            raise RuntimeError('FFmpeg 写入视频帧失败：' + detail) from exc

    def close(self, abort: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if self._proc.stdin is not None:
            try:
                self._proc.stdin.close()
            except OSError:
                pass
        if abort:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait()
            if self._proc.stderr is not None:
                try:
                    self._proc.stderr.close()
                except OSError:
                    pass
            return
        stderr_text = self._read_stderr()
        if self._proc.stderr is not None:
            try:
                self._proc.stderr.close()
            except OSError:
                pass
        returncode = self._proc.wait()
        if returncode != 0:
            raise RuntimeError('FFmpeg 导出 MP4 失败：' + (stderr_text or f'退出码 {returncode}'))


def available_formats():
    try:
        from PIL import Image
    except ImportError:
        return []
    formats = ['gif']
    if find_ffmpeg_exe() is not None:
        formats.append('mp4')
    return formats


def _font(size):
    from PIL import ImageFont
    for path in ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/arial.ttf'):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _fit_text(draw, text, font, width):
    """Fit actual rendered glyph widths, including Chinese model filenames."""
    if draw.textlength(text, font=font) <= width:
        return text
    suffix = '…'
    lo, hi = 0, len(text)
    while lo < hi:
        middle = (lo + hi + 1) // 2
        if draw.textlength(text[:middle] + suffix, font=font) <= width:
            lo = middle
        else:
            hi = middle - 1
    return text[:lo] + suffix


def _camera(points, center, bounds, view, yaw, elevation):
    """Camera coordinates, with angles in radians (legacy helper)."""
    points = np.asarray(points, dtype=float) - center
    if view == 'top':
        return points[:, :2] * np.array([1., -1.])
    if view == 'front':
        return np.stack((points[:, 0], -points[:, 2]), axis=1)
    cy, sy = math.cos(yaw), math.sin(yaw)
    ce, se = math.cos(elevation), math.sin(elevation)
    u = points[:, 0] * cy - points[:, 1] * sy
    v = points[:, 0] * sy + points[:, 1] * cy
    depth = -v * ce + points[:, 2] * se
    distance = max(float(np.linalg.norm(bounds[1] - bounds[0])) / 2., 1.) * 6.
    perspective = distance / np.maximum(distance - depth, .35 * distance)
    return np.stack((u, -(v * se + points[:, 2] * ce)), axis=1) * perspective[:, None]


def camera_at(fraction, *, view='perspective', yaw=-32., elevation=24., zoom=1.,
              pan=(0., 0.), motion='fixed', orbit_degrees=60., push_percent=12.,
              rise_enabled=False, rise_percent=20.):
    """Smooth camera timeline; pan is a viewport fraction.

    A positive camera rise moves the image down. Rise is centered on the saved
    composition, from -half to +half its percentage of canvas height.
    """
    if type(rise_enabled) is not bool:
        raise ValueError('镜头上移开关应为布尔值。')
    t = max(0., min(1., float(fraction)))
    t = t * t * (3. - 2. * t)
    moving_pan = tuple(float(x) for x in pan)
    if rise_enabled:
        moving_pan = (moving_pan[0], moving_pan[1] + float(rise_percent) * .01 * (t - .5))
    return dict(view=view, yaw=float(yaw) + (float(orbit_degrees) * t if motion == 'orbit' else 0.),
                elevation=float(elevation),
                zoom=float(zoom) * (1. + float(push_percent) * .01 * t if motion == 'push' else 1.),
                pan=moving_pan, fit_yaw=float(yaw), fit_elevation=float(elevation))


def project_points(points, bounds, width, height, *, view='perspective', yaw=-32.,
                   elevation=24., zoom=1., pan=(0., 0.), fit_yaw=None, fit_elevation=None):
    """Shared framing for playback, camera preview and output. Angles in degrees.

    A timeline holds fit angles at frame zero, preventing resize/recenter pumping.
    Screen pan and margins scale with the output resolution.
    """
    bounds = np.asarray(bounds, dtype=float)
    center = bounds.mean(axis=0)
    yaw_r, elev_r = math.radians(yaw), math.radians(elevation)
    fit_yaw_r = yaw_r if fit_yaw is None else math.radians(fit_yaw)
    fit_elev_r = elev_r if fit_elevation is None else math.radians(fit_elevation)
    corners = np.array([[x, y, z] for x in bounds[:, 0]
                        for y in bounds[:, 1] for z in bounds[:, 2]])
    fitted = _camera(corners, center, bounds, view, fit_yaw_r, fit_elev_r)
    low, high = fitted.min(axis=0), fitted.max(axis=0)
    span = np.maximum(high - low, 1.)
    scale = min(width * .90 / span[0], height * .82 / span[1]) * .9 * zoom
    xy = _camera(points, center, bounds, view, yaw_r, elev_r)
    return ((xy - (low + high) / 2.) * scale
            + np.array([width * (.5 + pan[0]), height * (.5 + pan[1])]))


def _geometry(data, indices, show_travel, cancel=None):
    """Actual segments and bounded polylines; unknown gaps are never bridged."""
    count = len(indices)
    starts, ends = np.full((count, 3), np.nan), np.full((count, 3), np.nan)
    depositing = np.zeros(count, dtype=bool)
    chunks, xyz, cursors = [], [], []
    active = None

    def flush():
        nonlocal active
        if cursors:
            chunks.append((np.asarray(cursors, dtype=np.int64), np.asarray(xyz, dtype=float), active))
        xyz.clear()
        cursors.clear()
        active = None

    for number, index in enumerate(indices):
        if number % 2048 == 0 and _cancelled(cancel):
            raise AnimationCancelled('已取消导出动画')
        event = data.events[index]
        if (event.start is None or event.end is None
                or event.kind not in ('extrude', 'travel', 'retract')):
            if event.kind in ('unknown', 'skipped', 'prime', 'retract') or event.end is None:
                flush()
            continue
        start, end = np.asarray(event.start, dtype=float), np.asarray(event.end, dtype=float)
        if not (np.isfinite(start).all() and np.isfinite(end).all()):
            flush()
            continue
        if np.linalg.norm(end - start) <= 1e-10:
            if event.kind == 'retract':
                flush()
            continue
        extruding = event.kind == 'extrude'
        if not extruding and not show_travel:
            flush()
            continue
        starts[number], ends[number], depositing[number] = start, end, extruding
        if (not cursors or active != extruding or len(cursors) >= 256
                or not np.array_equal(xyz[-1], start)):
            flush()
            active = extruding
            xyz.append(start)
        xyz.append(end)
        cursors.append(number + 1)
    flush()
    valid = np.isfinite(starts).all(axis=1) & np.isfinite(ends).all(axis=1)
    if not valid.any():
        raise ValueError('当前范围没有可绘制的已知路径，请更换文件或显示范围。')
    points = np.concatenate((starts[valid], ends[valid]))
    bounds = np.stack((points.min(axis=0), points.max(axis=0)))
    return starts, ends, depositing, valid, chunks, bounds


def _prepare(data, indices, width, height, view, yaw, elevation, show_travel):
    """Compatibility helper; input angles remain radians."""
    starts, ends, depositing, valid, _chunks, bounds = _geometry(data, indices, show_travel)
    ps, pe = np.full((len(indices), 2), np.nan), np.full((len(indices), 2), np.nan)
    options = dict(view=view, yaw=math.degrees(yaw), elevation=math.degrees(elevation))
    ps[valid] = project_points(starts[valid], bounds, width, height, **options)
    pe[valid] = project_points(ends[valid], bounds, width, height, **options)
    return ps, pe, depositing, valid


def export_animation(data, output_path, *, event_indices=None,
                     extrusion_color='#287c71', travel_color='#b59668',
                     width=1920, height=1080, duration_s=12, fps=30,
                     view='perspective', yaw=-32., elevation=24., zoom=1., pan=(0., 0.),
                     camera_bounds=None, motion='fixed', orbit_degrees=60., push_percent=12.,
                     rise_enabled=False, rise_percent=20.,
                     crf=16, antialias=2, show_travel=True, cancel=None, progress=None):
    """Save antialiased real path progress with bounded MP4 frame memory.

    Fixed views accumulate completed segments once. Moving views batch project
    and draw adjacent polylines, rather than Python calls for every segment.
    Cancellation preserves an old destination; replacement is atomic.
    """
    from PIL import Image, ImageColor, ImageDraw

    path = Path(output_path)
    extension = path.suffix.lower().lstrip('.')
    if extension not in ('gif', 'mp4'):
        raise ValueError('动画格式请选择 GIF 或 MP4。')
    ffmpeg_exe = None
    if extension == 'mp4':
        ffmpeg_exe = find_ffmpeg_exe()
        if ffmpeg_exe is None:
            raise ValueError('当前未检测到本机 FFmpeg，无法导出 MP4。请将 ffmpeg.exe 放入程序目录、加入系统 PATH，或设置 VASE_FFMPEG_EXE 环境变量；也可以改选 GIF 导出。')
    if extension not in available_formats():
        raise ValueError('当前环境缺少所选动画格式的导出依赖。')
    width, height = validate_dimensions(width, height, extension)
    duration_s, fps = float(duration_s), float(fps)
    if not (math.isfinite(duration_s) and 1 <= duration_s <= 60 and math.isfinite(fps) and 1 <= fps <= 30):
        raise ValueError('时长应为 1～60 秒，帧率应为 1～30。')
    frames_count = max(2, int(round(duration_s * fps)))
    if frames_count > 1800 or (extension == 'gif' and width * height * frames_count > 240_000_000):
        raise ValueError('GIF 的尺寸、帧率和时长过大，请降低其中一项或改用 MP4。')
    if view not in ('perspective', 'top', 'front') or motion not in ('fixed', 'orbit', 'push'):
        raise ValueError('未知动画视角或运镜方式。')
    if type(rise_enabled) is not bool:
        raise ValueError('镜头上移开关应为布尔值。')
    yaw, elevation, zoom = float(yaw), float(elevation), float(zoom)
    orbit_degrees, push_percent, rise_percent = float(orbit_degrees), float(push_percent), float(rise_percent)
    pan = np.asarray(pan, dtype=float)
    if (pan.shape != (2,) or not np.isfinite(pan).all()
            or not all(math.isfinite(v) for v in (yaw, elevation, zoom, orbit_degrees, push_percent, rise_percent))):
        raise ValueError('动画镜头参数必须是有限数值。')
    if not .25 <= zoom <= 8 or not 5 <= elevation <= 85 or np.any(np.abs(pan) > 4):
        raise ValueError('缩放应为 0.25～8，俯仰应为 5～85°，平移不能超过四个画面。')
    if not -360 <= orbit_degrees <= 360 or not -50 <= push_percent <= 50:
        raise ValueError('环绕角度应为 -360～360°，推进量应为 -50～50%。')
    if not -100 <= rise_percent <= 100:
        raise ValueError('升降幅度应为画面高度的 -100～100%；正数向上运镜，负数向下运镜。')
    if motion == 'orbit' and view != 'perspective':
        raise ValueError('环绕运镜需要选择透视视角。')
    if type(crf) is not int or not 10 <= crf <= 28 or type(antialias) is not int or antialias not in (1, 2):
        raise ValueError('编码质量或抗锯齿设置无效。')
    extrusion_rgb, travel_rgb = ImageColor.getrgb(extrusion_color), ImageColor.getrgb(travel_color)
    if len(extrusion_rgb) != 3 or len(travel_rgb) != 3:
        raise ValueError('线条颜色应为不含透明度的 RGB 颜色。')
    if _cancelled(cancel):
        raise AnimationCancelled('已取消导出动画')
    indices = list(range(len(data.events))) if event_indices is None else list(event_indices)
    if not indices or any(type(i) is not int or not 0 <= i < len(data.events) for i in indices):
        raise ValueError('当前没有可导出的回放指令。')
    if any(a >= b for a, b in zip(indices, indices[1:])):
        raise ValueError('回放指令范围必须保持原文件顺序。')
    sx, ex, depositing, valid, chunks, bounds = _geometry(data, indices, show_travel, cancel)
    if camera_bounds is not None:
        bounds = np.asarray(camera_bounds, dtype=float)
        if bounds.shape != (2, 3) or not np.isfinite(bounds).all() or np.any(bounds[1] < bounds[0]):
            raise ValueError('动画镜头范围无效。')
    rw, rh = width * antialias, height * antialias
    base_options = dict(view=view, yaw=yaw, elevation=elevation, zoom=zoom, pan=tuple(pan),
                        motion=motion, orbit_degrees=orbit_degrees, push_percent=push_percent,
                        rise_enabled=rise_enabled, rise_percent=rise_percent)
    starts, ends = np.full((len(indices), 2), np.nan), np.full((len(indices), 2), np.nan)
    first_camera = camera_at(0., **base_options)
    fixed_camera = motion == 'fixed' and not rise_enabled
    if fixed_camera:
        starts[valid] = project_points(sx[valid], bounds, rw, rh, **first_camera)
        ends[valid] = project_points(ex[valid], bounds, rw, rh, **first_camera)
    flat = np.concatenate([chunk[1] for chunk in chunks])
    offsets = np.cumsum([0] + [len(chunk[1]) for chunk in chunks])
    background, ink, grid = '#f1f3ef', '#24342e', '#dce2db'
    canvas = Image.new('RGB', (rw, rh), background)
    pen = ImageDraw.Draw(canvas)
    short_side = min(width, height)
    font, small = _font(max(14, short_side // 70)), _font(max(12, short_side // 95))
    name = Path(data.path).name
    gif_frames, writer, temp_path = [], None, None
    completed = 0
    line_width = max(1, int(round(short_side / 1200. * antialias)))
    palette_image = Image.new('P', (1, 1))
    exact = [ImageColor.getrgb(c) for c in (background, ink, grid, '#ffffff')] + [extrusion_rgb, travel_rgb]
    cube = [(r, g, b) for r in range(0, 256, 51) for g in range(0, 256, 51) for b in range(0, 256, 51)]
    palette = [channel for color in (exact + cube)[:256] for channel in color]
    palette_image.putpalette(palette + [0] * (768 - len(palette)))

    def draw_one(draw, number, fraction=1.):
        if not valid[number]:
            return None
        start, end = starts[number], ends[number]
        end = start + (end - start) * fraction
        color = extrusion_rgb if depositing[number] else travel_rgb
        draw.line((tuple(start), tuple(end)), fill=color, width=line_width)
        return end, color

    try:
        fd, temp_name = tempfile.mkstemp(prefix='.vase-animation-', suffix='.' + extension, dir=str(path.parent))
        os.close(fd)
        temp_path = Path(temp_name)
        if extension == 'mp4':
            writer = _FfmpegPipeWriter(ffmpeg_exe, temp_path, width, height, frames_count / duration_s, crf)
        for frame_number in range(frames_count):
            if _cancelled(cancel):
                raise AnimationCancelled('已取消导出动画')
            fraction = frame_number / (frames_count - 1)
            position = fraction * len(indices)
            full = min(len(indices), int(position))
            if fixed_camera:
                while completed < full:
                    if completed % 2048 == 0 and _cancelled(cancel):
                        raise AnimationCancelled('已取消导出动画')
                    draw_one(pen, completed)
                    completed += 1
                frame = canvas.copy()
                draw = ImageDraw.Draw(frame)
            else:
                frame = Image.new('RGB', (rw, rh), background)
                draw = ImageDraw.Draw(frame)
                camera = camera_at(fraction, **base_options)
                projected = project_points(flat, bounds, rw, rh, **camera)
                for chunk_number, (cursors, _xyz, extruding) in enumerate(chunks):
                    if chunk_number % 128 == 0 and _cancelled(cancel):
                        raise AnimationCancelled('已取消导出动画')
                    count = int(np.searchsorted(cursors, full, side='right'))
                    if count:
                        xy = projected[offsets[chunk_number]:offsets[chunk_number] + count + 1]
                        draw.line(xy.ravel().tolist(), fill=extrusion_rgb if extruding else travel_rgb,
                                  width=line_width, joint='curve')
                    if cursors[-1] > full:
                        break
                for current in (full, full - 1):
                    if 0 <= current < len(indices) and valid[current]:
                        starts[current] = project_points(sx[current:current + 1], bounds, rw, rh, **camera)[0]
                        ends[current] = project_points(ex[current:current + 1], bounds, rw, rh, **camera)[0]
            tip = None
            if full < len(indices) and position > full:
                tip = draw_one(draw, full, position - full)
            elif full > 0 and valid[full - 1]:
                tip = (ends[full - 1], extrusion_rgb if depositing[full - 1] else travel_rgb)
            if tip is not None:
                (x, y), color = tip
                radius = max(3, short_side / 360.) * antialias
                draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                             fill=color, outline='#ffffff', width=antialias)
            if antialias > 1:
                output_frame = frame.resize((width, height), Image.Resampling.LANCZOS)
                frame.close()
            else:
                output_frame = frame
            overlay = ImageDraw.Draw(output_frame)
            pad = max(16, short_side // 60)
            title = _fit_text(overlay, 'G-code  /  PATH TIMELAPSE', font, width - 2 * pad)
            overlay.text((pad, pad * .6), title, font=font, fill=ink)
            display_name = _fit_text(overlay, name, small, width - 2 * pad)
            overlay.text((pad, height - pad - small.size), display_name, font=small, fill=ink)
            index = indices[min(max(full - 1, 0), len(indices) - 1)]
            caption = '%3d%%  /  line %d' % (round(fraction * 100), data.events[index].line_number)
            caption = _fit_text(overlay, caption, small, width - 2 * pad)
            title_width = overlay.textlength(title, font=font)
            caption_width = overlay.textlength(caption, font=small)
            if title_width + caption_width + pad <= width - 2 * pad:
                caption_xy = (width - pad - caption_width, pad * .8)
            else:
                # Narrow/portrait canvases reserve a separate progress row.
                title_box = overlay.textbbox((0, pad * .6), title, font=font)
                caption_xy = (pad, title_box[3] + max(4, pad * .25))
            overlay.text(caption_xy, caption, font=small, fill=ink)
            if extension == 'gif':
                gif_frames.append(output_frame.quantize(palette=palette_image, dither=Image.Dither.NONE))
            else:
                writer.send(output_frame.tobytes())
            output_frame.close()
            if progress:
                progress((frame_number + 1) / frames_count)
        if writer is not None:
            writer.close(abort=False)
            writer = None
        if _cancelled(cancel):
            raise AnimationCancelled('已取消导出动画')
        if extension == 'gif':
            total_cs = int(round(duration_s * 100))
            durations = [10 * (round((i + 1) * total_cs / frames_count)
                              - round(i * total_cs / frames_count)) for i in range(frames_count)]
            gif_frames[0].save(temp_path, save_all=True, append_images=gif_frames[1:],
                               duration=durations, loop=0, disposal=1, optimize=False)
        if _cancelled(cancel):
            raise AnimationCancelled('已取消导出动画')
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if writer is not None:
            writer.close(abort=True)
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()
        for frame in gif_frames:
            frame.close()
        palette_image.close()
        canvas.close()
    return {'path': str(path), 'format': extension, 'width': width, 'height': height,
            'duration_s': duration_s, 'fps': frames_count / duration_s, 'frames': frames_count,
            'events': len(indices), 'drawn_segments': int(valid.sum()),
            'extrusion_color': extrusion_color, 'travel_color': travel_color,
            'camera_start': first_camera, 'camera_end': camera_at(1., **base_options),
            'motion': motion, 'antialias': antialias, 'crf': crf if extension == 'mp4' else None,
            'rise_enabled': rise_enabled, 'rise_percent': rise_percent if rise_enabled else 0.,
            'codec': 'h264' if extension == 'mp4' else 'gif',
            'scope': 'Known G-code path progress, not physical printing time or heat/collision simulation.'}
