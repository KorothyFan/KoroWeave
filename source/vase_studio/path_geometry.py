"""Shared geometric wall paths for material preview and G-code generation.

The sampler operates on analysed base contours and never repairs/rotates an
input mesh. New texture modes evaluate the contour, relief and phase along
each rising turn. Legacy settings keep the old frozen-XY-per-turn convention.
"""
from __future__ import annotations
import math
import numpy as np
from .weave import WeaveParams, arc_fraction, wave_value


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("路径准备已取消")


def _centroid(Q):
    following = np.roll(Q, -1, axis=0)
    cross = Q[:, 0] * following[:, 1] - following[:, 0] * Q[:, 1]
    area6 = 3. * cross.sum()
    if abs(area6) < 1e-10:
        return Q.mean(axis=0)
    return ((Q + following) * cross[:, None]).sum(axis=0) / area6


def _sample(Q, N, fractions):
    arc = arc_fraction(Q)
    source = np.r_[arc, 1.]
    targets = np.mod(fractions, 1.)
    coords = np.column_stack([np.interp(targets, source, np.r_[Q[:, axis], Q[0, axis]])
                              for axis in (0, 1)])
    normals = np.column_stack([np.interp(targets, source, np.r_[N[:, axis], N[0, axis]])
                               for axis in (0, 1)])
    lengths = np.linalg.norm(normals, axis=1)
    normals /= np.maximum(lengths[:, None], 1e-12)
    return coords, normals


def _ray_fraction(Q, theta):
    """Arc position of a body-frame marker, measured from the stable bed seam."""
    center = _centroid(Q)
    a = Q - center
    v = np.roll(Q, -1, axis=0) - Q
    d = np.array([math.cos(theta), math.sin(theta)])
    denominator = v[:, 0] * d[1] - v[:, 1] * d[0]
    numerator = -(a[:, 0] * d[1] - a[:, 1] * d[0])
    t = np.divide(numerator, denominator, out=np.full(len(Q), np.nan), where=np.abs(denominator) > 1e-12)
    hit = a + t[:, None] * v
    radial = hit @ d
    valid = np.isfinite(t) & (t >= -1e-9) & (t <= 1 + 1e-9) & (radial >= 0)
    if not valid.any():
        return 0.
    ids = np.flatnonzero(valid)
    j = ids[np.argmax(radial[ids])]
    lengths = np.linalg.norm(v, axis=1)
    return float((np.sum(lengths[:j]) + np.clip(t[j], 0., 1.) * lengths[j]) / max(lengths.sum(), 1e-9))


def _frame_offsets(contours, cancel=None):
    """Track a resolvable 2..8-fold shape feature without imposing rotation.

    Symmetric contours use their symmetry order with an unwrapped phase, so
    small per-layer rotations never select an arbitrary equivalent vertex.
    Circular/near-circular contours have no stable marker and use bed frame.
    """
    signatures = []
    for Q, _N, _zg, _zp, _base in contours:
        _check_cancel(cancel)
        v = Q - _centroid(Q)
        r = np.linalg.norm(v, axis=1)
        unit = (v[:, 0] + 1j * v[:, 1]) / np.maximum(r, 1e-12)
        contrast = r / max(float(r.mean()), 1e-12) - 1.
        signatures.append([np.mean(unit ** m * contrast) for m in range(2, 9)])
    signatures = np.asarray(signatures)
    quality = np.median(np.abs(signatures), axis=0)
    j = int(np.argmax(quality))
    if quality[j] < .008:
        return np.zeros(len(contours)), "截面接近圆形，纹理参照保持打印床方向。"
    strength = np.abs(signatures[:, j])
    valid = strength >= max(.004, quality[j] * .2)
    phases = np.zeros(len(contours))
    last = None
    for k in range(len(contours)):
        if valid[k]:
            value = float(np.angle(signatures[k, j]))
            if last is not None:
                value += 2 * math.pi * round((last - value) / (2 * math.pi))
            phases[k], last = value, value
        elif last is not None:
            phases[k] = last
    if valid.any():
        first = np.flatnonzero(valid)[0]
        phases[:first] = phases[first]
        # Ambiguous intervals interpolate between their adjacent reliable layers.
        phases = np.interp(np.arange(len(phases)), np.flatnonzero(valid), phases[valid])
    orientation = (phases - phases[0]) / (j + 2)
    initial = contours[0][0][0] - _centroid(contours[0][0])
    initial_angle = math.atan2(initial[1], initial[0])
    fractions = [_ray_fraction(row[0], initial_angle + angle)
                 for row, angle in zip(contours, orientation)]
    offsets = np.unwrap(np.asarray(fractions) * (2 * math.pi)) / (2 * math.pi)
    offsets -= offsets[0]
    return offsets, "纹理跟随截面的连续形状特征；不额外扭转模型。"


def turn_projection_intersects(points, tol=1e-7):
    """Check actual turn segments, without inventing an XY closing segment.

    The seam's first and final segments are treated as neighbours because
    they are separated by a complete turn in Z. Other projected intersections
    are conservatively rejected as possible folds of this single wall.
    """
    P = np.asarray(points, dtype=float)
    if P.ndim != 2 or P.shape[1] != 2 or not np.isfinite(P).all():
        raise ValueError("实际路径必须包含有限二维坐标")
    if len(P) < 4:
        return False
    P = P[np.r_[True, np.linalg.norm(np.diff(P, axis=0), axis=1) > tol]]
    A, B = P[:-1], P[1:]
    n = len(A)
    if n < 3:
        return False
    edge = B-A
    length = np.linalg.norm(edge, axis=1)
    turn = edge[:-1, 0]*edge[1:, 1]-edge[:-1, 1]*edge[1:, 0]
    backwards = np.sum(edge[:-1]*edge[1:], axis=1) < -tol*tol
    if np.any(backwards & (np.abs(turn) <= tol*np.maximum(length[:-1], length[1:]))):
        return True
    I, J = np.triu_indices(n, 2)
    keep = ~((I == 0) & (J == n-1))
    I, J = I[keep], J[keep]
    lo, hi = np.minimum(A, B), np.maximum(A, B)
    keep = np.all(lo[I] <= hi[J]+tol, axis=1) & np.all(lo[J] <= hi[I]+tol, axis=1)
    I, J = I[keep], J[keep]
    if len(I) == 0:
        return False
    def orientation(a, b, c):
        return (b[:,0]-a[:,0])*(c[:,1]-a[:,1])-(b[:,1]-a[:,1])*(c[:,0]-a[:,0])
    a,b,c,d = A[I],B[I],A[J],B[J]
    o1,o2,o3,o4 = orientation(a,b,c),orientation(a,b,d),orientation(c,d,a),orientation(c,d,b)
    ab,cd = tol*length[I],tol*length[J]
    crosses_ab = ((o1 > ab)&(o2 < -ab))|((o1 < -ab)&(o2 > ab))
    crosses_cd = ((o3 > cd)&(o4 < -cd))|((o3 < -cd)&(o4 > cd))
    if np.any(crosses_ab & crosses_cd):
        return True
    def inside(p, lower, upper):
        return np.all((p >= lower-tol)&(p <= upper+tol), axis=1)
    hit = (np.abs(o1)<=ab)&inside(c,lo[I],hi[I])
    hit |= (np.abs(o2)<=ab)&inside(d,lo[I],hi[I])
    hit |= (np.abs(o3)<=cd)&inside(a,lo[J],hi[J])
    hit |= (np.abs(o4)<=cd)&inside(b,lo[J],hi[J])
    return bool(hit.any())


class PreparedPath:
    def __init__(self, model, params, cancel=None):
        contours = {}
        for k in range(model.n_layers):
            _check_cancel(cancel)
            Q, N, _L, _sp = model.contour(k)
            contours[k] = (Q, N, float(model.layer_z(k)), float(model.print_z(k)),
                           model.kind == "container" and k < model.bottom_layers)
        self._initialize(contours, model.layer_height, model.height, params, cancel)

    @classmethod
    def from_contours(cls, contours, h, height, params, cancel=None):
        result = cls.__new__(cls)
        result._initialize(contours, h, height, params, cancel)
        return result

    def _initialize(self, contours, h, height, params, cancel):
        self.h, self.height = float(h), float(height)
        self.params = params if params is not None else WeaveParams(amp_mode="none")
        keys = sorted(contours)
        if keys != list(range(len(keys))) or not keys:
            raise ValueError("路径准备需要完整、连续编号的基础轮廓")
        self.contours = [contours[k] for k in keys]
        self.n_layers = len(self.contours)
        self.lengths = np.asarray([np.linalg.norm(np.roll(row[0], -1, axis=0) - row[0], axis=1).sum()
                                   for row in self.contours])
        self.frame_offsets = np.zeros(self.n_layers)
        self.frame_note = "纹理以打印床方向为参照。"
        if self.params.texture_frame == "follow" and self.params.amp_mode != "none":
            self.frame_offsets, self.frame_note = _frame_offsets(self.contours, cancel)

    def contour(self, k):
        Q, N, zg, _zp, _base = self.contours[k]
        return self.params.displace(Q, N, zg, self.h, self.height, self.frame_offsets[k])

    def turn(self, k, spiral=True):
        Q, N, zg, zp, _base = self.contours[k]
        m = len(Q)
        P = self.contour(k)
        xyz = np.empty((m + 1, 3), dtype=float)
        if k == 0 or not spiral:
            xyz[:-1, :2], xyz[-1, :2] = P, P[0]
            xyz[:, 2] = zp
            return xyz
        previous = self.contours[k - 1]
        xyz[0, :2], xyz[0, 2] = self.contour(k - 1)[0], previous[3]
        fractions = np.arange(1, m + 1, dtype=float) / m
        z0 = k * self.h
        xyz[1:, 2] = [z0 + (zp - z0) * (i / m) for i in range(1, m + 1)]
        if not self.params.continuous_geometry:
            xyz[1:, :2] = np.roll(P, -1, axis=0)
            return xyz
        before, normals_before = _sample(previous[0], previous[1], fractions)
        after, normals_after = _sample(Q, N, fractions)
        blend = fractions[:, None]
        base = before * (1. - blend) + after * blend
        normals = normals_before * (1. - blend) + normals_after * blend
        normals /= np.maximum(np.linalg.norm(normals, axis=1)[:, None], 1e-12)
        geometry_z = previous[2] + fractions * (zg - previous[2])
        lengths = self.lengths[k - 1] + fractions * (self.lengths[k] - self.lengths[k - 1])
        offsets = self.frame_offsets[k - 1] + fractions * (self.frame_offsets[k] - self.frame_offsets[k - 1])
        amplitude = self.params.amp_at(geometry_z, self.h, lengths, self.height)
        phase = self.params.phase_at(geometry_z, self.h, self.height)
        wave = wave_value(self.params.wave, self.params.n * (np.mod(fractions, 1.) - offsets) + phase)
        xyz[1:, :2] = base + normals * (amplitude * wave)[:, None]
        # The final sample is evaluated on the original contour convention so
        # every following turn starts exactly at this endpoint, even when the
        # base sampler's arc fractions differ by floating-point rounding.
        xyz[-1, :2] = P[0]
        return xyz
