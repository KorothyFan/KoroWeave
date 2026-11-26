"""Depth-tested rendering of the prescribed deposited strand dimensions.

Each XYZ move sweeps a flattened elliptical cross-section: its horizontal
diameter is the line width and its vertical diameter is the layer height.
The nozzle coordinate denotes the top of that strand.  Pixel rays intersect
the finite swept solid, rather than a screen-width line or transparent mesh.
This is geometric preview, not a thermal/material or sag simulation.

The implementation is original and uses NumPy/Pillow only.  No Bambu Studio
source is copied.  Width, height and opaque depth testing follow the same
general volume-preview principles used by desktop slicers.
"""
from __future__ import annotations

import math
import time

import numpy as np
from PIL import Image


def camera_axes(camera):
    view = camera.get('view_name', 'perspective')
    if view == 'top':
        return np.array((1., 0., 0.)), np.array((0., 1., 0.)), np.array((0., 0., 1.))
    if view == 'front':
        return np.array((1., 0., 0.)), np.array((0., 0., 1.)), np.array((0., -1., 0.))
    cy, sy = math.cos(camera['yaw']), math.sin(camera['yaw'])
    ce, se = math.cos(camera['elevation']), math.sin(camera['elevation'])
    return (np.array((cy, -sy, 0.)), np.array((sy*se, cy*se, ce)),
            np.array((-sy*ce, -cy*ce, se)))


def _camera_values(camera):
    center = np.asarray(camera['center'], dtype=float)
    bounds = np.asarray(camera['bounds'], dtype=float)
    distance = max(float(np.linalg.norm(bounds[1]-bounds[0])) / 2., 1.) * 6.
    scale = float(camera['scale'])
    origin = np.asarray(camera.get('origin', (0., 0.)), dtype=float)
    viewport = np.asarray(camera['viewport'], dtype=float)
    offset = viewport/2. + (0., 4.) + np.asarray(camera.get('pan', (0., 0.)), dtype=float)
    return center, distance, scale, origin, viewport, offset


def project_points(points, camera):
    """Use the workbench camera exactly; returned coordinates are viewport px."""
    u, up, eye = camera_axes(camera)
    center, distance, scale, origin, _viewport, offset = _camera_values(camera)
    relative = np.asarray(points, dtype=float)-center
    # Explicit 3-component products avoid repeatedly starting BLAS worker pools
    # for these small camera vectors on Windows NumPy installations.
    xy = np.stack((np.einsum('ij,j->i', relative, u),
                   -np.einsum('ij,j->i', relative, up)), axis=-1)
    depth = np.einsum('ij,j->i', relative, eye)
    if camera.get('view_name', 'perspective') == 'perspective':
        xy *= (distance / np.maximum(distance-depth, distance*.35))[..., None]
    return (xy-origin)*scale+offset, depth


def _visible_segments(paths, progress):
    if not paths:
        return np.empty((0, 3)), np.empty((0, 3)), 0
    position = min(max(float(progress), 0.), 1.) * len(paths)
    complete = min(int(math.floor(position+1e-10)), len(paths))
    arrays = [np.asarray(path, dtype=float) for _k, path in paths[:complete]]
    fraction = position-complete
    if complete < len(paths) and fraction > 1e-10:
        path = np.asarray(paths[complete][1], dtype=float)
        current = fraction*(len(path)-1)
        index = int(current)
        tip = path[index]+(path[min(index+1, len(path)-1)]-path[index])*(current-index)
        arrays.append(np.vstack((path[:index+1], tip)))
    arrays = [path for path in arrays if len(path) >= 2]
    if not arrays:
        return np.empty((0, 3)), np.empty((0, 3)), 0
    starts = np.concatenate([path[:-1] for path in arrays])
    ends = np.concatenate([path[1:] for path in arrays])
    valid = (np.isfinite(starts).all(axis=1) & np.isfinite(ends).all(axis=1)
             & (np.linalg.norm(ends[:, :2]-starts[:, :2], axis=1) > 1e-8))
    return starts[valid], ends[valid], len(arrays)


def render_beads(paths, line_width, layer_height, camera, size=None, *,
                 progress=1., color=(40, 124, 113), cancel=None, max_fragments=180000):
    """Return (transparent RGBA image, stats), or None when cancelled.

    Every visible turn/segment participates.  Reducing image resolution changes
    pixel sampling only; no layers are removed to make the wall look porous.
    All numerical work can run on a background thread; this function uses no Tk.
    """
    started = time.perf_counter()
    width_mm, height_mm = float(line_width), float(layer_height)
    if not (math.isfinite(width_mm) and math.isfinite(height_mm)
            and width_mm > 0 and height_mm > 0):
        raise ValueError('预览线宽与圈高必须是正有限数值')
    if cancel is not None and cancel.is_set():
        return None
    viewport = np.asarray(camera['viewport'], dtype=float)
    size = tuple(int(v) for v in (size if size is not None else viewport))
    if len(size) != 2 or min(size) < 1 or max(size) > 8192:
        raise ValueError('预览图像尺寸超出范围')
    image_w, image_h = size
    rgba = np.zeros((image_h, image_w, 4), dtype=np.uint8)
    depth_buffer = np.full(image_h*image_w, np.inf, dtype=np.float64)
    start, end, visible_turns = _visible_segments(paths, progress)
    total_segments = len(start)
    stats = {'turns': visible_turns, 'segments': total_segments, 'line_width_mm': width_mm,
             'layer_height_mm': height_mm, 'depth_tested': True, 'dropped_turns': 0,
             'cross_section': 'flattened ellipse', 'render_size': size,
             'progress': min(max(float(progress), 0.), 1.)}
    if not len(start):
        stats['seconds'] = time.perf_counter()-started
        return Image.fromarray(rgba, 'RGBA'), stats

    # G-code Z is the nozzle/deposition top, rather than strand centre.
    start = start.copy(); end = end.copy()
    start[:, 2] -= height_mm/2.; end[:, 2] -= height_mm/2.
    delta = end-start
    length = np.linalg.norm(delta[:, :2], axis=1)
    tangent = delta[:, :2]/length[:, None]
    normal = np.stack((-tangent[:, 1], tangent[:, 0]), axis=1)
    slope = delta[:, 2]/length
    # Round sharp polyline joins in world space.  Flat per-segment end caps
    # otherwise leave artificial wedges at triangular-wave peaks/valleys.
    connected = np.linalg.norm(start-np.roll(end, 1, axis=0), axis=1) < 1e-6
    turning = np.einsum('ij,ij->i', tangent, np.roll(tangent, 1, axis=0)) < math.cos(.07)
    join_start = ~connected | turning
    join_start[0] = True
    end_open = ~np.roll(connected, -1)
    end_open[-1] = True
    joint_centers = np.concatenate((start[join_start], end[end_open]))
    solid_sphere = np.concatenate((np.zeros(len(start), dtype=bool), np.ones(len(joint_centers), dtype=bool)))
    stats['round_joints'] = len(joint_centers)
    if len(joint_centers):
        start = np.vstack((start, joint_centers))
        end = np.vstack((end, joint_centers))
        length = np.concatenate((length, np.ones(len(joint_centers))))
        tangent = np.vstack((tangent, np.tile((1., 0.), (len(joint_centers), 1))))
        normal = np.vstack((normal, np.tile((0., 1.), (len(joint_centers), 1))))
        slope = np.concatenate((slope, np.zeros(len(joint_centers))))
    half_w, half_h = width_mm/2., height_mm/2.
    ratio = np.array(size, dtype=float)/viewport
    # The rectangle around each cross-section conservatively bounds the ellipse.
    low = np.full((len(start), 2), np.inf)
    high = np.full((len(start), 2), -np.inf)
    for point in (start, end):
        for side in (-1., 1.):
            for vertical in (-1., 1.):
                corner = point.copy()
                corner[:, :2] += normal*(half_w*side)
                corner[:, 2] += half_h*vertical
                xy, _ = project_points(corner, camera)
                xy *= ratio
                low = np.minimum(low, xy); high = np.maximum(high, xy)
    if solid_sphere.any():
        sphere_ids = np.flatnonzero(solid_sphere)
        centers = start[sphere_ids]
        for sx in (-1., 1.):
            for sy in (-1., 1.):
                for sz in (-1., 1.):
                    corner = centers+(half_w*sx, half_w*sy, half_h*sz)
                    xy, _ = project_points(corner, camera)
                    xy *= ratio
                    low[sphere_ids] = np.minimum(low[sphere_ids], xy)
                    high[sphere_ids] = np.maximum(high[sphere_ids], xy)
    # Pixel centres are x+.5/y+.5: only include centres within the conservative
    # projected bounds. Extra whole-pixel padding is costly for thin layers.
    low = np.maximum(np.ceil(low-.5-1e-7), (0, 0)).astype(np.int32)
    high = np.minimum(np.floor(high-.5+1e-7), (image_w-1, image_h-1)).astype(np.int32)
    dimensions = high-low+1
    visible = (dimensions[:, 0] > 0) & (dimensions[:, 1] > 0)
    start, end, length, tangent, normal, slope, low, dimensions, solid_sphere = (
        values[visible] for values in (start, end, length, tangent, normal, slope, low, dimensions, solid_sphere))
    counts = dimensions[:, 0].astype(np.int64)*dimensions[:, 1]
    prefix = np.concatenate(([0], np.cumsum(counts)))
    camera_u, camera_up, camera_eye = camera_axes(camera)
    center, distance, scale, origin, _viewport, offset = _camera_values(camera)
    perspective = camera.get('view_name', 'perspective') == 'perspective'
    light = np.array((-.25, -.6, 1.))+camera_eye*.45
    light /= np.linalg.norm(light)
    flat_rgba = rgba.reshape(-1, 4)
    base_color = np.asarray(color, dtype=float)
    first = 0
    fragment_count = 0
    while first < len(start):
        if cancel is not None and cancel.is_set():
            return None
        final = int(np.searchsorted(prefix, prefix[first]+max_fragments, side='right')-1)
        final = min(len(start), max(first+1, final))
        local_counts = counts[first:final]
        ids = np.repeat(np.arange(first, final), local_counts)
        local_prefix = np.concatenate(([0], np.cumsum(local_counts)))
        pixel_order = np.arange(len(ids))-np.repeat(local_prefix[:-1], local_counts)
        x = low[ids, 0]+pixel_order % dimensions[ids, 0]
        y = low[ids, 1]+pixel_order // dimensions[ids, 0]
        raster_ids = y*image_w+x
        # Invert the camera at pixel centres. Ray parameter grows away from eye.
        logical = (np.stack((x, y), axis=1)+.5)/ratio
        plane = (logical-offset)/scale+origin
        plane_u, plane_up = plane[:, 0], -plane[:, 1]
        if perspective:
            ray_origin = np.broadcast_to(center+camera_eye*distance, (len(ids), 3))
            direction = (-camera_eye + camera_u*(plane_u/distance)[:, None]
                         + camera_up*(plane_up/distance)[:, None])
        else:
            ray_origin = (center+camera_eye*distance + camera_u*plane_u[:, None]
                          + camera_up*plane_up[:, None])
            direction = np.broadcast_to(-camera_eye, (len(ids), 3))
        relative = ray_origin-start[ids]
        tx = np.einsum('ij,ij->i', relative[:, :2], tangent[ids])
        td = np.einsum('ij,ij->i', direction[:, :2], tangent[ids])
        ux = np.einsum('ij,ij->i', relative[:, :2], normal[ids])/half_w
        ud = np.einsum('ij,ij->i', direction[:, :2], normal[ids])/half_w
        vx = (relative[:, 2]-slope[ids]*tx)/half_h
        vd = (direction[:, 2]-slope[ids]*td)/half_h
        qa = ud*ud+vd*vd
        qb = ux*ud+vx*vd
        qc = ux*ux+vx*vx-1.
        sphere = solid_sphere[ids]
        wx, wd = tx/half_w, td/half_w
        qa += sphere*wd*wd
        qb += sphere*wx*wd
        qc += sphere*wx*wx
        discriminant = qb*qb-qa*qc
        axis_parallel = qa < 1e-18
        valid = (discriminant >= -1e-9) | (axis_parallel & (qc <= 0))
        safe_qa = np.where(axis_parallel, 1., qa)
        root = np.sqrt(np.maximum(discriminant, 0.))
        ellipse_near = np.where(axis_parallel, -np.inf, (-qb-root)/safe_qa)
        ellipse_far = np.where(axis_parallel, np.inf, (-qb+root)/safe_qa)
        cap_parallel = np.abs(td) < 1e-14
        safe_td = np.where(cap_parallel, 1., td)
        cap_a = -tx/safe_td
        cap_b = (length[ids]-tx)/safe_td
        cap_near = np.where(cap_parallel, -np.inf, np.minimum(cap_a, cap_b))
        cap_far = np.where(cap_parallel, np.inf, np.maximum(cap_a, cap_b))
        cap_near[sphere], cap_far[sphere] = -np.inf, np.inf
        valid &= sphere | ~cap_parallel | ((tx >= 0) & (tx <= length[ids]))
        entry = np.maximum(ellipse_near, cap_near)
        exit_ = np.minimum(ellipse_far, cap_far)
        valid &= (entry <= exit_+1e-8) & (entry >= 0) & np.isfinite(entry)
        fragment_count += len(ids)
        if np.any(valid):
            # Resolve all duplicate pixels before applying their surface colour.
            pixel = raster_ids[valid]
            hit_depth = entry[valid]
            np.minimum.at(depth_buffer, pixel, hit_depth)
            winners = hit_depth <= depth_buffer[pixel]+1e-8
            valid_indices = np.flatnonzero(valid)[winners]
            if len(valid_indices):
                hit_ids = ids[valid_indices]
                hit_t = entry[valid_indices]
                hu = ux[valid_indices]+ud[valid_indices]*hit_t
                hv = vx[valid_indices]+vd[valid_indices]*hit_t
                surface = np.empty((len(hit_ids), 3))
                surface[:, :2] = (normal[hit_ids]*(hu/half_w)[:, None]
                    - tangent[hit_ids]*(hv*slope[hit_ids]/half_h)[:, None])
                hit_spheres = solid_sphere[hit_ids]
                hw = wx[valid_indices]+wd[valid_indices]*hit_t
                surface[:, :2] += tangent[hit_ids]*(hw*hit_spheres/half_w)[:, None]
                surface[:, 2] = hv/half_h
                cap_hit = cap_near[valid_indices] > ellipse_near[valid_indices]
                if np.any(cap_hit):
                    sign = -np.sign(td[valid_indices][cap_hit])
                    surface[cap_hit, :2] = tangent[hit_ids[cap_hit]]*sign[:, None]
                    surface[cap_hit, 2] = 0.
                magnitude = np.linalg.norm(surface, axis=1)
                surface /= np.maximum(magnitude[:, None], 1e-12)
                brightness = .42+.58*np.maximum(np.einsum('ij,j->i', surface, light), 0.)
                lit = np.clip(base_color[None, :]*brightness[:, None], 0, 255).astype(np.uint8)
                target = raster_ids[valid_indices]
                flat_rgba[target, :3] = lit
                flat_rgba[target, 3] = 255
        first = final
    stats.update(seconds=time.perf_counter()-started, candidate_pixels=fragment_count,
                 covered_pixels=int(np.count_nonzero(rgba[:, :, 3])))
    return Image.fromarray(rgba, 'RGBA'), stats
