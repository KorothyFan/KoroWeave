"""Physical quantity regressions for regular beads and offline Bambu profiles.

These checks validate emitted commands and unit conversions, not actual bead
bonding, firmware calibration execution, or a guarantee of a successful print.
"""
from pathlib import Path
from types import SimpleNamespace
import copy
import math
import re
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.gcode import Writer, generate
from vase_studio.machine_start import render_machine
from vase_studio.profiles import (
    FIL_AREA, PrintSettings, bead_cross_section, default_settings,
    line_width_default, line_width_range, speed_range, validate_settings,
    vol_flow_limit,
)
from vase_studio.weave import WeaveParams


class CircleModel:
    """Analysed-contour fixture with a deliberately partial final spiral."""
    def __init__(self, settings):
        self.printer, self.layer_height = settings.printer, settings.layer_h
        self.line_width, self.kind = settings.line_w, 'tube'
        self.n_layers, self.height = 7, 6.5 * self.layer_height
        self.name, self.path = 'physical regression', 'physical-regression.stl'
        self.printable, self.bottom_layers, self.solid_bottom_mm = True, 0, 0.
        angles = np.linspace(0., 2. * math.pi, 64, endpoint=False)
        normals = np.column_stack((np.cos(angles), np.sin(angles)))
        center = np.array(settings.build[:2], dtype=float) / 2.
        points = center + 20. * normals
        perimeter = float(np.linalg.norm(np.roll(points, -1, axis=0) - points, axis=1).sum())
        self.section = points, normals, perimeter, perimeter / len(points)
        self.layers = [dict(z=self.layer_z(k), perimeter=perimeter, area=math.pi * 400.)
                       for k in range(self.n_layers)]

    def layer_z(self, k):
        return min((k + 1) * self.layer_height, self.height - .01)

    def print_z(self, k):
        return min((k + 1) * self.layer_height, self.height)

    def contour(self, k):
        return self.section


def errors(settings):
    return [issue.msg for issue in validate_settings(settings, SimpleNamespace(n_layers=20))
            if issue.level == 'error']


class PrintProfileTests(unittest.TestCase):
    def test_official_outer_width_defaults_and_no_hidden_one_mm_constructor(self):
        for nozzle, width in ((.2, .22), (.4, .42), (.6, .62), (.8, .82)):
            with self.subTest(nozzle=nozzle):
                self.assertEqual(line_width_default(nozzle), width)
                self.assertEqual(PrintSettings(nozzle=nozzle).line_w, width)
                low, high = line_width_range(nozzle)
                self.assertAlmostEqual(low, nozzle * .75)
                self.assertAlmostEqual(high, nozzle * 1.5)

    def test_all_twelve_defaults_and_machine_flow_context(self):
        for printer in ('A1mini', 'A1', 'P2S'):
            for nozzle in (.4, .8):
                for material in ('PLA', 'PETG'):
                    with self.subTest(printer=printer, nozzle=nozzle, material=material):
                        settings = default_settings(printer=printer, nozzle=nozzle, material=material)
                        self.assertEqual(errors(settings), [])
                        expected_cap = 12. if material == 'PLA' else (10. if printer == 'P2S' else 8.)
                        self.assertEqual(vol_flow_limit(nozzle, material, printer), expected_cap)
                        maximum = speed_range(printer, nozzle, material, settings.layer_h,
                                              settings.line_w, settings.flow_multiplier)[1]
                        for value in settings.speed.values():
                            self.assertLessEqual(value, maximum + 1e-12)
                            self.assertLessEqual(settings.flow_mm3(value), expected_cap + 1e-12)
                        metadata = render_machine(settings, (60., 60., 100., 100.), 5.)['metadata']
                        self.assertEqual(metadata['program_volumetric_limit_mm3_s'], expected_cap)
                        self.assertAlmostEqual(metadata['program_requested_volume_mm3_s'],
                                               settings.flow_mm3(settings.speed['other']))
                        self.assertIn('rounded_rectangle', metadata['flow_context_model'])
                        expected_bed = ((55 if printer == 'P2S' else 65) if material == 'PLA'
                                        else (80 if printer == 'A1' else 70))
                        expected_fan = 90 if material == 'PETG' else (100 if printer == 'P2S' else 80)
                        self.assertEqual(set(settings.t_bed.values()), {expected_bed})
                        self.assertEqual(settings.trans_end, 3)
                        self.assertEqual([settings.fan_at(k) for k in range(4)], [0., 0., 0., expected_fan])
        # An explicitly supplied transition boundary remains the user's
        # boundary; no hidden three-layer cooling override is applied.
        explicit = default_settings(material='PETG', trans_end=6)
        self.assertEqual(explicit.trans_end, 6)
        self.assertEqual(explicit.fan_at(5), 0.)
        self.assertEqual(explicit.fan_at(6), 90.)

    def test_supported_width_boundaries_and_rejected_legacy_wide_lines(self):
        for nozzle, bad_width in ((.4, 1.), (.8, 2.)):
            with self.subTest(nozzle=nozzle):
                settings = default_settings(nozzle=nozzle)
                for width in line_width_range(nozzle):
                    bounded = default_settings(nozzle=nozzle, line_w=width)
                    self.assertEqual(errors(bounded), [])
                settings.line_w = bad_width
                message = '；'.join(errors(settings))
                self.assertIn('本程序', message)
                self.assertIn('常规支持范围', message)
                self.assertIn('非物理硬极限', message)
        settings = default_settings(nozzle=.2, layer_h=.16, line_w=.22)
        settings.line_w = .16
        self.assertTrue(any('线宽大于层高' in message for message in errors(settings)))
        for width, height in ((.2, .2), (.1, .2), (float('nan'), .2), (.42, 0.)):
            with self.assertRaises(ValueError):
                bead_cross_section(width, height)

    def test_filament_length_represents_rectangle_plus_two_semicircles(self):
        settings = default_settings(nozzle=.4, layer_h=.2, line_w=.42, material='PETG')
        # Independent area decomposition: a .22 by .20 rectangle plus a
        # .20-diameter circle, extruded through 10 mm of straight path.
        expected_mm3 = (0.22 * 0.20 + math.pi * 0.10 ** 2) * 10. * .95
        writer = Writer(settings.e_per_mm)
        writer.cur = (0., 0., .2)
        writer.move(10., 0., .2)
        emitted_e = float(re.search(r' E([\d.]+)', writer.lines[0]).group(1))
        self.assertAlmostEqual(emitted_e * FIL_AREA, expected_mm3, delta=FIL_AREA * .0000051)
        self.assertAlmostEqual(settings.flow_mm3(30.), expected_mm3 * 3.)
        self.assertLess(expected_mm3, .42 * .2 * 10. * .95)

    def test_flow_cap_includes_user_multiplier_and_written_feed_rounds_down(self):
        settings = default_settings(printer='A1', nozzle=.8, material='PETG',
                                    layer_h=.48, line_w=1.20, flow_multiplier=3.)
        _minimum, maximum = speed_range('A1', .8, 'PETG', .48, 1.20, 3.)
        settings.speed = dict.fromkeys(('first', 'mid', 'other'), maximum)
        self.assertEqual(errors(settings), [])
        # A 0.72 x 0.48 rectangle and a radius .24 circle in each path mm.
        requested_q = maximum * (.72 * .48 + math.pi * .24 ** 2) * .95 * 3.
        self.assertAlmostEqual(requested_q, 8.)
        writer = Writer(settings.e_per_mm)
        writer.cur = (0., 0., .48)
        writer.move(10., 0., .48, maximum)
        feed = float(re.search(r' F([\d.]+)', writer.lines[0]).group(1)) / 60.
        self.assertLessEqual(feed, maximum)
        self.assertLessEqual(settings.flow_mm3(feed), 8. + 1e-12)
        settings.speed['other'] = maximum + .001
        self.assertTrue(any('体积流量' in message for message in errors(settings)))

    def test_multiplier_lower_boundary_matches_template_renderer(self):
        settings = default_settings(flow_multiplier=.001)
        self.assertEqual(errors(settings), [])
        render_machine(settings, (60., 60., 100., 100.), 5.)
        for value in (0., .0009, 3.001):
            invalid = copy.deepcopy(settings)
            invalid.flow_multiplier = value
            self.assertTrue(any('0.1%～300%' in message for message in errors(invalid)))

    def test_emitted_all_profiles_have_no_stationary_prime_and_correct_spiral_volume(self):
        with tempfile.TemporaryDirectory() as folder:
            for printer in ('A1mini', 'A1', 'P2S'):
                for nozzle in (.4, .8):
                    for material in ('PLA', 'PETG'):
                        with self.subTest(printer=printer, nozzle=nozzle, material=material):
                            settings = default_settings(printer=printer, nozzle=nozzle, material=material,
                                                        n_layers=7, continuous_wall=True)
                            model = CircleModel(settings)
                            target = Path(folder) / 'test.gcode'
                            stats = generate(model, WeaveParams(amp_mode='none'), target, settings=settings)
                            text = target.read_text(encoding='utf-8')
                            kernel = text.split('; KERNEL_BODY_START\n', 1)[1]
                            handoff, wall = kernel.split('; WALL_PATH_START\n', 1)
                            self.assertNotRegex(handoff, r'(?m)^G[01]\s+E')
                            self.assertNotIn('G1 E0.8 F2400 ; prime', text)
                            self.assertTrue(stats['continuity']['passed'])
                            wall = wall.split('; WALL_PATH_END', 1)[0]
                            current = tuple(round(float(value), 3) for value in (*model.section[0][0], settings.layer_h))
                            k, segment = 0, 0
                            for line in wall.splitlines():
                                if line.startswith(';LAYER:'):
                                    k, segment = int(line.split(':')[1]), 0
                                if not line.startswith('G1 ') or ' E' not in line:
                                    continue
                                segment += 1
                                values = {key: float(value) for key, value in
                                          re.findall(r'([XYZE])(-?[\d.]+)', line)}
                                point = tuple(values[axis] for axis in 'XYZ')
                                length = math.sqrt(sum((a - b) ** 2 for a, b in zip(current, point)))
                                h = settings.layer_h
                                if k:
                                    start_gap = 0. if k == 1 else h
                                    final_gap = model.print_z(k) - k * h
                                    h = start_gap + (final_gap - start_gap) * (segment - .5) / 64.
                                # Independent rounded section at the local turn separation.
                                area = (settings.line_w - h) * h + math.pi * (h / 2.) ** 2
                                expected = area * length * settings.effective_flow_ratio / FIL_AREA
                                self.assertGreater(values['E'], 0.)
                                self.assertAlmostEqual(values['E'], expected, delta=.0000051)
                                current = point
            # The simplified startup also begins depositing along the first
            # perimeter; it must not inject a new stationary prime at its seam.
            settings.startup_mode = 'basic'
            generate(model, WeaveParams(amp_mode='none'), target, settings=settings)
            simple = target.read_text(encoding='utf-8').split('; WALL_PATH_START', 1)[0]
            self.assertNotRegex(simple, r'(?m)^G[01]\s+E')


if __name__ == '__main__':
    unittest.main(verbosity=2)
