"""Internal, offline checks for the Windows release and its bundled resources.

Called by ``run.py --release-check OUTPUT_DIR``.  This creates actual GUI
objects, invokes the normal export buttons, and renders small animations.
It never connects to a printer or claims to solve a Grasshopper component.
"""
from pathlib import Path
import hashlib
import json
import math
import queue
import subprocess
import sys
import threading
import time
import traceback
import uuid
import zipfile
from unittest.mock import patch

import vase_studio
from vase_studio.studio_ui import App
from vase_studio.simulation_animation import available_formats, export_animation
from vase_studio.three_mf import read_gcode_bytes


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _body(path):
    return Path(path).read_text(encoding='utf-8').split('; KERNEL_BODY_START\n', 1)[1].split('; KERNEL_BODY_END\n', 1)[0]


def run_release_check(output_dir):
    """Write ``release-check-result.json`` and return a process exit status."""
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    run_folder = output / ('run-' + uuid.uuid4().hex[:10])
    run_folder.mkdir()
    report = {
        'passed': False,
        'scope': 'Actual Tk workbench, bundled resources, normal file exports and offline animation; no printer connection or GH component solving.',
        'version': vase_studio.__version__,
        'frozen': bool(getattr(sys, 'frozen', False)),
        'python': sys.version,
        'executable': sys.executable,
        'run_directory': str(run_folder),
        'checks': {},
    }
    started = time.monotonic()
    deadline = started + 240
    state = {'finished': False, 'stage': 'initialization', 'app': None,
             'baseline': None, 'animation_queue': queue.Queue(), 'mcp_queue': queue.Queue()}
    direct_gcode = run_folder / '课程样例.gcode'
    sliced_3mf = run_folder / '课程样例.gcode.3mf'
    definition = run_folder / '课程样例.gh'
    package = Path(vase_studio.__file__).resolve().parent
    resources = package.parent
    expected_sample = resources / '课程连续走线示例/P2S_0.4_PETG_连续单线_敞口容器3.gcode'

    def check(name, value=True):
        report['checks'][name] = value

    def log_snapshot():
        app = state['app']
        if app is not None and not app._closed:
            try:
                return app.txt_log.get('1.0', 'end')
            except Exception:
                pass
        return ''

    def finish(error=None, error_traceback=None):
        if state['finished']:
            return
        state['finished'] = True
        report['passed'] = error is None
        report['last_stage'] = state['stage']
        report['elapsed_seconds'] = round(time.monotonic() - started, 3)
        if error is not None:
            report['error'] = repr(error)
            report['traceback'] = error_traceback or traceback.format_exc()
        report['workbench_log'] = log_snapshot()
        app = state['app']
        if app is not None:
            try:
                app.close()
            except Exception as close_error:
                report['close_error'] = repr(close_error)

    def guard(action):
        if state['finished']:
            return
        try:
            if time.monotonic() > deadline:
                raise TimeoutError('Release check exceeded 240 seconds at ' + state['stage'])
            action()
        except Exception as error:
            finish(error)

    def later(action, delay=50):
        if not state['finished']:
            state['app'].root.after(delay, lambda: guard(action))

    def snapshot():
        app = state['app']
        return (id(app.model), vars(app._read_params(app.model)), vars(app._read_settings()))

    def unchanged():
        assert snapshot() == state['baseline'], 'Export/replay changed the workbench model or settings'
        assert state['app'].preview.point_count > 0, 'Original preview disappeared'

    def choose_export(button, destination):
        app = state['app']
        with patch('vase_studio.studio_ui.filedialog.asksaveasfilename', return_value=str(destination)):
            button.invoke()
        assert app.busy, 'Export did not start: ' + log_snapshot()
        assert app.btn_gen.instate(['disabled']) and app.btn_gh.instate(['disabled']) and app.btn_3mf.instate(['disabled'])

    def choose_3mf(destination):
        app=state['app']
        with patch('vase_studio.studio_ui.filedialog.asksaveasfilename',return_value=str(destination)) as save:
            app.btn_3mf.invoke()
            assert save.call_args.kwargs['defaultextension']=='.gcode.3mf'
            assert '切片任务' in save.call_args.kwargs['title']
        assert not hasattr(app,'menu_3mf'), 'Obsolete model export menu is still exposed'
        assert app.busy,'Sliced 3MF button export did not start: '+log_snapshot()
        assert app.btn_gen.instate(['disabled']) and app.btn_3mf.instate(['disabled'])

    def wait_model():
        app = state['app']
        if app.busy or app.model is None or app.preview.is_loading:
            later(wait_model)
            return
        assert app.model.printable and app.model.n_layers == 490
        assert Path(app.model.path) == resources / '示例模型/敞口容器3.stl'
        assert app.preview.point_count > 0
        assert app.var_continuous.get() is True
        from vase_studio.porosity_analysis import METHOD, candidate_values
        assert app.var_quick_mode.get() == '起伏＋错位（直接）'
        assert '镂空倾向（计算）' in app.cb_quick_mode.cget('values')
        assert {.48,.5,.52,1.}.issubset(candidate_values(.57))
        check('openness_modes_and_bundled_engine', METHOD)
        state['baseline'] = snapshot()
        assert state['baseline'][2]['support_mode'] == 'check', 'Default support mode must be check only'
        check('support_check_default', state['baseline'][2]['support_mode'])
        check('course_model_and_full_preview', {'layers': app.model.n_layers,
                                               'preview_points': app.preview.point_count})
        assert app.var_amp_mode.get() == '随截面缩放'
        assert app.var_amp_ratio.get() == '3.50'
        assert app.var_shift.get() == '0.50'
        assert app.var_render_mode.get() == '线材体积'
        assert app._read_settings().min_loop_s == 4.0
        amplitude = app._numeric_inputs[str(app.var_amp_ratio)]
        amplitude.event_generate('<<Increment>>')
        assert app.var_amp_ratio.get() == '3.60', app.var_amp_ratio.get()
        amplitude.event_generate('<<Decrement>>')
        assert app.var_amp_ratio.get() == '3.50', app.var_amp_ratio.get()
        amplitude.state(['disabled'])
        amplitude.event_generate('<<Increment>>')
        assert app.var_amp_ratio.get() == '3.50'
        amplitude.state(['!disabled'])
        check('numeric_arrows_decimal_step_and_disabled', {'controls': len(app._numeric_inputs)})
        current_model = app.model
        app.on_drop_files(())
        app.on_drop_files((str(resources / '课程连续走线示例'),))
        app.on_drop_files((str(resources / 'vase_studio/__init__.py'),))
        assert app.model is current_model and not app.busy, 'Rejected drop changed the current model'
        check('rejected_drops_preserve_model')
        state['stage']='mcp_stdio_and_live_bridge'
        from vase_studio.agent_bridge import client_configuration
        config=client_configuration()['mcpServers']['vase-studio']
        assert Path(config['command']).is_file(),config
        assert app._agent_bridge is not None,'Local MCP bridge failed to start'
        session_id=app._agent_bridge.session_id
        def mcp_check():
            try:
                requests=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-06-18'}},
                    {'jsonrpc':'2.0','id':2,'method':'tools/list'},
                    {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{
                        'name':'get_workbench_state','arguments':{'session_id':session_id}}}]
                completed=subprocess.run([config['command']]+config['args'],
                    input=''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in requests).encode('utf-8'),
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                assert completed.returncode==0,completed.stderr.decode('utf-8',errors='replace')
                replies=[json.loads(line) for line in completed.stdout.decode('utf-8').splitlines()]
                assert [r['id'] for r in replies]==[1,2,3],replies
                assert replies[0]['result']['serverInfo']['version']=='0.8.3'
                names={t['name'] for t in replies[1]['result']['tools']}
                assert {'apply_parameters','load_model','render_preview','export_gcode','export_3mf','set_preview','open_simulator'}<=names
                export_tool=next(t for t in replies[1]['result']['tools'] if t['name']=='export_3mf')
                kind_schema=export_tool['inputSchema']['properties']['kind']
                assert kind_schema['enum']==['sliced'] and kind_schema['default']=='sliced'
                response=replies[2]['result']
                assert not response['isError'],response
                live=response['structuredContent']
                assert live['session_id']==session_id and live['model']['sha256']==_sha(expected_sample.parent.parent/'示例模型/敞口容器3.stl')
                assert live['parameters']==state['baseline'][1] and live['printing']==state['baseline'][2]
                state['mcp_queue'].put(('done',{'command':config['command'],'tools':len(names),
                    'live_model_sha256':live['model']['sha256'],'version':live['version']}))
            except Exception as error:
                state['mcp_queue'].put(('error',(error,traceback.format_exc())))
        threading.Thread(target=mcp_check,daemon=True).start()
        later(wait_mcp)

    def wait_mcp():
        try:kind,value=state['mcp_queue'].get_nowait()
        except queue.Empty:
            later(wait_mcp);return
        if kind=='error':
            finish(value[0],value[1]);return
        check('mcp_stdio_and_live_workbench_bridge',value)
        unchanged()
        state['stage'] = 'gcode_export'
        choose_export(state['app'].btn_gen, direct_gcode)
        later(wait_gcode)

    def wait_gcode():
        app = state['app']
        if app.busy:
            later(wait_gcode)
            return
        assert direct_gcode.is_file() and Path(app.last_output).resolve() == direct_gcode.resolve(), log_snapshot()
        exported = direct_gcode.read_text(encoding='utf-8')
        assert exported.isascii()
        assert exported.startswith('; HEADER_BLOCK_START\n; BambuStudio-compatible; Vase Studio 0.8.3\n')
        assert '; printer_model = Bambu Lab P2S\n' in exported
        assert '; filament_map = 1\n' in exported
        assert exported.count('; CHANGE_LAYER\n') == app.model.n_layers
        assert '; LAYER_HEIGHT: ' in exported and '; LINE_WIDTH: ' in exported
        assert all(line in ('; FEATURE: Outer wall','; FEATURE: Custom') for line in exported.splitlines()
                   if line.startswith('; FEATURE: ')), 'Wall feature name is not a canonical viewer role'
        check('bambu_configuration_and_spiral_tags', {'producer': 'BambuStudio-compatible; Vase Studio',
                                                        'explicit_layers': app.model.n_layers})
        unchanged()
        check('normal_gcode_button_export', {'bytes': direct_gcode.stat().st_size,
                                           'sha256': _sha(direct_gcode)})
        state['stage']='sliced_3mf_export'
        choose_3mf(sliced_3mf)
        later(wait_sliced_3mf)

    def wait_sliced_3mf():
        app=state['app']
        if app.busy:
            later(wait_sliced_3mf);return
        assert sliced_3mf.is_file(),log_snapshot()
        assert Path(app.last_output).resolve()==sliced_3mf.resolve()
        assert '无需重新切片' in app.lbl_validation.cget('text')
        from vase_studio.three_mf import verify_sliced_3mf
        verification=verify_sliced_3mf(sliced_3mf,direct_gcode.read_bytes())
        assert verification['printer_model']=='Bambu Lab P2S'
        assert not hasattr(app,'btn_sliced_3mf'), 'Duplicate task export button'
        with zipfile.ZipFile(sliced_3mf) as archive:
            metadata=json.loads(archive.read('Metadata/vase_studio.json'))
            assert metadata['kind']=='sliced' and metadata['edition']=='正式发布版'
        # The normal playback button must open the newly exported task archive.
        replay=app.on_simulate();replay.withdraw()
        state['task_replay']=replay
        later(wait_task_replay)

    def wait_task_replay():
        app=state['app'];window=state['task_replay']
        if window.loading or window.data is None:
            later(wait_task_replay);return
        assert Path(window.data.path)==sliced_3mf
        assert window.data.has_model_scope and len(window.selected_indices)>100_000
        window.close()
        unchanged()
        check('normal_sliced_3mf_button_and_replay',{'bytes':sliced_3mf.stat().st_size,
            'sha256':_sha(sliced_3mf),'exact_gcode_preserved':True,'requires_reslicing':False})
        state['stage'] = 'gh_export'
        choose_export(app.btn_gh, definition)
        later(wait_gh)

    def wait_gh():
        app = state['app']
        if app.busy:
            later(wait_gh)
            return
        assert definition.is_file() and definition.stat().st_size > 1000, log_snapshot()
        generated = Path(app.last_output)
        assert generated.name == 'generated.gcode' and generated.is_file(), log_snapshot()
        bundle = generated.parent.parent
        manifest = json.loads((bundle / 'manifest.json').read_text(encoding='utf-8'))
        request = json.loads((bundle / 'request.json').read_text(encoding='utf-8'))
        assert manifest['definition_sha256'] == _sha(definition)
        assert (definition.parent / (definition.stem + '_GH完整源文件.zip')).is_file()
        assert manifest['baseline']['engine_sources_match_snapshot'] is True
        assert _body(direct_gcode) == _body(generated), 'GH task and normal export produced different model moves'
        assert request['settings'] == state['baseline'][2]
        assert request['texture'] == state['baseline'][1]
        support = manifest['baseline']['stats']['support']
        assert support['mode'] == 'check'
        assert support['heuristic'] is True and support['physical_validation'] is False
        assert support['turns_checked'] == app.model.n_layers - 1
        assert support['slowed_turns'] == 0, 'Check-only mode must preserve requested speed'
        assert all(row['speed_factor'] == 1. for row in support['rows'])
        assert support['risk_length_mm'] >= 0 and math.isfinite(support['risk_length_mm'])
        assert support['max_distance_mm'] >= 0 and math.isfinite(support['max_distance_mm'])
        assert '; support_mode =' not in direct_gcode.read_text(encoding='utf-8')
        assert (bundle / 'engine/vase_studio/bambu_gcode.py').is_file()
        assert (bundle / 'engine/vase_studio/support.py').is_file()
        check('default_support_stats_and_bundled_engine', {
            'mode': support['mode'], 'turns_checked': support['turns_checked'],
            'risk_turns': support['risk_turns'], 'slowed_turns': support['slowed_turns'],
            'severe_turns': support['severe_turns'], 'max_distance_mm': support['max_distance_mm'],
            'heuristic': support['heuristic'], 'physical_validation': support['physical_validation']})
        source_count = 0
        for entry in manifest['files']:
            bundled = bundle / entry['path']
            assert bundled.is_file() and _sha(bundled) == entry['sha256'], entry['path']
            prefix = 'engine/vase_studio/'
            if entry['path'].startswith(prefix):
                original = package / entry['path'][len(prefix):]
                assert original.is_file() and _sha(original) == _sha(bundled), entry['path']
                source_count += 1
        assert source_count >= 12
        assert '__version__ = "0.8.3"' in (bundle / 'engine/vase_studio/__init__.py').read_text(encoding='utf-8')
        unchanged()
        check('normal_gh_button_export_and_same_body', {'gh_bytes': definition.stat().st_size,
                                                       'bundled_engine_files': source_count,
                                                       'engine_source_hashes_match': True,
                                                       'editable_inputs_match_workbench': True})
        state['stage'] = 'simulator_generated_file'
        window = app.on_simulate()
        window.withdraw()
        state['window'] = window
        state['generated_gcode'] = generated
        later(wait_generated_replay)

    def wait_generated_replay():
        window = state['window']
        if window.loading or window.data is None:
            later(wait_generated_replay)
            return
        assert Path(window.data.path) == state['generated_gcode']
        assert window.data.has_model_scope and len(window.selected_indices) > 100_000
        window.restart()
        window.step(1)
        assert window.cursor == 1
        window.set_color('extrude', '#8a3c68')
        window.set_color('travel', '#2671a3')
        assert window.view.extrusion_color == '#8a3c68'
        assert window.view.travel_color == '#2671a3'
        unchanged()
        check('generated_file_replay_colors_and_single_step')
        state['stage'] = 'simulator_bundled_course_sample'
        window.open_sample()
        later(wait_sample_replay)

    def wait_sample_replay():
        window = state['window']
        if window.loading or window.data is None:
            later(wait_sample_replay)
            return
        assert Path(window.data.path) == expected_sample
        sample_text=expected_sample.read_text(encoding='utf-8')
        assert '; line_width = 0.42\n' in sample_text, 'Bundled sample retains old line width'
        assert '; outer_wall_line_width = 0.42\n' in sample_text
        assert '; nozzle_diameter = 0.4\n' in sample_text
        assert '; fan_max_speed = 90\n' in sample_text
        assert '; textured_plate_temp = 70\n' in sample_text
        assert sample_text.isascii()
        assert '; BambuStudio-compatible; Vase Studio 0.8.3\n' in sample_text
        assert all(line in ('; FEATURE: Outer wall','; FEATURE: Custom') for line in sample_text.splitlines()
                   if line.startswith('; FEATURE: ')), 'Bundled sample feature names are not canonical'
        assert sample_text.count('; FEATURE: Custom\n')==2, 'Bundled vendor scopes are missing'
        assert window.data.has_model_scope and len(window.selected_indices) > 100_000
        check('bundled_simulator_sample', {'selected_events': len(window.selected_indices),
            'line_width_mm':.42,'amp_ratio':.035,'sha256':_sha(expected_sample)})
        unchanged()
        formats = available_formats()
        assert 'gif' in formats, 'Missing GIF animation dependency: ' + repr(formats)
        if getattr(sys, 'frozen', False):
            app_root = Path(sys.executable).resolve().parent
            bundled_ffmpeg = [p for p in app_root.rglob('*') if p.is_file() and 'ffmpeg' in p.name.lower()]
            assert not bundled_ffmpeg, 'Portable release must not bundle FFmpeg binaries: ' + repr(bundled_ffmpeg)
        dialog=window.animation_dialog();dialog.withdraw()
        dialog.animation_values['aspect'].set('9:16 竖版')
        expected_size = (1080, 1920) if 'mp4' in formats else (540, 960)
        assert dialog.animation_size()==expected_size, (dialog.animation_size(), expected_size)
        dialog.animation_values['resolution'].set('高清 · 短边1080')
        assert dialog.animation_size()==(1080,1920)
        assert not dialog.animation_rise_enabled.get()
        assert tuple(dialog.animation_controls['motion'].cget('values'))==('固定镜头','缓慢环绕','轻微推进')
        dialog.animation_rise_enabled.set(True)
        dialog.animation_values['motion'].set('缓慢环绕')
        dialog.animation_refresh()
        assert dialog.animation_controls['rise_percent'].instate(['!disabled'])
        check('animation_portrait_and_independent_rise_controls')
        dialog.animation_close()
        state['stage'] = 'gif_and_mp4_export'
        data = window.data
        indices = list(window.selected_indices[:1000])

        def animations():
            try:
                results = {}
                export_extensions = ('gif', 'mp4') if 'mp4' in formats else ('gif',)
                for extension in export_extensions:
                    target = run_folder / ('路径生成.' + extension)
                    result = export_animation(data, target, event_indices=indices,
                        extrusion_color='#8a3c68', travel_color='#2671a3',
                        width=240, height=426, duration_s=1, fps=2,
                        motion='orbit',rise_enabled=True,rise_percent=20.)
                    assert target.is_file() and target.stat().st_size > 100
                    signature = target.read_bytes()[:12]
                    assert (signature[:6] in (b'GIF87a', b'GIF89a')) if extension == 'gif' else signature[4:8] == b'ftyp'
                    results[extension] = dict(result, bytes=target.stat().st_size, sha256=_sha(target))
                if 'mp4' not in formats:
                    results['mp4'] = {'skipped': True, 'reason': 'external_ffmpeg_not_installed'}
                state['animation_queue'].put(('done', results))
            except Exception as error:
                state['animation_queue'].put(('error', (error, traceback.format_exc())))
        threading.Thread(target=animations, daemon=True).start()
        later(wait_animations)

    def wait_animations():
        try:
            kind, value = state['animation_queue'].get_nowait()
        except queue.Empty:
            later(wait_animations)
            return
        if kind == 'error':
            finish(value[0], value[1])
            return
        unchanged()
        check('gif_and_mp4_export', value)
        state['window'].close()
        unchanged()
        check('closing_simulator_preserves_workbench')
        check('no_printer_operations')
        state['stage'] = 'complete'
        finish()

    try:
        assert vase_studio.__version__ == '0.8.3', vase_studio.__version__
        check('application_version', vase_studio.__version__)
        assert (resources / '示例模型/敞口容器3.stl').is_file()
        assert expected_sample.is_file()
        assert (package / 'machine_presets/manifest.json').is_file()
        assert (package / 'gh_component.py.txt').is_file()
        app = App()
        state['app'] = app
        assert all(not app.root.bind_class(name,'<MouseWheel>') for name in ('TSpinbox','Spinbox','TCombobox','TScale','Scale'))
        check('wheel_does_not_edit_parameter_classes')
        assert app._file_drop.supported, app._file_drop.error
        check('native_file_drop_registered', {'windows': len(app._file_drop._windows)})
        app.root.withdraw()
        assert '0.8.3' in app.root.title(), app.root.title()
        check('window_version', app.root.title())
        assert '正式发布版' in app.root.title()
        assert app.var_amp_mode.get()=='固定毫米幅度' and app.var_amp.get()=='1.90'
        assert app.var_shift.get()=='0.57' and app.var_texture_frame.get()=='固定于打印床'
        assert app.var_n.get()=='14' and app.var_rows.get()=='3' and app.var_wave.get()=='三角波'
        assert app.var_top_ramp.get()=='0.00' and app.var_blend.get()=='0.00'
        assert not app.var_shift_gradient.get()
        assert not hasattr(app,'menu_3mf')
        assert '3MF' in app.btn_3mf.cget('text')
        initial_printing=app._read_settings()
        assert (initial_printing.printer,initial_printing.nozzle,initial_printing.material)==('P2S',.4,'PETG')
        assert initial_printing.line_w==.42 and initial_printing.layer_h==.2
        assert initial_printing.trans_end==3 and initial_printing.fan=={'first':0.,'mid':0.,'other':90.}
        assert initial_printing.flow_multiplier==1. and initial_printing.continuous_wall and initial_printing.min_loop_s==4.
        check('cold_start_release_edition_and_initial_profile',{
            'edition':getattr(vase_studio,'__edition__',''),'amp_mode':'fixed','amp_mm':1.9,
            'band_shift_cell':.57,'texture_frame':'bed','line_width_mm':.42,'course_profile_is_separate':True})

        def tk_exception(exc_type, error, tb):
            finish(error, ''.join(traceback.format_exception(exc_type, error, tb)))
        app.root.report_callback_exception = tk_exception
        from vase_studio.studio_ui import COMBINATION_PRESETS
        from vase_studio.bambu_gcode import configuration
        from vase_studio.three_mf import _project
        assert len(COMBINATION_PRESETS) == 18
        material_checks = []
        for label,(printer,nozzle,material) in COMBINATION_PRESETS.items():
            if material != 'PLA-Translucent':
                continue
            app.var_preset.set(label)
            app._on_preset()
            selected = app._read_settings()
            assert selected.material == material and selected.startup_mode == 'vendor'
            config,_native = configuration(selected,0)
            assert _native and config['filament_ids']=='GFA17' and config['filament_type']=='PLA'
            assert config['filament_density']=='1.22' and config['filament_flow_ratio']=='0.98'
            assert _project(selected)['filament_ids']==['GFA17']
            material_checks.append([printer,nozzle,config['filament_settings_id']])
        check('translucent_six_real_ui_presets_and_export_metadata',material_checks)
        state['stage'] = 'course_model_load'
        app.on_course_sample()
        app.root.after(50, lambda: guard(wait_model))
        # Independent watchdog also covers stages that keep waiting for workers.
        app.root.after(241_000, lambda: finish(TimeoutError('Release check watchdog expired'), 'Timeout watchdog'))
        app.run()
        if not state['finished']:
            finish(RuntimeError('Workbench closed before the release check completed'), 'Premature close')
    except Exception as error:
        finish(error)
    finally:
        report['elapsed_seconds'] = round(time.monotonic() - started, 3)
        destination = output / 'release-check-result.json'
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        if sys.stdout is not None:
            print(json.dumps({'passed': report['passed'], 'report': str(destination),
                              'last_stage': report.get('last_stage')}, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python release_check.py OUTPUT_DIR')
    raise SystemExit(run_release_check(sys.argv[1]))
