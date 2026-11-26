"""Check actionable limits and parity between fast preview and export validation."""
from pathlib import Path
import sys
import unittest
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'source'))
from vase_studio.weave import WeaveParams, validate, amp_limits
from vase_studio.parameter_feedback import field_keys
from test_adaptive_weave import ShapeModel


class ParameterFeedbackTests(unittest.TestCase):
    def test_amplitude_limit_identifies_the_actual_narrow_section(self):
        model = ShapeModel(radii=[30., 5., 30.])
        p = WeaveParams(n=8, amp=5.)
        issues, _, _ = validate(model, p, check_geometry=False)
        message = next(i.msg for i in issues if '计算硬上限' in i.msg)
        self.assertIn('第 2 层', message)
        self.assertIn('Z=0.400', message)
        self.assertIn('周长', message)
        self.assertIn('固定起伏', message)
        self.assertEqual(field_keys(message)[0], 'amp')

    def test_fast_and_full_validation_share_parameter_bounds(self):
        model = ShapeModel()
        p = WeaveParams(n=201, amp=.1, band_rows=41, band_shift=1.2,
                        band_shift_top=-.1, blend_turns=2., top_ramp_h=7.)
        fast = validate(model, p, check_geometry=False)[0]
        full = validate(model, p)[0]
        self.assertEqual([(i.level,i.msg) for i in fast], [(i.level,i.msg) for i in full])
        messages = '\n'.join(i.msg for i in fast)
        for expected in ('201', '41', '顶部错位', '带间错位', '换带过渡', '顶部渐出', '6.000'):
            self.assertIn(expected, messages)

    def test_cells_error_explains_calculated_maximum(self):
        issues, _, _ = validate(ShapeModel(radii=[5.]*5), WeaveParams(n=20, amp=.1), check_geometry=False)
        message = next(i.msg for i in issues if '单元宽度' in i.msg and i.level == 'error')
        self.assertIn('n 最多 15', message)
        self.assertIn('2.0 mm', message)
        self.assertIn('n', field_keys(message))

    def test_top_phase_nan_has_its_own_field(self):
        issues, _, _ = validate(ShapeModel(), WeaveParams(amp=.1, band_shift_top=float('nan')), check_geometry=False)
        message = next(i.msg for i in issues if '顶部错位' in i.msg)
        self.assertEqual(field_keys(message)[0], 'shift_top')

    def test_relative_mode_has_no_hidden_twenty_percent_preview_cap(self):
        model = ShapeModel()
        p = WeaveParams(n=3, amp_mode='relative', amp_ratio=.21, wave='triangle')
        self.assertGreater(amp_limits(model, p)[2], .21)
        issues, _, _ = validate(model, p, check_geometry=False)
        self.assertFalse([i.msg for i in issues if i.level == 'error'])

    def test_zone_temperature_and_parse_errors_locate_the_right_control(self):
        self.assertEqual(field_keys('过渡区 喷嘴温度 100℃ 超出推荐范围')[0], 't_noz:mid')
        self.assertIn('amp', field_keys('起伏幅度请输入数字'))
        self.assertEqual(field_keys('首层 打印速度 300 mm/s 超出上限')[0], 'spd:first')


if __name__ == '__main__':
    unittest.main(verbosity=2)
