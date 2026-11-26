"""Exercise HTTP -> queued Tk -> atomic live parameter updates offscreen."""
from pathlib import Path
import copy
import hashlib
import json
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import tkinter as tk

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
from check_agent_api import write_tube
from vase_studio.studio_ui import App
from vase_studio.agent_bridge import bridge_request,capture_state,same_values


def main():
    original_tk,original_toplevel=tk.Tk,tk.Toplevel
    failures=[]
    def hidden_root(*args,**kwargs):
        root=original_tk(*args,**kwargs);root.withdraw()
        root.report_callback_exception=lambda kind,error,trace:failures.append(str(error))
        return root
    def hidden_toplevel(*args,**kwargs):
        window=original_toplevel(*args,**kwargs);window.withdraw();return window
    with tempfile.TemporaryDirectory(prefix='vase-agent-live-') as folder, \
        patch('tkinter.Tk',hidden_root),patch('tkinter.Toplevel',hidden_toplevel), \
        patch('vase_studio.studio_ui.install_file_drop',return_value=SimpleNamespace(supported=False,error='',close=lambda:None)):
        path=Path(folder)/'tube.stl';write_tube(path)
        source=path.read_bytes();sha=hashlib.sha256(source).hexdigest()
        app=App();checks=[]
        try:
            assert app._agent_bridge is not None
            bridge=app._agent_bridge
            entry=json.loads(bridge.file.read_text(encoding='utf-8'))
            def pump_until(predicate,timeout=25):
                deadline=time.monotonic()+timeout
                while not predicate():
                    if time.monotonic()>deadline:raise TimeoutError('Tk bridge check timed out')
                    app.root.update();time.sleep(.005)
                app.root.update_idletasks()
            def rpc(method,args=None):
                result={}
                def worker():
                    try:result['value']=bridge_request(entry,method,args,timeout=30)
                    except Exception as error:result['error']=error
                thread=threading.Thread(target=worker,daemon=True);thread.start()
                pump_until(lambda:not thread.is_alive())
                if 'error' in result:raise result['error']
                return result['value']
            initial=rpc('get_state')
            assert initial['model'] is None
            accepted=rpc('load_model',{'model_path':str(path),'model_sha256':sha,'unit':'mm',
                'expected_revision':initial['revision']})
            assert accepted['accepted']
            pump_until(lambda:not app.busy)
            current=rpc('get_state')
            assert current['model']['sha256']==sha and current['analysis_options']['unit']=='mm'
            assert app.root.state()=='withdrawn'
            checks.append('authenticated_loopback_async_load_and_state')
            apply={'model_sha256':sha,'expected_revision':current['revision'],
                'parameters':{'n':16,'amp_ratio':.031,'band_shift':.42,'band_shift_top':.5,'blend_turns':.1},
                'printing':{'flow_multiplier':1.0123456789,'min_loop_s':4.123456789}}
            result=rpc('apply_parameters',apply)
            assert result['applied'],result
            current=result['state']
            assert current['parameters']['n']==16 and abs(current['parameters']['amp_ratio']-.031)<1e-12
            assert abs(current['printing']['flow_multiplier']-1.0123456789)<1e-12
            assert abs(current['printing']['min_loop_s']-4.123456789)<1e-12
            checks.append('all_parameter_groups_and_printing_precision_apply')
            unchanged=current['revision']
            invalid=rpc('apply_parameters',{'model_sha256':sha,'expected_revision':unchanged,'printing':{'t_noz':{'first':30}}})
            assert not invalid['applied']
            assert rpc('get_state')['revision']==unchanged
            for args in (
                {'model_sha256':'0'*64,'expected_revision':unchanged,'parameters':{'n':18}},
                {'model_sha256':sha,'expected_revision':initial['revision'],'parameters':{'n':18}},
                {'model_sha256':sha,'expected_revision':unchanged,'parameters':{'n':14.7}},
                {'model_sha256':sha,'expected_revision':unchanged,'parameters':{'flat_h':1}},
            ):
                try:rpc('apply_parameters',args)
                except ValueError:pass
                else:raise AssertionError('unsafe apply accepted: '+str(args))
                assert rpc('get_state')['revision']==unchanged
            app.set_busy(True)
            assert rpc('get_state')['busy']
            try:rpc('apply_parameters',{'model_sha256':sha,'expected_revision':unchanged,'parameters':{'n':18}})
            except ValueError:pass
            else:raise AssertionError('busy apply accepted')
            app.set_busy(False)
            checks.append('invalid_cold_extrusion_stale_hash_revision_busy_are_no_change')
            # Commit failures restore both print and texture values.
            with patch.object(app,'_show_model_info',side_effect=RuntimeError('injected rollback probe')):
                try:rpc('apply_parameters',{'model_sha256':sha,'expected_revision':unchanged,'parameters':{'n':18},'printing':{'flow_multiplier':1.03}})
                except ValueError:pass
                else:raise AssertionError('injected failure was not reported')
            assert rpc('get_state')['revision']==unchanged
            checks.append('atomic_rollback_on_ui_commit_failure')
            moved=rpc('set_preview',{'model_sha256':sha,'camera':{'yaw_degrees':40,'elevation_degrees':30,'zoom':1.1,'pan_x':12,'progress':.5},'render_mode':'lines'})
            assert abs(moved['preview']['yaw_degrees']-40)<1e-9 and moved['preview']['progress']==.5
            assert moved['preview']['render_mode']=='lines' and moved['revision']==unchanged
            checks.append('camera_progress_render_mode_without_print_changes')
            result=rpc('apply_parameters',{'model_sha256':sha,'expected_revision':unchanged,
                'printing':{'printer':'A1mini','layer_h':.24,'line_w':.9}})
            assert result['applied'],result
            assert app.model.printer=='A1mini' and app.model.layer_height==.24
            assert str(app.model.n_layers)+' 层' in app.lbl_meta.cget('text')
            checks.append('geometry_config_reanalysis_updates_model_and_header')
            # A disk edit after import cannot be treated as the loaded mesh.
            path.write_bytes(source+b'changed')
            try:rpc('get_state')
            except ValueError as error:assert '源 STL' in str(error)
            else:raise AssertionError('changed source was accepted')
            path.write_bytes(source)
            checks.append('loaded_bytes_identity_rejects_source_file_changes')
            app.on_mcp_help();app.root.update_idletasks()
            assert app._mcp_help_window.winfo_exists()
            checks.append('connection_window_and_configuration')
            assert not failures,failures
            registry=bridge.file
        finally:app.close()
        assert not registry.exists()
        print(json.dumps({'passed':True,'checks':checks,'tk_callback_errors':failures},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
