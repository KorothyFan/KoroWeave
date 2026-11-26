"""Axis projection limits for model moves, with traceable Bambu preset data.

G-code F is the speed along the commanded XYZ line (in mm/min).  For a
segment delta=(dx,dy,dz), each axis moves at v_i = v * delta_i / |delta|.
Checking only F against an XY speed misses pure Z and steep 3D moves.

These helpers do not implement input shaping, pressure advance or a gravity
offset.  Those require firmware support and machine/material calibration.
The stored accelerations are vendor preset ceilings, not a recommendation to
print at that acceleration and not a measured value for a particular machine.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple


SOURCE_COMMIT = "56a57d00a591360cf41bf21383915ee5bf357be5"
SOURCE_BASE = ("https://raw.githubusercontent.com/bambulab/BambuStudio/"
               + SOURCE_COMMIT + "/resources/profiles/BBL/machine/")


@dataclass(frozen=True)
class MotionLimits:
    """Normal-mode first entries, inherited as in BambuStudio machine presets."""

    speed_xyz: Tuple[float, float, float]       # mm/s
    acceleration_xyz: Tuple[float, float, float]  # mm/s^2
    structure: str
    source_files: Tuple[str, ...]

    @property
    def source_urls(self):
        return tuple(SOURCE_BASE + name.replace(" ", "%20") for name in self.source_files)


_COMMON = "fdm_bbl_3dp_001_common.json"
_LIMITS = {
    "A1mini": MotionLimits(
        (500.0, 500.0, 30.0), (20000.0, 20000.0, 1500.0), "i3",
        ("Bambu Lab A1 mini 0.4 nozzle.json", _COMMON)),
    "A1": MotionLimits(
        (500.0, 500.0, 30.0), (12000.0, 12000.0, 1500.0), "i3",
        ("Bambu Lab A1 0.4 nozzle.json", _COMMON)),
    "P2S": MotionLimits(
        (1000.0, 1000.0, 20.0), (20000.0, 20000.0, 500.0), "corexy",
        ("Bambu Lab P2S 0.4 nozzle.json", _COMMON)),
}


def limits_for(printer: str) -> Optional[MotionLimits]:
    """Return known vendor limits; unsupported machines (including H2D) give None.

    The requested 0.8 mm machine presets inherit these same axis settings from
    their 0.4 mm parent.  Nozzle diameter does not select a different XYZ limit
    in this pinned source.  Firmware modes can impose lower limits at runtime.
    """
    return _LIMITS.get(printer)


def axis_speed_limits(printer: str) -> Optional[Tuple[float, float, float]]:
    limits = limits_for(printer)
    return None if limits is None else limits.speed_xyz


def _xyz(values: Iterable[float], name: str) -> Tuple[float, float, float]:
    try:
        result = tuple(float(v) for v in values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(name + " must contain three finite numbers") from exc
    if len(result) != 3 or not all(math.isfinite(v) for v in result):
        raise ValueError(name + " must contain three finite numbers")
    return result


def _speed(value: float) -> float:
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("speed must be a finite, nonnegative value in mm/s")
    return value


def limit_feed(speed: float, delta: Iterable[float], axis_limits: Iterable[float]) -> float:
    """Clamp a line's mm/s speed so every axis projection stays within its cap.

    A zero-length segment retains its requested speed; it takes no XYZ motion
    time.  Missing or nonpositive caps are rejected instead of being guessed.
    This applies to the model's moves, not vendor service motions outside the
    nominal print area, whose semantics belong to the machine startup template.
    """
    requested = _speed(speed)
    vector = _xyz(delta, "delta")
    caps = _xyz(axis_limits, "axis_limits")
    if any(cap <= 0 for cap in caps):
        raise ValueError("axis_limits must all be positive, in mm/s")
    length = math.hypot(*vector)
    if length == 0 or requested == 0:
        return requested
    return min([requested] + [cap * length / abs(d) for d, cap in zip(vector, caps) if d != 0])


def axis_components(speed: float, delta: Iterable[float]) -> Tuple[float, float, float]:
    """Signed axis velocities in mm/s for one straight XYZ segment."""
    speed = _speed(speed)
    vector = _xyz(delta, "delta")
    length = math.hypot(*vector)
    if length == 0:
        return (0.0, 0.0, 0.0)
    return tuple(speed * value / length for value in vector)


def feed_mm_min(speed: float) -> float:
    """Convert path speed from mm/s to the F value's mm/min; do not round up."""
    return _speed(speed) * 60.0


def move_time_lower_bound(delta: Iterable[float], speed: float,
                          axis_limits: Optional[Iterable[float]] = None) -> float:
    """Ideal constant-speed move time, excluding acceleration and all overhead.

    With no caps, only the requested path speed is considered.  This is a
    lower bound, never a complete printer ETA: firmware corners, acceleration,
    input shaping, heat, homing and calibration can make a real print slower.
    """
    vector = _xyz(delta, "delta")
    length = math.hypot(*vector)
    speed = _speed(speed) if axis_limits is None else limit_feed(speed, vector, axis_limits)
    if length == 0:
        return 0.0
    if speed == 0:
        return math.inf
    return length / speed
