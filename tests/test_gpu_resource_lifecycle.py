"""GL failure/resize paths must not retain framebuffer or context storage."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

import moderngl
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from vase_studio.gpu_render import GpuBeadRenderer


class GpuResourceLifecycleTests(unittest.TestCase):
    def test_shader_failure_releases_context(self):
        context=SimpleNamespace(info={'GL_RENDERER':'test hardware'},
                                program=Mock(side_effect=RuntimeError('shader failure')),release=Mock())
        with patch('moderngl.create_standalone_context',return_value=context):
            with self.assertRaisesRegex(RuntimeError,'shader failure'):
                GpuBeadRenderer()
        context.release.assert_called_once()

    def test_quad_failure_releases_program_and_context(self):
        program=SimpleNamespace(release=Mock())
        context=SimpleNamespace(info={'GL_RENDERER':'test hardware'},program=Mock(return_value=program),
                                buffer=Mock(side_effect=RuntimeError('buffer failure')),release=Mock())
        with patch('moderngl.create_standalone_context',return_value=context):
            with self.assertRaisesRegex(RuntimeError,'buffer failure'):
                GpuBeadRenderer()
        program.release.assert_called_once()
        context.release.assert_called_once()

    def test_resize_and_close_release_color_and_depth_renderbuffers(self):
        try:renderer=GpuBeadRenderer()
        except Exception as error:self.skipTest('Hardware OpenGL unavailable: '+str(error))
        paths=[(0,np.array(((-2.,0.,.2),(2.,0.,.2))))]
        cam=dict(view_name='top',center=np.zeros(3),bounds=np.array(((-3.,-3.,0.),(3.,3.,1.))),
                 scale=20.,origin=(0.,0.),viewport=(200,200),pan=(0.,0.))
        def resources():
            frames=[renderer.frame,renderer.resolved]
            return frames+[attachment for frame in frames
                for attachment in (*frame.color_attachments,frame.depth_attachment) if attachment is not None]
        closed=False
        try:
            renderer.render(paths,1.,.2,cam)
            old=resources()
            renderer.render(paths,1.,.2,cam,size=(300,250))
            self.assertTrue(all(isinstance(item.mglo,moderngl.InvalidObject) for item in old))
            current=resources()
            renderer.close();closed=True
            self.assertTrue(all(isinstance(item.mglo,moderngl.InvalidObject) for item in current))
        finally:
            if not closed:renderer.close()


if __name__=='__main__':
    unittest.main()
