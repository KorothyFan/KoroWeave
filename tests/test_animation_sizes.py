"""Real portrait media, symmetric export budgets and undistorted tall framing."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.animation_sizes import ASPECT_RATIOS, SIZE_LEVELS, preset_dimensions, validate_dimensions
from vase_studio.gcode_simulation import load_gcode
from vase_studio.simulation_animation import (
    available_formats,
    camera_at,
    export_animation,
    find_ffmpeg_exe,
    project_points,
    _fit_text,
    _font,
)


class AnimationSizeTests(unittest.TestCase):
    def sample(self, folder):
        path = Path(folder) / ('高耸模型_' + '极长文件名' * 16 + '.gcode')
        path.write_text('G90\nM83\nG92 X0 Y0 Z0 E0\n'
                        'G1 X10 Y0 Z0 E1 F600\nG1 X10 Y0 Z100 E1\n'
                        'G1 X0 Y0 Z100 E1\nG1 X0 Y0 Z0 E1\n', 'utf-8')
        return load_gcode(path)

    def test_presets_keep_ratios_and_short_side_in_both_orientations(self):
        for aspect, (x, y) in ASPECT_RATIOS.items():
            for level, short in SIZE_LEVELS.items():
                with self.subTest(aspect=aspect, level=level):
                    width, height = preset_dimensions(aspect, level)
                    self.assertEqual(min(width, height), short)
                    self.assertEqual(width * y, height * x)
                    self.assertEqual(validate_dimensions(width, height), (width, height))
        self.assertEqual(preset_dimensions('4:3 横版', '高清 · 短边1080'), (1440, 1080))
        self.assertEqual(preset_dimensions('3:4 竖版', '高清 · 短边1080'), (1080, 1440))
        self.assertEqual(preset_dimensions('9:16 竖版', '高清 · 短边1080'), (1080, 1920))

    def test_custom_dimensions_share_symmetric_pixel_budget(self):
        for size in ((2560, 1440), (1440, 2560), (1920, 1920), (1080, 1920)):
            self.assertEqual(validate_dimensions(*size), size)
        for size in ((2560, 1442), (1442, 2560), (239, 480), (480, 2562)):
            with self.subTest(size=size), self.assertRaises(ValueError):
                validate_dimensions(*size)
        for size in ((480.0, 640), (True, 640), ('480', 640)):
            with self.assertRaisesRegex(ValueError, '整数'):
                validate_dimensions(*size)
        with self.assertRaisesRegex(ValueError, '偶数'):
            validate_dimensions(243, 431, 'mp4')
        self.assertEqual(validate_dimensions(243, 431, 'gif'), (243, 431))

    def test_tall_model_fits_portrait_without_xy_stretch(self):
        bounds = np.array(((0., 0., 0.), (10., 5., 100.)))
        points = np.array(((0., 0., 0.), (10., 0., 0.), (0., 0., 100.)))
        for size in ((1440, 1080), (1080, 1440), (1080, 1920), (1440, 2560)):
            with self.subTest(size=size):
                screen = project_points(points, bounds, *size, view='front')
                self.assertTrue((screen >= 0).all())
                self.assertTrue((screen < np.array(size)).all())
                # One world millimetre has the same screen scale in X and Z.
                self.assertAlmostEqual(np.linalg.norm(screen[1] - screen[0]) / 10,
                                       np.linalg.norm(screen[2] - screen[0]) / 100)

    def test_measured_filename_fits_narrow_canvas(self):
        image = Image.new('RGB', (240, 426))
        draw = ImageDraw.Draw(image)
        font = _font(12)
        text = '高耸奖杯模型_' + '非常长的文件名' * 20 + '.gcode'
        clipped = _fit_text(draw, text, font, 208)
        self.assertTrue(clipped.endswith('…'))
        self.assertLessEqual(draw.textlength(clipped, font=font), 208)
        self.assertEqual(_fit_text(draw, 'short.gcode', font, 208), 'short.gcode')
        image.close()

    def test_centered_camera_rise_and_orbit_are_smooth_and_composable(self):
        start = camera_at(0, yaw=10, pan=(.1, .2), motion='orbit', orbit_degrees=80, rise_enabled=True, rise_percent=20)
        middle = camera_at(.5, yaw=10, pan=(.1, .2), motion='orbit', orbit_degrees=80, rise_enabled=True, rise_percent=20)
        end = camera_at(1, yaw=10, pan=(.1, .2), motion='orbit', orbit_degrees=80, rise_enabled=True, rise_percent=20)
        self.assertEqual([x['yaw'] for x in (start, middle, end)], [10, 50, 90])
        np.testing.assert_allclose([x['pan'] for x in (start, middle, end)], ((.1, .1), (.1, .2), (.1, .3)))
        self.assertEqual(start['fit_yaw'], end['fit_yaw'])
        step = 1.e-4
        near_start = camera_at(step, rise_enabled=True, rise_percent=20)
        self.assertLess(near_start['pan'][1] + .1, .2 * step / 100)
        self.assertEqual(camera_at(.7, yaw=10, rise_enabled=True)['yaw'], 10)
        self.assertAlmostEqual(camera_at(1, rise_enabled=True, rise_percent=-20)['pan'][1], -.1)

    def test_rise_independent_of_push_and_disabled_default(self):
        start = camera_at(0, motion='push', zoom=2, push_percent=25, rise_enabled=True, rise_percent=20)
        end = camera_at(1, motion='push', zoom=2, push_percent=25, rise_enabled=True, rise_percent=20)
        self.assertEqual((start['zoom'], end['zoom']), (2., 2.5))
        np.testing.assert_allclose((start['pan'][1], end['pan'][1]), (-.1, .1))
        self.assertEqual(camera_at(0, motion='push', pan=(.1,.2))['pan'], (.1,.2))
        self.assertEqual(camera_at(1, motion='push', pan=(.1,.2))['pan'], (.1,.2))
        with self.assertRaisesRegex(ValueError, '布尔'):
            camera_at(0, rise_enabled=1)

    def test_rising_camera_translates_image_without_deforming_path(self):
        bounds = np.array(((0., 0., 0.), (10., 5., 100.)))
        points = np.array(((0., 0., 0.), (10., 0., 0.), (0., 0., 100.)))
        before = points.copy()
        a = project_points(points, bounds, 1080, 1920, **camera_at(0, view='front', rise_enabled=True, rise_percent=20))
        b = project_points(points, bounds, 1080, 1920, **camera_at(1, view='front', rise_enabled=True, rise_percent=20))
        np.testing.assert_allclose(b - a, np.tile((0., 384.), (len(points), 1)))
        np.testing.assert_array_equal(before, points)

    def test_real_gif_keeps_custom_odd_portrait_size(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'portrait.gif'
            result = export_animation(self.sample(folder), output, width=243, height=431,
                                      duration_s=1, fps=2, view='front')
            with Image.open(output) as animation:
                self.assertEqual(animation.size, (243, 431))
                self.assertEqual(animation.n_frames, 2)
                first = np.asarray(animation.convert('RGB'))
                animation.seek(animation.n_frames - 1)
                last = np.asarray(animation.convert('RGB'))
                self.assertGreater(np.count_nonzero(first != last), 100)
            self.assertEqual(result['drawn_segments'], 4)

    def test_real_portrait_orbit_rise_keeps_geometry_and_camera_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            data = self.sample(folder)
            before = [(event.start, event.end) for event in data.events]
            output = Path(folder) / 'orbit-rise.gif'
            result = export_animation(data, output, width=270, height=480,
                                      duration_s=1, fps=3, motion='orbit',
                                      orbit_degrees=40, rise_enabled=True, rise_percent=20)
            with Image.open(output) as animation:
                self.assertEqual(animation.size, (270, 480))
                self.assertEqual(animation.n_frames, 3)
            self.assertEqual(before, [(event.start, event.end) for event in data.events])
            self.assertEqual(result['rise_percent'], 20.)
            self.assertIs(result['rise_enabled'], True)
            self.assertEqual(result['camera_start']['pan'][1], -.1)
            self.assertEqual(result['camera_end']['pan'][1], .1)
            self.assertAlmostEqual(result['camera_end']['yaw'] - result['camera_start']['yaw'], 40.)

    def test_real_fixed_motion_can_independently_rise_and_rejects_invalid_flags(self):
        with tempfile.TemporaryDirectory() as folder:
            data = self.sample(folder)
            output = Path(folder) / 'fixed-rise.gif'
            result = export_animation(data, output, width=270, height=480,
                                      duration_s=1, fps=3, motion='fixed', rise_enabled=True)
            self.assertEqual(result['motion'], 'fixed')
            self.assertIs(result['rise_enabled'], True)
            with Image.open(output) as animation:
                self.assertEqual(animation.n_frames, 3)
                self.assertEqual(animation.size, (270,480))
            for options, message in [({'rise_enabled':1}, '布尔'),
                                     ({'rise_percent':101}, '升降'),
                                     ({'rise_percent':float('nan')}, '有限'),
                                     ({'motion':'orbit_rise'}, '未知')]:
                with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                    export_animation(data, output, width=270, height=480, duration_s=1, fps=2, **options)

    def test_find_ffmpeg_exe_respects_env_and_frozen_mode_excludes_imageio(self):
        with tempfile.TemporaryDirectory() as folder:
            env_dir = Path(folder) / 'env_bin'
            env_dir.mkdir(parents=True, exist_ok=True)
            fake_ffmpeg = env_dir / 'ffmpeg.exe'
            fake_ffmpeg.write_bytes(b'dummy')
            with patch.dict(os.environ, {'VASE_FFMPEG_EXE': str(fake_ffmpeg)}, clear=False):
                self.assertEqual(Path(find_ffmpeg_exe()).resolve(), fake_ffmpeg.resolve())

            fake_frozen_exe = Path(folder) / 'app' / '启动 KoroWeave.exe'
            fake_frozen_exe.parent.mkdir(parents=True, exist_ok=True)
            fake_frozen_exe.write_bytes(b'')
            clean_env = {k: v for k, v in os.environ.items() if k not in ('VASE_FFMPEG_EXE', 'IMAGEIO_FFMPEG_EXE')}
            with patch.dict(os.environ, clean_env, clear=True), \
                 patch.object(sys, 'frozen', True, create=True), \
                 patch.object(sys, 'executable', str(fake_frozen_exe)), \
                 patch('vase_studio.simulation_animation.shutil.which', return_value=None):
                self.assertIsNone(find_ffmpeg_exe())
                self.assertEqual(available_formats(), ['gif'])
                with self.assertRaisesRegex(ValueError, 'FFmpeg'):
                    export_animation(self.sample(folder), Path(folder) / 'out.mp4',
                                     width=240, height=426, duration_s=1, fps=2)
                local_ffmpeg = fake_frozen_exe.parent / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
                local_ffmpeg.write_bytes(b'dummy')
                self.assertEqual(Path(find_ffmpeg_exe()).resolve(), local_ffmpeg.resolve())

    @unittest.skipUnless('mp4' in available_formats(), 'FFmpeg MP4 encoder unavailable')
    def test_real_mp4_has_requested_portrait_dimensions_and_progress(self):
        import imageio_ffmpeg
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'portrait.mp4'
            result = export_animation(self.sample(folder), output, width=270, height=480,
                                      duration_s=1, fps=2, view='front')
            reader = imageio_ffmpeg.read_frames(str(output), pix_fmt='rgb24')
            try:
                metadata = next(reader)
                self.assertEqual(metadata['size'], (270, 480))
                self.assertAlmostEqual(metadata['fps'], 2.)
                frames = list(reader)
            finally:
                reader.close()
            self.assertEqual(len(frames), 2)
            self.assertNotEqual(frames[0], frames[1])
            self.assertEqual(result['codec'], 'h264')


if __name__ == '__main__':
    unittest.main(verbosity=2)
