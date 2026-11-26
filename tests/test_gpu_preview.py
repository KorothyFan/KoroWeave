"""Hardware-preview invariants: visibility, dimensions and cache invalidation."""
from pathlib import Path
import sys
import unittest
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from vase_studio.gpu_render import GpuBeadRenderer
from vase_studio.bead_render import render_beads, project_points


def camera(view='front',scale=30.):
    return dict(view_name=view,center=np.zeros(3),bounds=np.array(((-5.,-5.,-5.),(5.,5.,5.))),
                scale=scale,origin=(0.,0.),viewport=(320,320),pan=(0.,0.),yaw=-.55,elevation=.4)


class GpuPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.renderer=GpuBeadRenderer()
        except Exception as error:
            raise unittest.SkipTest('Hardware OpenGL unavailable: '+str(error))

    @classmethod
    def tearDownClass(cls):
        cls.renderer.close()

    def test_occlusion_is_independent_of_draw_order(self):
        near=np.array(((-3.,-2.,0.),(3.,-2.,0.)))
        far=np.array(((-3.,2.,-1.5),(3.,2.,1.5)))
        first,_=self.renderer.render([(0,near),(1,far)],1.,.8,camera())
        reverse,_=self.renderer.render([(0,far),(1,near)],1.,.8,camera())
        only,_=self.renderer.render([(0,near)],1.,.8,camera())
        np.testing.assert_array_equal(np.asarray(first),np.asarray(reverse))
        xy,_=project_points(np.array(((0.,-2.,-.4),)),camera())
        x,y=np.rint(xy[0]).astype(int)
        np.testing.assert_array_equal(np.asarray(first)[y,x],np.asarray(only)[y,x])

    def test_camera_progress_and_dimensions_reuse_uploaded_geometry(self):
        paths=[(k,np.array(((-3.,0.,k*.2),(3.,0.,k*.2)))) for k in range(40)]
        _,first=self.renderer.render(paths,1.,.2,camera())
        cam=camera('perspective'); cam['yaw']+=.3
        _,last=self.renderer.render(paths,1.5,.3,cam,progress=.5,size=(480,360))
        self.assertEqual(first['geometry_builds'],last['geometry_builds'])
        self.assertFalse(last['geometry_rebuilt'])
        self.assertEqual(last['turns'],20)
        self.assertEqual(last['segments'],20)
        self.assertEqual(last['dropped_turns'],0)
        _,changed=self.renderer.render(list(paths),1.5,.3,cam)
        self.assertEqual(changed['geometry_builds'],first['geometry_builds']+1)

    def test_backward_seek_has_no_future_geometry(self):
        paths=[(k,np.array(((-3.,0.,k*.5),(3.,0.,k*.5)))) for k in range(8)]
        self.renderer.render(paths,1.,.2,camera(),progress=1.)
        partial,_=self.renderer.render(paths,1.,.2,camera(),progress=.5)
        prefix,_=self.renderer.render(paths[:4],1.,.2,camera())
        np.testing.assert_array_equal(np.asarray(partial),np.asarray(prefix))
        empty,_=self.renderer.render(paths,1.,.2,camera(),progress=0.)
        self.assertFalse(np.asarray(empty)[:,:,3].any())

    def test_nozzle_top_and_nominal_height(self):
        paths=[(0,np.array(((-3.,0.,1.),(3.,0.,1.))))]
        short,_=self.renderer.render(paths,1.,.2,camera())
        tall,_=self.renderer.render(paths,1.,.6,camera())
        a=np.asarray(short)[:,:,3]>127; b=np.asarray(tall)[:,:,3]>127
        self.assertGreater(b.sum(),a.sum()*2.5)
        self.assertLessEqual(abs(np.where(a)[0].min()-np.where(b)[0].min()),1)
        self.assertGreater(np.where(b)[0].max(),np.where(a)[0].max())

    def test_cpu_and_gpu_cover_same_world_geometry(self):
        p=np.array(((-2.,0.,0.),(0.,0.,0.),(0.,2.,.2),(2.,2.,.4)))
        for view in ('front','top','perspective'):
            with self.subTest(view=view):
                gpu,_=self.renderer.render([(0,p)],1.,.2,camera(view,50.))
                cpu,_=render_beads([(0,p)],1.,.2,camera(view,50.))
                a=np.asarray(gpu)[:,:,3]>127; b=np.asarray(cpu)[:,:,3]>127
                overlap=(a&b).sum()/max(1,(a|b).sum())
                self.assertGreater(overlap,.97)


if __name__=='__main__':
    unittest.main()
