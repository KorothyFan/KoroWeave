"""Audit real right-side preset controls in a hidden offline Tk workbench."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import math
import sys
import tkinter as tk
import traceback
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.profiles import (
    MATERIALS, MATERIAL_LABELS, PRINTER_LABELS, default_layer, default_settings,
    line_width_default, speed_range, validate_settings, OFFICIAL_MATERIALS,
)
from vase_studio.studio_ui import App, COMBINATION_PRESETS


def main():
    destination = ROOT / 'process-audit/ui-presets.json'
    destination.parent.mkdir(exist_ok=True)
    report = {'passed': False, 'scope': 'Hidden real Tk controls; no printer or physical print.',
              'checks': {}, 'callback_errors': []}
    original_tk, original_toplevel = tk.Tk, tk.Toplevel

    def hidden_root(*args, **kwargs):
        root = original_tk(*args, **kwargs)
        root.withdraw()
        root.report_callback_exception = lambda kind, error, trace: report['callback_errors'].append(str(error))
        return root

    def hidden_toplevel(*args, **kwargs):
        window = original_toplevel(*args, **kwargs)
        window.withdraw()
        return window

    app = None
    try:
        with patch('tkinter.Tk', hidden_root), patch('tkinter.Toplevel', hidden_toplevel), \
                patch('vase_studio.studio_ui.install_file_drop',
                      return_value=SimpleNamespace(supported=False, error='', close=lambda: None)):
            app = App()
            app.root.update_idletasks()
            assert app.root.state() == 'withdrawn'

            def pump():
                app.root.update()
                assert not report['callback_errors'], report['callback_errors']

            def select(widget, label):
                widget.set(label)
                widget.event_generate('<<ComboboxSelected>>')
                pump()

            def preset(printer='P2S', nozzle=.4, material='PETG'):
                label = next(label for label, values in COMBINATION_PRESETS.items()
                             if values == (printer, nozzle, material))
                select(app.cb_preset, label)

            def current():
                settings = app._read_settings()
                issues = [issue.msg for issue in validate_settings(settings, SimpleNamespace(n_layers=200))
                          if issue.level == 'error']
                assert not issues, issues
                cap = speed_range(settings.printer, settings.nozzle, settings.material,
                                  settings.layer_h, settings.line_w, settings.flow_multiplier)[1]
                assert all(speed <= cap + 1e-9 for speed in settings.speed.values()), (settings.speed, cap)
                return settings

            def calibration_controls(enabled):
                assert len(app._calibration_checks) == 2
                assert all(widget.instate(['disabled']) != enabled for widget in app._calibration_checks)

            initial = current()
            assert (initial.printer, initial.nozzle, initial.material, initial.layer_h, initial.line_w) == \
                   ('P2S', .4, 'PETG', .2, .42)
            assert initial.startup_mode == 'vendor'
            calibration_controls(True)
            report['checks']['cold_start'] = {'printer': initial.printer, 'nozzle': initial.nozzle,
                'material': initial.material, 'layer_h': initial.layer_h, 'line_w': initial.line_w,
                'startup_mode': initial.startup_mode}

            combinations = []
            for printer in ('A1mini', 'A1', 'P2S'):
                for nozzle in (.4, .8):
                    for material in OFFICIAL_MATERIALS:
                        preset(printer, nozzle, material)
                        settings = current()
                        assert (settings.printer, settings.nozzle, settings.material) == (printer, nozzle, material)
                        expected = default_settings(printer=printer, nozzle=nozzle, material=material)
                        assert settings.layer_h == default_layer(nozzle)
                        assert settings.line_w == line_width_default(nozzle)
                        assert settings.t_noz == expected.t_noz and settings.t_bed == expected.t_bed
                        assert settings.fan == expected.fan
                        assert settings.startup_mode == 'vendor'
                        assert settings.effective_flow_ratio == MATERIALS[material]['flow']
                        calibration_controls(True)
                        combinations.append({'printer': printer, 'nozzle': nozzle, 'material': material,
                            'layer_h': settings.layer_h, 'line_w': settings.line_w,
                            'nozzle_c': settings.t_noz['other'], 'bed_c': settings.t_bed['other'],
                            'effective_flow_ratio': settings.effective_flow_ratio,
                            'speeds_mm_s': settings.speed})
            assert len(COMBINATION_PRESETS) == len(combinations) == 18
            report['checks']['all_eighteen_combination_entries'] = combinations

            preset('A1mini', .4, 'PLA-Translucent')
            for printer, nozzle in (('A1mini', .8), ('A1', .8), ('P2S', .8), ('P2S', .4)):
                select(app.cb_printer, PRINTER_LABELS[printer])
                select(app.cb_nozzle, f'{nozzle:.1f}')
                assert current().material == 'PLA-Translucent'
                app.btn_reset_print.invoke()
                pump()
                assert current().material == 'PLA-Translucent'
                assert 'Bambu PLA Translucent' in app.var_preset.get()
            report['checks']['translucent_retained_on_printer_nozzle_and_reset'] = True

            preset()
            transitions = []
            for nozzle in (.8, .4, .8, .4):
                select(app.cb_nozzle, f'{nozzle:.1f}')
                settings = current()
                assert settings.line_w == (.82 if nozzle == .8 else .42)
                assert settings.layer_h == (.32 if nozzle == .8 else .2)
                assert settings.startup_mode == 'vendor'
                transitions.append({'nozzle': nozzle, 'line_w': settings.line_w, 'layer_h': settings.layer_h})
            report['checks']['default_nozzle_round_trips'] = transitions

            recovered = []
            for nozzle, invalid_width in ((.4, '1.00'), (.8, '2.00')):
                preset(nozzle=nozzle)
                app.var_lw.set(invalid_width)
                app.var_layer.set('9.99')
                app.btn_reset_print.invoke()
                pump()
                settings = current()
                assert settings.line_w == line_width_default(nozzle)
                assert settings.layer_h == default_layer(nozzle)
                assert app.var_lw.get() != invalid_width
                recovered.append({'nozzle': nozzle, 'rejected_old_width': invalid_width,
                                  'restored_width': settings.line_w, 'restored_height': settings.layer_h})
            report['checks']['reset_discards_old_wide_line_and_invalid_height'] = recovered

            preset(nozzle=.4)
            material_states = []
            for material in ('PLA', 'PETG', 'PLA', 'PETG'):
                app.var_lw.set('1.00')
                app.var_layer.set('9.99')
                select(app.cb_material, MATERIAL_LABELS[material])
                settings = current()
                expected = default_settings(material=material)
                assert settings.line_w == .42 and settings.layer_h == .2
                assert settings.t_noz == expected.t_noz and settings.t_bed == expected.t_bed
                assert settings.effective_flow_ratio == (.98 if material == 'PLA' else .95)
                app.var_flow.set('110')
                app._refresh_print_hints()
                assert math.isclose(app._read_settings().effective_flow_ratio,
                                    (.98 if material == 'PLA' else .95) * 1.1)
                assert f'{(.98 if material == "PLA" else .95) * 1.1:.3f}' in app.var_print_hint.get()
                material_states.append({'material': material, 'nozzle_c': settings.t_noz['other'],
                    'bed_c': settings.t_bed['other'], 'effective_ratio_at_110_percent':
                    app._read_settings().effective_flow_ratio})
            report['checks']['material_entry_repairs_geometry_and_updates_thermal_flow'] = material_states

            preset(nozzle=.4)
            for printer in ('A1', 'P2S'):
                app.var_lw.set('1.00')
                app.var_layer.set('9.99')
                select(app.cb_printer, PRINTER_LABELS[printer])
                settings = current()
                assert settings.printer == printer and settings.line_w == .42 and settings.layer_h == .2
            report['checks']['printer_entry_discards_invalid_geometry'] = True

            preset(printer='A1', nozzle=.8)
            app.var_layer.set('0.48')
            limits = []
            for printer, limit in (('A1', 8.), ('P2S', 10.), ('A1', 8.)):
                select(app.cb_printer, PRINTER_LABELS[printer])
                app.var_flow.set('300')
                for var in app.var_spd.values():
                    var.set('1000')
                app._on_layer()
                pump()
                settings = current()
                assert settings.layer_h == .48 and settings.line_w == .82
                for speed in settings.speed.values():
                    assert settings.flow_mm3(speed) <= limit + 1e-9
                field = app._numeric_inputs[str(app.var_spd['other'])]
                low, high = field._limits()
                app.var_spd['other'].set(str(high))
                field.event_generate('<<Increment>>')
                pump()
                arrow_value = float(app.var_spd['other'].get())
                backend_cap = speed_range(printer, .8, 'PETG', .48, .82, 3.)[1]
                assert arrow_value <= backend_cap + 1e-9
                assert settings.flow_mm3(arrow_value) <= limit + 1e-9
                assert arrow_value == math.floor((backend_cap + 1e-9) * 10.) / 10.
                limits.append({'printer': printer, 'limit_mm3_s': limit, 'multiplier': 3.,
                    'exact_speed_cap_mm_s': backend_cap, 'arrow_cap_mm_s': arrow_value,
                    'written_q_mm3_s': settings.flow_mm3(arrow_value)})
            report['checks']['printer_flow_boundary_clamp_and_arrow_do_not_round_up'] = limits

            preset()
            startup_states = []
            for nozzle in (.2, .4, .6, .8, .4):
                select(app.cb_nozzle, f'{nozzle:.1f}')
                settings = current()
                vendor = nozzle in (.4, .8)
                assert settings.startup_mode == ('vendor' if vendor else 'basic')
                calibration_controls(vendor)
                assert settings.line_w == line_width_default(nozzle)
                startup_states.append({'nozzle': nozzle, 'startup_mode': settings.startup_mode,
                                       'calibration_controls_enabled': vendor})
            report['checks']['nozzle_startup_modes_and_disabled_calibration'] = startup_states

            from test_bambu_compat import write_tube
            from vase_studio.model import VaseModel
            with tempfile.TemporaryDirectory() as folder, patch.object(app, '_apply_geometry') as apply_geometry:
                path=Path(folder)/'reset-tube.stl'
                write_tube(path)
                app.model=VaseModel(str(path),printer='P2S',layer_height=.2,unit='mm',line_width=.42)
                app.model.analyze()
                app.var_layer.set('0.28')
                app.var_lw.set('0.55')
                app.btn_reset_print.invoke()
                apply_geometry.assert_called_once_with()
                assert app._layer_h() == .2 and app._line_w() == .42
                app.model = None
                pump()
            report['checks']['reset_with_model_reapplies_geometry'] = True
            assert not report['callback_errors']
            report['passed'] = True
    except Exception as error:
        report['error'] = repr(error)
        report['traceback'] = traceback.format_exc()
        raise
    finally:
        if app is not None:
            app.model = None
            app.close()
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
                      'callback_errors': len(report['callback_errors']), 'result': str(destination)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
