from pathlib import Path
import copy,sys,threading,unittest
from unittest.mock import patch
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from vase_studio.porosity_analysis import (candidate_values,refined_values,camera_windows,
    snapshot_contours,geometry_error,analyze_openness)
from vase_studio.quick_texture import quick_parameters
from vase_studio.weave import WeaveParams
from test_adaptive_weave import ShapeModel


class OpennessTests(unittest.TestCase):
    def model(self):
        m=ShapeModel(radii=[20.]*40);m.build=(256,256,256)
        return m

    def test_complete_phase_range_keeps_both_complements_and_endpoints(self):
        values=candidate_values(.57)
        for x in (0.,.48,.5,.52,.57,1.):self.assertIn(x,values)
        self.assertTrue(all(0<=v<=1 for v in values))

    def test_amplitude_slider_preserves_shift_and_gradient(self):
        p=WeaveParams(amp=.3,band_shift=.52,band_shift_top=.7)
        for value in (0,50,100):
            r=quick_parameters(self.model(),p,'amplitude',value)
            self.assertEqual((r.band_shift,r.band_shift_top),(.52,.7))
        self.assertEqual(p.amp,.3)

    def test_shift_slider_full_range_does_not_change_amplitude(self):
        p=WeaveParams(amp=.3)
        for value in (0,48,52,100):
            r=quick_parameters(self.model(),p,'shift',value)
            self.assertAlmostEqual(r.band_shift,value/100)
            self.assertEqual(r.amp,p.amp)

    def test_adaptive_camera_roi_rays_stay_in_sidewall(self):
        for radius,H in ((20.,32.),(65.,10.),(5.,200.)):
            m=ShapeModel(radii=[radius]*20,h=H/20)
            cs,_=snapshot_contours(m)
            for cam,_ in camera_windows(cs,m.layer_height,H):
                e=cam['elevation'];diag=2*radius*2**.5
                # Half ROI height plus worst XY-box Z drift leaves end margin.
                self.assertLess(.1*H+diag/2*np.tan(e),.5*H)

    def test_budget_and_cancellation_do_not_silently_drop_layers(self):
        m=self.model();event=threading.Event();event.set()
        with self.assertRaises(InterruptedError):snapshot_contours(m,event)
        with patch('vase_studio.porosity_analysis.MAX_POINTS',1):
            with self.assertRaisesRegex(ValueError,'预算'):snapshot_contours(m)

    def test_gradient_and_invalid_modes_are_explicitly_rejected(self):
        m=self.model()
        with self.assertRaisesRegex(ValueError,'渐变'):
            analyze_openness(m,WeaveParams(band_shift_top=.5),.42)
        with self.assertRaisesRegex(ValueError,'原始轮廓'):
            analyze_openness(m,WeaveParams(amp_mode='none'),.42)

    def test_bounds_and_actual_turn_fold_checked(self):
        outside=[(0,np.array(((0.,1.,.2),(1.,1.,.2))))]
        self.assertIn('范围',geometry_error(outside,(256,256,256),.42))
        cross=[(0,np.array(((1.,1.,.2),(3.,3.,.2),(1.,3.,.2),(3.,1.,.2),(4.,2.,.2))))]
        self.assertIn('自交',geometry_error(cross,(256,256,256),.42,full=True))


if __name__=='__main__':unittest.main()
