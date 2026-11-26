"""Opaque Tk presentation must preserve transparent holes and camera grid."""
from pathlib import Path
import sys
import unittest

import numpy as np
from PIL import Image, ImageColor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'source'))
from vase_studio.preview import ToolpathPreview


def camera():
    return dict(view_name='top',center=np.zeros(3),
                bounds=np.array(((-2.,-2.,0.),(2.,2.,0.))),
                scale=10.,origin=(0.,0.),viewport=(101,101),pan=(7.,-9.),
                yaw=-.55,elevation=.4)


class PreviewCompositingTests(unittest.TestCase):
    def test_transparent_hole_and_partial_edge_keep_underlying_background(self):
        pixels=np.zeros((101,101,4),dtype=np.uint8)
        pixels[12:89,12:89]=(30,160,90,255)
        pixels[35:67,35:67]=(230,12,190,0)  # RGB garbage in a real alpha hole
        pixels[34,35:67]=(30,160,90,128)  # antialias edge, not a hard cutoff
        picture=Image.fromarray(pixels,'RGBA')
        blank=Image.new('RGBA',picture.size,(0,0,0,0))
        cam=camera()
        for view in ('top','front','perspective'):
            with self.subTest(view=view):
                cam['view_name']=view
                background=np.asarray(ToolpathPreview._compose_material_frame(blank,cam))
                actual=ToolpathPreview._compose_material_frame(picture,cam)
                self.assertEqual(actual.mode,'RGB')
                alpha=pixels[:,:,3:4].astype(float)/255.
                expected=np.rint(pixels[:,:,:3]*alpha+background*(1-alpha)).astype(np.uint8)
                self.assertLessEqual(np.abs(np.asarray(actual).astype(int)-expected).max(),1)
                np.testing.assert_array_equal(np.asarray(actual)[35:67,35:67],background[35:67,35:67])
                np.testing.assert_array_equal(np.asarray(actual)[20,20],pixels[20,20,:3])

    def test_grid_moves_with_camera_pan_in_opaque_frame(self):
        picture=Image.new('RGBA',(101,101),(0,0,0,0))
        cam=camera()
        actual=np.asarray(ToolpathPreview._compose_material_frame(picture,cam))
        grid=np.array(ImageColor.getrgb(ToolpathPreview.GRID_COLOR))
        background=np.array(ImageColor.getrgb(ToolpathPreview.BACKGROUND))
        # World origin in top projection: (width/2+7,height/2+4-9).
        # PIL rasterizes these .5 pixel coordinates to the containing pixel.
        np.testing.assert_array_equal(actual[45,57],grid)
        np.testing.assert_array_equal(actual[46,58],background)
        cam['pan']=(9.,-7.)
        moved=np.asarray(ToolpathPreview._compose_material_frame(picture,cam))
        np.testing.assert_array_equal(moved[47,59],grid)
        np.testing.assert_array_equal(moved[45,57],background)


if __name__=='__main__':
    unittest.main()
