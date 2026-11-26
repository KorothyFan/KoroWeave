"""Model checks must distinguish topology cleanup from vase compatibility."""
from pathlib import Path
import math
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from vase_studio import slicer
from vase_studio.model import VaseModel
from vase_studio.stl import Mesh
from test_mesh_repair import shell, write_stl


def tube():
    outer = shell()
    inner = outer.copy()
    inner[:, :, :2] *= .9
    inner = inner[:, [0, 2, 1]]
    faces = [*outer, *inner]
    for z, bottom in ((0., True), (20., False)):
        for i in range(48):
            a, b = i*2*math.pi/48, ((i+1) % 48)*2*math.pi/48
            oa = np.array((20*math.cos(a), 20*math.sin(a), z))
            ob = np.array((20*math.cos(b), 20*math.sin(b), z))
            ia = np.array((18*math.cos(a), 18*math.sin(a), z))
            ib = np.array((18*math.cos(b), 18*math.sin(b), z))
            triangles = np.array(((oa, ob, ib), (oa, ib, ia)))
            if bottom:
                triangles = triangles[:, [0, 2, 1]]
            faces.extend(triangles)
    return np.array(faces)


class ModelDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'model.stl'

    def analyze(self, triangles):
        write_stl(self.path, triangles)
        model = VaseModel(str(self.path), unit='mm', layer_height=.2)
        model.analyze()
        return model

    def test_real_nested_walls_still_form_a_printable_tube(self):
        model = self.analyze(tube())
        self.assertEqual(model.kind, 'tube')
        self.assertTrue(model.printable, model.errors)
        self.assertTrue(model.wall_thickness_valid)
        self.assertTrue(all(layer['nested_pair'] for layer in model.layers))
        self.assertGreater(model.wall_thickness, 1.8)

    def test_parallel_ears_are_not_an_inner_wall_and_cannot_drop_a_part(self):
        left, right = shell(), shell()
        left[:, :, 0] -= 25.
        right[:, :, 0] += 25.
        model = self.analyze(np.concatenate((left, right)))
        self.assertEqual(model.kind, 'unsupported')
        self.assertFalse(model.printable)
        self.assertFalse(model.wall_thickness_valid)
        self.assertTrue(all(layer['inner'] is None for layer in model.layers))
        self.assertTrue(all(layer['n_outer'] == 2 for layer in model.layers))
        self.assertNotIn('壁厚：约 0.00', '\n'.join(model.summary_lines()))
        with self.assertRaisesRegex(ValueError, '不能仅取最大轮廓'):
            model.contour(0)

    def test_containment_rejects_chords_crossing_a_concave_boundary(self):
        outer = np.array(((0, 0), (6, 0), (6, 6), (4, 6), (4, 2), (2, 2), (2, 6), (0, 6)))
        child = np.array(((1, 1), (5, 1), (5, 5), (1, 5)))
        self.assertEqual(slicer.polygon_relation(outer, child), 'intersecting')
        touching = np.array(((0, 1), (1, 1), (1, 2), (0, 2)))
        self.assertEqual(slicer.polygon_relation(outer, touching), 'intersecting')

    def test_tiny_separate_part_cannot_be_hidden_by_area_filter(self):
        large, small = shell(), shell()
        small[:, :, :2] *= .005
        small[:, :, 0] += 30.
        model = self.analyze(np.concatenate((large, small)))
        self.assertEqual(model.kind, 'unsupported')
        self.assertFalse(model.printable)
        self.assertTrue(all(layer['small_outer_count'] == 1 for layer in model.layers))
        self.assertTrue(all(layer['n_outer'] == 2 for layer in model.layers))
        with self.assertRaisesRegex(ValueError, '不能仅取最大轮廓'):
            model.contour(0)

    def test_small_closed_tip_is_reported_as_filtered_not_as_zero_diameter(self):
        count = 48
        ring = np.array([(20*math.cos(i*2*math.pi/count), 20*math.sin(i*2*math.pi/count), 0.) for i in range(count)])
        apex = np.array((0., 0., 5.))
        faces = []
        for i in range(count):
            j = (i+1) % count
            faces.extend(((ring[i], ring[j], apex), ((0., 0., 0.), ring[j], ring[i])))
        model = self.analyze(np.array(faces))
        self.assertEqual(model.n_layers, 25)
        self.assertIn(24, model.tiny_section_layers)
        self.assertEqual(model.layers[-1]['n'], 0)
        self.assertGreater(model.layers[-1]['small_max_area'], 0.)
        self.assertFalse(model.printable)
        self.assertTrue(any('过滤阈值' in error and '并非直径为零' in error for error in model.errors))
        minimum = next(c for c in model.checks if '最细处直径' in c.name)
        self.assertNotIn('约 0.0 mm', minimum.detail)

    def test_new_disjoint_section_has_a_projected_island_diagnostic(self):
        square = lambda x, y, size: np.array(((x, y), (x+size, y), (x+size, y+size), (x, y+size)), dtype=float)
        def layer(polygons, z):
            loops = [{'pts': p, 'area': abs(slicer.signed_area(p))} for p in polygons]
            structure = slicer.classify_loop_relations(loops)
            return {'z': z, 'n_outer': structure['n_outer'], '_loops': loops,
                    '_outer_indices': structure['outer_indices']}
        rows = [layer([square(0, 0, 10)], .2),
                layer([square(0, 0, 10), square(20, 0, 2)], .4)]
        risks = VaseModel._find_projected_islands(rows)
        self.assertEqual(len(risks), 1)
        self.assertEqual(risks[0]['layer'], 2)
        self.assertAlmostEqual(risks[0]['z_mm'], .4)

    def test_duplicate_internal_flap_cleanup_rolls_back_new_open_edges(self):
        vertices = np.array(((0., 0., 0.), (10., 0., 0.), (0., 10., 0.), (0., 0., 10.)))
        tetra = vertices[np.array(((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)))]
        # A two-sided zero-thickness internal flap shares one exterior edge.
        # Deduplication alone would leave one open flap, making quality worse.
        flap = np.array((vertices[0], vertices[1], (4., 1., 1.)))
        triangles = np.concatenate((tetra, [flap, flap[[0, 2, 1]]]))
        original = Mesh(triangles)
        repaired, report = original.repaired()
        self.assertTrue(report['rolled_back'])
        self.assertFalse(report['accepted'])
        self.assertGreater(report['topology_candidate']['boundary_edges'], report['topology_before']['boundary_edges'])
        self.assertEqual(report['removed_duplicate_faces'], 0)
        self.assertEqual(report['candidate_cleanup']['removed_duplicate_faces'], 1)
        np.testing.assert_array_equal(repaired.tris, triangles)
        self.assertEqual(repaired.topology_report(), original.topology_report())


if __name__ == '__main__':
    unittest.main(verbosity=2)
