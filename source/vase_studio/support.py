"""Projected overlap checks for successive wall turns, not a sag simulation.

Distances compare the intended round-3 XY centerlines to the previous actual
wall polyline. They do not predict bead shape, temperature, cooling, stiffness,
gravity, adhesion or bridging. A warning is not a measured failure criterion.
"""
from __future__ import annotations

import math
import numpy as np

MODES = ('off', 'check', 'gentle')
RISK_RATIO = .25
SEVERE_RATIO = .75
MAX_REDUCTION = .15


def _path(points, name):
    values = np.asarray(points, dtype=np.float64)
    if values.ndim != 2 or values.shape[1] != 2 or len(values) < 2 or not np.isfinite(values).all():
        raise ValueError(name + ' must be a finite XY polyline with at least two points')
    # The same precision as the written G-code is the checked geometry.
    return np.asarray([[round(float(x), 3), round(float(y), 3)] for x, y in values], dtype=np.float64)


def rounded_xy(points):
    """Use Writer.move's Python rounding, including exact half-way values."""
    return _path(points, 'wall path')


def nearest_distances(points, polyline, chunk_size=96):
    """Point-to-segment distances, bounded to a small vectorized working set.

    No point-index correspondence, implicit closure or seam alignment is
    assumed. This also handles repeated source vertices without dividing by 0.
    """
    targets = _path(polyline, 'previous path')
    samples = np.asarray(points, dtype=np.float64)
    if samples.ndim != 2 or samples.shape[1] != 2 or not np.isfinite(samples).all():
        raise ValueError('samples must be finite XY points')
    if type(chunk_size) is not int or not 1 <= chunk_size <= 1024:
        raise ValueError('chunk size must be an integer in 1..1024')
    a, vector = targets[:-1], np.diff(targets, axis=0)
    squared = np.einsum('ij,ij->i', vector, vector)
    denominator = np.where(squared > 0, squared, 1.)
    result = np.empty(len(samples), dtype=np.float64)
    for first in range(0, len(samples), chunk_size):
        delta = samples[first:first + chunk_size, None, :] - a[None, :, :]
        fraction = np.clip(np.einsum('ijk,jk->ij', delta, vector) / denominator, 0., 1.)
        difference = delta - fraction[:, :, None] * vector[None, :, :]
        result[first:first + chunk_size] = np.sqrt(np.min(np.einsum('ijk,ijk->ij', difference, difference), axis=1))
    return result


def analyze_turn(current_path_xy, previous_path_xy, line_width, mode='check', layer=1):
    """Check endpoints and midpoints of each actual wall move in one turn.

    ``current_path_xy`` starts at the previous emitted position and continues
    through this turn's destinations, including its first connector. Risk
    length is the sum of segment lengths whose endpoint/midpoint maximum
    exceeds 0.25 widths; it is a sampled geometric estimate, not a free span.
    ``gentle`` reduces a whole moderate turn by up to 15%; a turn reaching
    0.75 widths receives a warning and keeps its requested speed, since slowing
    an unsupported bridge is not an established remedy.
    """
    if mode not in MODES:
        raise ValueError('Unknown support mode')
    if isinstance(line_width, bool) or not math.isfinite(float(line_width)) or float(line_width) <= 0:
        raise ValueError('line width must be a finite positive number')
    if type(layer) is not int or layer < 1:
        raise ValueError('layer must be a positive integer')
    current = _path(current_path_xy, 'current path')
    previous = _path(previous_path_xy, 'previous path')
    midpoints = (current[:-1] + current[1:]) / 2.
    distances = nearest_distances(np.concatenate((current, midpoints)), previous)
    endpoint_distances, middle_distances = distances[:len(current)], distances[len(current):]
    segment_distances = np.maximum(np.maximum(endpoint_distances[:-1], endpoint_distances[1:]), middle_distances)
    lengths = np.linalg.norm(np.diff(current, axis=0), axis=1)
    valid = lengths > 0
    maximum = float(np.max(segment_distances[valid])) if valid.any() else 0.
    ratio = maximum / float(line_width)
    risk = valid & (segment_distances > RISK_RATIO * float(line_width) + 1e-9)
    severe = ratio >= SEVERE_RATIO - 1e-9
    factor = 1.
    if mode == 'gentle' and not severe and ratio > RISK_RATIO + 1e-9:
        factor = 1. - MAX_REDUCTION * min(1., (ratio - RISK_RATIO) / (SEVERE_RATIO - RISK_RATIO))
    return {'layer': layer, 'max_distance_mm': maximum, 'max_distance_ratio': ratio,
            'risk_length_mm': float(lengths[risk].sum()), 'sampled_length_mm': float(lengths[valid].sum()),
            'risk_segment_count': int(risk.sum()), 'sample_count': len(distances),
            'speed_factor': factor, 'unmitigated': bool(severe)}


def summarize(mode, rows):
    if mode not in MODES:
        raise ValueError('Unknown support mode')
    maximum = max((row['max_distance_mm'] for row in rows), default=0.)
    return {'mode': mode, 'scope': 'Successive outer-wall turn XY projections at emitted 0.001 mm precision; first layer and solid-bottom fill excluded.',
            'heuristic': True, 'physical_validation': False,
            'threshold_ratio': RISK_RATIO, 'severe_ratio': SEVERE_RATIO,
            'maximum_speed_reduction': MAX_REDUCTION,
            'checked_turns': len(rows), 'turns_checked': len(rows),
            'risk_turns': sum(row['risk_segment_count'] > 0 for row in rows),
            'slowed_turns': sum(row['speed_factor'] < 1. - 1e-9 for row in rows),
            'severe_turns': sum(row['unmitigated'] for row in rows),
            'max_offset_mm': maximum, 'max_distance_mm': maximum,
            'max_distance_ratio': max((row['max_distance_ratio'] for row in rows), default=0.),
            'risk_length_mm': sum(row['risk_length_mm'] for row in rows), 'rows': rows}
