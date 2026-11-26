"""Behavioural checks for scale-aware relief, phase and shared emitted paths."""
from pathlib import Path
import json
import math
import sys
import tempfile
import unittest
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.weave import WeaveParams, validate, wave_value
from vase_studio.path_geometry import PreparedPath, turn_projection_intersects
from vase_studio.gcode import generate
from vase_studio.gcode_simulation import load_gcode
from vase_studio.profiles import default_settings


class ShapeModel:
    def __init__(self, radii=None, turns=None, twist=None, h=.2):
        self.layer_height = h
        radii = radii if radii is not None else np.full(30, 20.)
        self.n_layers, self.height = len(radii), len(radii)*h
        self.printer, self.kind, self.line_width = 'P2S', 'tube', .42
        self.name, self.path = 'parameter fixture.stl', 'parameter fixture.stl'
        self.printable, self.wall_thickness, self.bottom_layers = True, 0., 0
        self.solid_bottom_mm = 0.
        self.contours, self.layers = [], []
        t = np.linspace(0, 2*math.pi, 240, endpoint=False)
        for k, radius in enumerate(radii):
            rotation = 0. if twist is None else twist[k]
            r = radius * (1 + .12*np.cos(3*(t-rotation))) if twist is not None else radius+0*t
            Q = np.column_stack((128+r*np.cos(t), 128+r*np.sin(t)))
            edge = np.roll(Q, -1, axis=0)-np.roll(Q, 1, axis=0)
            N = np.column_stack((edge[:,1], -edge[:,0]))
            N /= np.linalg.norm(N, axis=1)[:,None]
            length = float(np.linalg.norm(np.roll(Q, -1, axis=0)-Q,axis=1).sum())
            self.contours.append((Q,N,length,length/len(Q)))
            self.layers.append(dict(z=self.layer_z(k),perimeter=length,area=math.pi*radius**2))
    def contour(self,k): return self.contours[k]
    def layer_z(self,k): return min((k+1)*self.layer_height,self.height-.01)
    def print_z(self,k): return min((k+1)*self.layer_height,self.height)
    def min_perimeter(self,from_layer=0): return min(L['perimeter'] for L in self.layers[from_layer:])


class AdaptiveWeaveTests(unittest.TestCase):
    def test_local_radius_and_rim(self):
        m=ShapeModel(radii=[30.,10.,30.])
        p=WeaveParams(amp_mode='relative',amp_ratio=.05)
        values=[p.amp_at(L['z'],m.layer_height,L['perimeter'],m.height) for L in m.layers]
        self.assertAlmostEqual(values[0]/values[1],3.,places=10)
        p.top_ramp_h=.2
        self.assertAlmostEqual(p.amp_at(m.height,m.layer_height,100,m.height),0.)
        self.assertLess(p.amplitude_range(m)[1],1.6)

    def test_accumulated_shift_and_boundary_continuity(self):
        p=WeaveParams(band_rows=3,band_shift=.1,band_shift_top=.9,blend_turns=.12)
        # h=1, H=12 -> boundary steps .3, .5, .7, .9; accumulated total 2.4.
        self.assertAlmostEqual(p.phase_at(12,1,12),-2.4)
        self.assertLess(abs(p.phase_at(6-1e-8,1,12)-p.phase_at(6+1e-8,1,12)),1e-6)
        before=p.phase_at(3-.12,1,12)
        halfway=p.phase_at(3-.06,1,12)
        after=p.phase_at(3,1,12)
        self.assertAlmostEqual(halfway,(before+after)/2,places=9)

    def test_follow_frame_tracks_rotation_without_circular_jumps(self):
        twists=np.linspace(0,math.radians(60),31)
        m=ShapeModel(radii=np.full(31,20.),twist=twists)
        p=WeaveParams(amp_mode='relative',texture_frame='follow')
        path=PreparedPath(m,p)
        # Marker follows 60 degrees = 1/6 of the same-shape perimeter.
        self.assertAlmostEqual(path.frame_offsets[-1],1/6,delta=.006)
        circle=PreparedPath(ShapeModel(),p)
        self.assertTrue(np.array_equal(circle.frame_offsets,np.zeros(circle.n_layers)))

    def test_continuous_base_evaluation_has_small_seam_step(self):
        m=ShapeModel(radii=[10.,20.,30.])
        path=PreparedPath(m,WeaveParams(amp_mode='none'))
        turn=path.turn(1)
        self.assertTrue(np.array_equal(turn[0],path.turn(0)[-1]))
        self.assertLess(np.linalg.norm(turn[1,:2]-turn[0,:2]),1.)
        self.assertTrue(np.array_equal(turn[-1],path.turn(2)[0]))
        self.assertGreater(turn[-1,0],turn[0,0]+9)

    def test_legacy_path_semantics_retained(self):
        m=ShapeModel(radii=[20.,21.,22.])
        p=WeaveParams(n=8,amp=.4,band_shift=.2)
        path=PreparedPath(m,p)
        self.assertFalse(p.continuous_geometry)
        turn=path.turn(1)
        expected=p.displace(m.contour(1)[0],m.contour(1)[1],m.layer_z(1),m.layer_height)
        np.testing.assert_array_equal(turn[1:,:2],np.roll(expected,-1,axis=0))

    def test_actual_open_turn_fold_check(self):
        self.assertTrue(turn_projection_intersects(np.array([[0.,0.],[2.,2.],[0.,2.],[2.,0.],[3.,0.]])))
        # No imaginary closing diagonal is inserted into an ordinary open arc.
        self.assertFalse(turn_projection_intersects(np.array([[0.,0.],[2.,0.],[2.,2.],[0.,2.],[-1.,1.]])))

    def test_emitted_gcode_matches_shared_geometry_and_loop_time(self):
        m=ShapeModel(radii=np.linspace(12.,15.,30),twist=np.linspace(0,.3,30))
        p=WeaveParams(n=12,amp_mode='relative',amp_ratio=.05,texture_frame='follow',
                      band_shift=.5,band_shift_top=.3,top_ramp_h=.6,blend_turns=.12)
        errors=[i.msg for i in validate(m,p)[0] if i.level=='error']
        self.assertEqual(errors,[])
        settings=default_settings(printer=m.printer,layer_h=m.layer_height,line_w=m.line_width,
                                  n_layers=m.n_layers,continuous_wall=True,min_loop_s=8.)
        settings.startup_mode='basic'
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'fixture.gcode'
            stats=generate(m,p,str(output),settings=settings)
            data=load_gcode(str(output))
            text=output.read_text(encoding='utf-8')
            self.assertTrue(stats['continuity']['passed'])
            self.assertGreater(stats['loop_time_limited_turns'],0)
            self.assertIn('; HEADER_BLOCK_START',text)
            self.assertIn('; CONFIG_BLOCK_START',text)
            wall_start=text.splitlines().index('; WALL_PATH_START')+1
            wall_end=text.splitlines().index('; WALL_PATH_END')+1
            moves=[e for e in data.events if wall_start<e.line_number<wall_end and e.kind=='extrude' and e.start!=e.end]
            expected=np.vstack([PreparedPath(m,p).turn(k)[1:] for k in range(m.n_layers)])
            actual=np.asarray([e.end for e in moves])
            self.assertEqual(actual.shape,expected.shape)
            rounded=np.array([[round(float(v),3) for v in point] for point in expected])
            np.testing.assert_array_equal(actual,rounded)
            for layer in range(1,m.n_layers+1):
                events=[e for e in moves if e.layer==layer-1]
                if not events: continue
                seconds=sum(e.duration_s or 0 for e in events)
                self.assertGreaterEqual(seconds,7.99)


if __name__=='__main__':
    unittest.main(verbosity=2)
