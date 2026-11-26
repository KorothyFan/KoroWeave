"""Material-preview geometry/occlusion checks, without a visible GUI."""
from pathlib import Path
import sys
import unittest

import numpy as np

SOURCE = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(SOURCE))
from vase_studio.bead_render import render_beads, project_points


def camera(view='front', size=(320, 320), scale=30.):
    return {'view_name': view, 'center': np.zeros(3), 'bounds': np.array(((-5., -5., -5.), (5., 5., 5.))),
            'scale': scale, 'origin': (0., 0.), 'viewport': size, 'pan': (0., 0.),
            'yaw': -.55, 'elevation': .4}


class MaterialPreviewTests(unittest.TestCase):
    def test_depth_occludes_back_segment_regardless_of_input_order(self):
        near = np.array(((-3., -2., 0.), (3., -2., 0.)))
        far = np.array(((-3., 2., -1.5), (3., 2., 1.5)))
        first, _ = render_beads([(0, near), (1, far)], 1., .8, camera())
        reverse, _ = render_beads([(0, far), (1, near)], 1., .8, camera())
        only_near, _ = render_beads([(0, near)], 1., .8, camera())
        np.testing.assert_array_equal(np.asarray(first), np.asarray(reverse))
        point, _ = project_points(np.array(((0., -2., -.4),)), camera())
        x, y = np.rint(point[0]).astype(int)
        np.testing.assert_array_equal(np.asarray(first)[y, x], np.asarray(only_near)[y, x])
        self.assertEqual(np.asarray(first)[y, x, 3], 255)

    def test_line_width_has_world_units(self):
        path = np.array(((-3., 0., 0.), (3., 0., 0.)))
        narrow, _ = render_beads([(0, path)], .8, .2, camera('top'))
        wide, _ = render_beads([(0, path)], 1.6, .2, camera('top'))
        narrow_pixels = np.count_nonzero(np.asarray(narrow)[:, :, 3])
        wide_pixels = np.count_nonzero(np.asarray(wide)[:, :, 3])
        self.assertGreater(wide_pixels, narrow_pixels*1.8)
        self.assertLess(wide_pixels, narrow_pixels*2.2)

    def test_height_has_world_units_and_is_below_nozzle(self):
        path = np.array(((-3., 0., 1.), (3., 0., 1.)))
        short, _ = render_beads([(0, path)], 1., .2, camera())
        tall, _ = render_beads([(0, path)], 1., .6, camera())
        short_mask = np.asarray(short)[:, :, 3] > 0
        tall_mask = np.asarray(tall)[:, :, 3] > 0
        self.assertGreater(tall_mask.sum(), short_mask.sum()*2.5)
        # The larger height grows downward while the nozzle's top stays fixed.
        self.assertEqual(np.where(short_mask)[0].min(), np.where(tall_mask)[0].min())
        self.assertGreater(np.where(tall_mask)[0].max(), np.where(short_mask)[0].max())

    def test_every_turn_is_kept_at_lower_pixel_resolution(self):
        paths = [(k, np.array(((-3., 0., k*.2), (3., 0., k*.2)))) for k in range(40)]
        _picture, stats = render_beads(paths, 1., .2, camera(scale=15.), size=(100, 100))
        self.assertEqual(stats['turns'], 40)
        self.assertEqual(stats['segments'], 40)
        self.assertEqual(stats['dropped_turns'], 0)

    def test_adjacent_full_height_turns_have_no_artificial_front_gaps(self):
        paths = [(k, np.array(((-3., 0., (k+1)*.2), (3., 0., (k+1)*.2)))) for k in range(8)]
        picture, _ = render_beads(paths, 1., .2, camera(scale=50.))
        points, _ = project_points(np.array(((0., 0., .01), (0., 0., 1.59))), camera(scale=50.))
        x = int(points[0, 0])
        lo, hi = sorted(int(v) for v in points[:, 1])
        self.assertTrue(np.all(np.asarray(picture)[lo:hi+1, x, 3] == 255))

    def test_round_world_space_joins_fill_sharp_corner_wedges(self):
        path = np.array(((-2., 0., 0.), (0., 0., 0.), (0., 2., 0.)))
        picture, _ = render_beads([(0, path)], 1., .2, camera('top', scale=50.))
        point, _ = project_points(np.array(((.2, -.2, -.1),)), camera('top', scale=50.))
        x, y = np.rint(point[0]).astype(int)
        self.assertEqual(np.asarray(picture)[y, x, 3], 255)

    def test_progress_reveals_prefix(self):
        paths = [(k, np.array(((-3., 0., k*.5), (3., 0., k*.5)))) for k in range(8)]
        empty, zero = render_beads(paths, 1., .2, camera(), progress=0)
        partial, half = render_beads(paths, 1., .2, camera(), progress=.5)
        full, all_ = render_beads(paths, 1., .2, camera(), progress=1.)
        self.assertFalse(np.asarray(empty)[:, :, 3].any())
        self.assertEqual(zero['turns'], 0)
        self.assertEqual(half['turns'], 4)
        self.assertEqual(all_['turns'], 8)
        self.assertGreater(np.count_nonzero(np.asarray(full)[:, :, 3]),
                           np.count_nonzero(np.asarray(partial)[:, :, 3]))


if __name__ == '__main__':
    unittest.main()
