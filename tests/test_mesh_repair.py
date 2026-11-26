"""Mesh cleanup must preserve intentional openings and reject broken paths."""
from pathlib import Path
import hashlib
import math
import struct
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.model import VaseModel
from vase_studio.stl import Mesh


def shell(irregular_rim=False):
    count = 48
    rings = []
    for z in (0., 5., 10., 15., 20.):
        ring = []
        for i in range(count):
            theta = 2 * math.pi * i / count
            zz = z + (.2 * math.sin(theta) if irregular_rim and z == 20. else 0.)
            ring.append((20 * math.cos(theta), 20 * math.sin(theta), zz))
        rings.append(ring)
    faces = []
    for a, b in zip(rings[:-1], rings[1:]):
        for i in range(count):
            j = (i + 1) % count
            faces.extend(((a[i], a[j], b[j]), (a[i], b[j], b[i])))
    return np.array(faces, dtype=np.float64)


def write_stl(path, triangles):
    with Path(path).open('wb') as stream:
        stream.write(b'mesh repair regression'.ljust(80, b'\0'))
        stream.write(struct.pack('<I', len(triangles)))
        for triangle in triangles:
            stream.write(struct.pack('<12fH', 0, 0, 0, *triangle.reshape(-1), 0))


class MeshRepairTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'input.stl'

    def model(self, triangles, repair=False):
        write_stl(self.path, triangles)
        model = VaseModel(str(self.path), layer_height=.4, unit='mm', repair=repair)
        model.analyze()
        return model

    def test_complete_open_shell_is_a_valid_single_wall_surface(self):
        model = self.model(shell())
        self.assertEqual(model.kind, 'surface')
        self.assertTrue(model.printable, model.errors)
        self.assertEqual(model.bottom_layers, 0)
        self.assertEqual(len(model.topology['boundary_loops']), 2)
        self.assertEqual(model.open_layers, 0)

    def test_cleanup_keeps_source_and_open_ports(self):
        faces = shell()
        faces[12] = faces[12, [0, 2, 1]]
        extra = np.array([faces[3], [faces[3, 0]] * 3, [[float('nan'), 0, 0]] * 3])
        dirty = np.concatenate((faces, extra))
        write_stl(self.path, dirty)
        original_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        model = VaseModel(str(self.path), layer_height=.4, unit='mm', repair=True)
        model.analyze()
        self.assertTrue(model.printable, model.errors)
        self.assertEqual(model.repair_report['removed_invalid_faces'], 1)
        self.assertEqual(model.repair_report['removed_degenerate_faces'], 1)
        self.assertEqual(model.repair_report['removed_duplicate_faces'], 1)
        self.assertGreater(model.repair_report['reoriented_faces'], 0)
        self.assertEqual(model.repair_report['holes_filled'], 0)
        self.assertEqual(len(model.topology['boundary_loops']), 2)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), original_hash)
        self.assertEqual(len(model.raw.tris), len(dirty))

    def test_small_vertex_crack_is_welded_in_mm(self):
        triangles = shell()
        triangles[0, 0, 0] += .00002
        model = self.model(triangles, repair=True)
        self.assertGreaterEqual(model.repair_report['welded_vertices'], 1)
        self.assertTrue(model.printable, model.errors)

    def test_internal_missing_face_is_not_filled(self):
        triangles = np.delete(shell(), 2 * 48 + 8, axis=0)
        model = self.model(triangles, repair=True)
        self.assertFalse(model.printable)
        self.assertGreater(model.open_layers, 0)
        self.assertEqual(model.repair_report['holes_filled'], 0)
        self.assertEqual(model.repair_report['trim_top_mm'], 0)

    def test_forked_nonmanifold_edge_still_fails(self):
        triangles = shell()
        a, b = triangles[100, :2]
        fork = np.array([a, b, (a + b) / 2 + np.array((3., 1., 1.))])
        model = self.model(np.concatenate((triangles, [fork])), repair=True)
        self.assertGreater(model.topology['nonmanifold_edges'], 0)
        self.assertFalse(model.printable)

    def test_irregular_end_rim_requires_explicit_repair_and_reports_trim(self):
        plain = self.model(shell(True))
        self.assertFalse(plain.printable)
        repaired = self.model(shell(True), repair=True)
        self.assertTrue(repaired.printable, repaired.errors)
        self.assertAlmostEqual(repaired.repair_report['trim_top_mm'], .4, places=4)
        self.assertAlmostEqual(repaired.height, 19.8, places=4)
        self.assertEqual(repaired.open_layers, 0)

    def test_point_touching_shells_remain_separate_components(self):
        one = shell()
        # Two shells touch along a vertical generator only at an exact vertex
        # coordinate; use a translated small triangle to isolate vertex contact.
        p = one[0, 0]
        separate = np.array([p, p + (1., 2., -1.), p + (2., 3., -1.)])
        mesh = Mesh(np.concatenate((one, [separate])))
        self.assertEqual(mesh.connected_components(), [len(one), 1])

    def test_short_malformed_surface_is_not_repaired_by_removing_most_of_height(self):
        faces = shell()
        faces[:, :, 2] *= .125
        bottom = faces[:, :, 2] == 0.
        top = faces[:, :, 2] == 2.5
        theta = np.arctan2(faces[:, :, 1], faces[:, :, 0])
        faces[:, :, 2][bottom] = (.4 + .4 * np.sin(theta))[bottom]
        faces[:, :, 2][top] = (2.1 + .4 * np.sin(theta))[top]
        model = self.model(faces, repair=True)
        self.assertFalse(model.printable)
        self.assertEqual(model.repair_report['trim_bottom_mm'], 0.)
        self.assertEqual(model.repair_report['trim_top_mm'], 0.)
        self.assertAlmostEqual(model.height, 2.5, places=5)

    def test_closed_component_orientation_has_positive_volume(self):
        vertices = np.array(((0., 0., 0.), (10., 0., 0.), (0., 10., 0.), (0., 0., 10.)))
        faces = vertices[np.array(((0, 1, 2), (0, 3, 1), (0, 2, 3), (1, 3, 2)))]
        faces[0] = faces[0, [0, 2, 1]]
        mesh, report = Mesh(faces).repaired()
        self.assertEqual(mesh.topology_report()['boundary_edges'], 0)
        signed = np.einsum('ij,ij->i', mesh.tris[:, 0], np.cross(mesh.tris[:, 1], mesh.tris[:, 2])).sum() / 6
        self.assertGreater(signed, 0)
        self.assertGreater(report['reoriented_faces'], 0)

    def test_actual_hourglass_surface_repairs_without_filling(self):
        import os
        fixture = os.environ.get('VASE_TEST_HOURGLASS_STL')
        if not fixture:
            self.skipTest('Set VASE_TEST_HOURGLASS_STL to run the optional supplied-model regression')
        path = Path(fixture)
        if not path.is_file():
            self.skipTest('Supplied hourglass fixture is unavailable on this machine')
        model = VaseModel(str(path), layer_height=.4, unit='mm', repair=True)
        model.analyze()
        self.assertEqual(model.kind, 'surface')
        self.assertTrue(model.printable, model.errors)
        self.assertEqual(model.open_layers, 0)
        self.assertAlmostEqual(model.repair_report['trim_top_mm'], .397621, places=5)
        self.assertEqual(model.repair_report['holes_filled'], 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
