"""Repaired models must survive the normal UI and portable GH export route."""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.gcode import generate
from vase_studio.gh_export import export_grasshopper
from vase_studio.gh_runtime import prepare_request, run_request
from vase_studio.model import VaseModel
from vase_studio.profiles import default_settings
from vase_studio.studio_ui import App
from vase_studio.weave import WeaveParams

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mesh_repair import shell, write_stl


def body(path):
    return Path(path).read_text(encoding='utf-8').split('; KERNEL_BODY_START\n', 1)[1].split('; KERNEL_BODY_END\n', 1)[0]


class RepairIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.path = self.folder / 'supplied-surface.stl'
        self.params = WeaveParams(amp_mode='none', amp=0., n=14, band_shift=.5,
                                  top_ramp_h=2., texture_frame='bed')
        self.settings = default_settings(printer='P2S', nozzle=.4, material='PLA',
            layer_h=.2, line_w=.42, continuous_wall=True, support_mode='off', min_loop_s=0.)
        self.settings.startup_mode = 'basic'

    def make_model(self, dirty=False):
        triangles = shell(True)
        triangles[:, :, 2] *= .4
        if dirty:
            extra = np.array([triangles[3], [triangles[3, 0]] * 3,
                              [[float('nan'), 0, 0]] * 3])
            triangles = np.concatenate((triangles, extra))
        write_stl(self.path, triangles)
        model = VaseModel(str(self.path), layer_height=.2, line_width=.42, unit='mm', repair=True)
        model.analyze()
        self.assertTrue(model.printable, model.errors)
        return model

    def test_repair_flag_and_raw_input_survive_relocated_gh_bundle(self):
        model = self.make_model(dirty=True)
        source_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        direct = self.folder / 'direct.gcode'
        stats = generate(model, self.params, str(direct), settings=self.settings)
        self.assertTrue(stats['continuity']['passed'])
        result = export_grasshopper(model, self.params, self.settings, self.folder / 'job.gh')
        bundle = Path(result['source_dir'])
        request = json.loads((bundle / 'request.json').read_text(encoding='utf-8'))
        self.assertIs(request['model']['repair'], True)
        self.assertEqual(request['model']['sha256'], source_hash)
        self.assertEqual(hashlib.sha256((bundle / 'input/model.stl').read_bytes()).hexdigest(), source_hash)
        self.assertEqual(body(direct), body(bundle / 'baseline/generated.gcode'))

        relocated = self.folder / 'moved-to-another-folder'
        shutil.copytree(bundle, relocated)
        process = subprocess.run([sys.executable, str(relocated / 'rebuild.py'), '--output', str(relocated / 'rebuilt')],
            cwd=self.folder, capture_output=True, text=True, timeout=60)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        rebuilt = json.loads((relocated / 'rebuilt/result.json').read_text(encoding='utf-8'))
        self.assertEqual(rebuilt['model_kind'], 'surface')
        self.assertEqual(body(direct), body(relocated / 'rebuilt/generated.gcode'))
        mesh = json.loads((relocated / 'rebuilt/mesh.json').read_text(encoding='utf-8'))
        np.testing.assert_allclose(mesh['triangles'], model.mesh.tris, rtol=0., atol=0.)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), source_hash)

    def test_rebuild_without_required_repair_is_rejected(self):
        model = self.make_model()
        request = prepare_request(model, self.params, self.settings, model_path=str(self.path))
        request['model']['repair'] = False
        path = self.folder / 'no-repair.json'
        path.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '模型检查未通过'):
            run_request(path, self.folder / 'invalid-output')

    def fake_app(self):
        app = App.__new__(App)
        app.busy = False
        app.model = None
        app._last_model_path = str(self.path)
        app._model_unit = 'mm'
        app.var_unit = MagicMock(get=lambda: 'mm')
        app.var_flat = MagicMock(get=lambda: '0')
        app.var_ramp = MagicMock(get=lambda: '0')
        app._printer_key = lambda: 'P2S'
        app._layer_h = lambda: .2
        app._line_w = lambda: .42
        app._nozzle = lambda: .4
        for name in ('preview', 'lbl_file', 'lbl_meta', 'lbl_validation', 'lbl_output'):
            setattr(app, name, MagicMock())
        for name in ('info_clear', 'set_busy', 'log', '_settings_error'):
            setattr(app, name, MagicMock())
        return app

    def test_failed_import_can_be_retried_with_repair(self):
        app = self.fake_app()
        with patch('vase_studio.studio_ui.threading.Thread') as thread:
            app.on_repair()
        self.assertEqual(thread.call_args.kwargs['args'][0], str(self.path))
        self.assertIs(thread.call_args.kwargs['args'][-1], True)
        thread.return_value.start.assert_called_once()

    def test_parameter_reanalysis_preserves_repair_and_resolved_unit(self):
        app = self.fake_app()
        app.model = MagicMock(path=str(self.path), repair_requested=True)
        app._model_unit = 'cm'
        with patch('vase_studio.studio_ui.threading.Thread') as thread:
            app._reanalyze()
        arguments = thread.call_args.kwargs['args']
        self.assertEqual(arguments[1], 'cm')
        self.assertIs(arguments[-1], True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
