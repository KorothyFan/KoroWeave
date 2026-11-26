"""Real GPU calculation, cancellation and calibrated-slider UI smoke check."""
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import tempfile,sys,time,json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
from vase_studio.studio_ui import App
from vase_studio.model import VaseModel
from test_mesh_repair import shell,write_stl

with tempfile.TemporaryDirectory() as tmp,patch('vase_studio.studio_ui.install_file_drop',return_value=SimpleNamespace(supported=False,error='',close=lambda:None)):
    path=Path(tmp)/'shell.stl';write_stl(path,shell())
    model=VaseModel(str(path),unit='mm',layer_height=.2,line_width=.42);model.analyze()
    app=App();errors=[]
    app.root.report_callback_exception=lambda kind,error,tb:errors.append(str(error))
    try:
        app._on_model(model,unit='mm')
        app.var_amp.set('1.0');app.var_flat.set('0');app.var_ramp.set('0')
        app.var_continuous.set(True)
        before=app.var_shift.get()
        app.on_openness()
        assert app.busy,app.lbl_openness.cget('text')
        deadline=time.monotonic()+180
        while app.busy and time.monotonic()<deadline:
            app.root.update();time.sleep(.03)
        assert not app.busy,'openness worker timed out'
        r=app._openness_result
        assert r,app.lbl_openness.cget('text')
        assert app.var_shift.get()==before,'computation must not auto-apply'
        assert len(r['candidates'])>=40
        assert all(x['full_path_geometry_checked'] for x in r['finalists'])
        app.var_quick_mode.set('镂空倾向（计算）');app._sync_quick_texture()
        lo,hi=app._openness_range()
        assert hi>lo+1e-5,(lo,hi)
        out=ROOT/'ui-verification/openness';out.mkdir(parents=True,exist_ok=True)
        from PIL import ImageGrab
        def capture(window,name):
            window.attributes('-topmost',True);window.deiconify();window.lift()
            for _ in range(12):app.root.update();time.sleep(.03)
            x,y=window.winfo_rootx(),window.winfo_rooty()
            ImageGrab.grab(bbox=(x,y,x+window.winfo_width(),y+window.winfo_height())).save(out/name)
            window.attributes('-topmost',False)
        app._openness_window.withdraw()
        capture(app.root,'镂空控制条.png')
        capture(app._openness_window,'镂空计算结果.png')
        scores=[]
        for value in (0,25,50,75,100):
            app._apply_quick_texture('opening',value)
            p=app._read_params(model)
            found=min(r['candidates'],key=lambda x:abs(x['shift']-p.band_shift)+abs(x['amplitude']-p.amp))
            scores.append(found['mean_fraction'])
            assert app._openness_signature==app._openness_key()
        assert scores==sorted(scores),scores
        app.var_n.set('12')
        assert app._quick_scales[3].instate(('disabled',))
        assert '失效' in app.lbl_openness.cget('text')
        app._apply_openness()
        assert '不能应用' in app._openness_status.cget('text')
        app._openness_window.destroy()
        app.var_amp.set('.9');app.root.update()
        assert not errors,errors
        # Recompute and immediately cancel; a previous table must not survive.
        app.on_openness();assert app.busy
        app._openness_cancel.set()
        deadline=time.monotonic()+20
        while app.busy and time.monotonic()<deadline:app.root.update();time.sleep(.03)
        assert not app.busy and app._openness_result is None
        assert not errors,errors
        out=ROOT/'ui-verification/openness';out.mkdir(parents=True,exist_ok=True)
        (out/'result.json').write_text(json.dumps({'passed':True,'candidate_count':len(r['candidates']),
            'best':r['best'],'calibrated_slider_monotonic_scores':scores,'cancelled':True,'stale_rejected':True,
            'no_auto_apply':True,'callback_errors':errors},ensure_ascii=False,indent=2),encoding='utf-8')
        (out/'calculation.json').write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
        print('PASS: GPU joint scan, no auto apply, calibrated slider, stale result rejection and cancellation',flush=True)
    finally:app.close()
