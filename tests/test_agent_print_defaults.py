"""Independent MCP jobs must select one coherent nozzle/material preset."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
sys.path.insert(0, str(ROOT / 'tests'))
from check_agent_api import write_tube
from vase_studio.agent_api import StudioEngine
from vase_studio.profiles import default_settings


class AgentPrintDefaultsTests(unittest.TestCase):
    def test_nozzle_material_only_overrides_choose_complete_matching_preset(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tube.stl'
            write_tube(path)
            engine = StudioEngine()
            for printer in ('A1mini', 'A1', 'P2S'):
                for nozzle in (.4, .8):
                    for material in ('PLA', 'PETG', 'PLA-Translucent'):
                        with self.subTest(printer=printer, nozzle=nozzle, material=material):
                            result, model, _params, actual = engine.validate(str(path),
                                parameters={'amp_mode': 'none'},
                                printing={'printer': printer, 'nozzle': nozzle, 'material': material})
                            self.assertTrue(result['valid'], result['issues'])
                            expected = default_settings(printer, nozzle, material,
                                n_layers=model.n_layers, continuous_wall=True)
                            self.assertEqual(vars(actual), vars(expected))
                            self.assertEqual(model.line_width, .42 if nozzle == .4 else .82)
                            self.assertEqual(model.layer_height, .20 if nozzle == .4 else .32)

    def test_old_wide_setting_cannot_export_from_agent(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tube.stl'
            write_tube(path)
            engine = StudioEngine()
            result, _model, _params, _settings = engine.validate(str(path),
                parameters={'amp_mode': 'none'}, printing={'nozzle': .4, 'line_w': 1.})
            self.assertFalse(result['valid'])
            self.assertTrue(any(issue['source'] == 'printing' and issue['level'] == 'error'
                for issue in result['issues']))


if __name__ == '__main__':
    unittest.main()
