from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import tempfile,sys,time,json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
from vase_studio.quick_texture import quick_parameters,amplitude_band
from vase_studio.weave import WeaveParams,validate
from test_adaptive_weave import ShapeModel
from test_mesh_repair import shell,write_stl
from vase_studio.model import VaseModel
from vase_studio.studio_ui import App

for mode in ('fixed','relative'):
    for radius in (5.,20.,50.):
        model=ShapeModel(radii=[radius]*30)
        p=WeaveParams(amp_mode=mode,flat_h=0,ramp_h=0)
        counts=[]
        for t in (0,25,50,75,100):
            q=quick_parameters(model,p,'density',t);counts.append(q.n)
            amplitudes=[]
            for o in (0,25,50,75,100):
                r=quick_parameters(model,q,'opening',o)
                assert not [i.msg for i in validate(model,r,check_geometry=False)[0] if i.level=='error']
                amplitudes.append(r.amp_ratio if mode=='relative' else r.amp)
                assert r.band_shift==q.band_shift and r.band_shift_top==q.band_shift_top
            assert amplitudes==sorted(amplitudes)
        assert counts==sorted(counts)
with tempfile.TemporaryDirectory() as tmp, patch('vase_studio.studio_ui.install_file_drop',return_value=SimpleNamespace(supported=False,error='',close=lambda:None)):
    path=Path(tmp)/'shell.stl';write_stl(path,shell())
    app=App()
    try:
        assert all(s.instate(('disabled',)) for s in app._quick_scales)
        app.model=VaseModel(str(path),unit='mm',printer='P2S',layer_height=.2,line_width=.42)
        app.model.analyze()
        app._on_model(app.model,unit='mm')
        app.var_flat.set('0');app.var_ramp.set('0');app.var_amp_mode.set('固定毫米幅度')
        app.preview.set_model(app.model);app._set_actions()
        app._apply_quick_texture('density',20)
        n=int(app.var_n.get());app._apply_quick_texture('density',90)
        assert int(app.var_n.get())>=n
        app.var_shift_gradient.set(True)
        app._apply_quick_texture('amplitude',80)
        assert app.var_shift.get()!='0.400' and app.var_shift_gradient.get()
        app.var_shift_gradient.set(False)
        app._apply_quick_texture('shift',52)
        assert app.var_shift.get()=='0.520'
        app._update_preview()
        assert '预览已更新' in app.lbl_validation.cget('text'),app.lbl_validation.cget('text')
        app.var_n.set('12');assert '12 单元' in app._quick_labels['density'].cget('text')
        app.var_amp_mode.set('保留原始轮廓');assert all(s.instate(('disabled',)) for s in app._quick_scales)
        app.var_amp_mode.set('固定毫米幅度');app._apply_quick_texture('amplitude',75);app._update_preview()
        app.root.geometry('1280x860+20+20');app.root.attributes('-topmost',True);app.root.lift()
        for _ in range(20):app.root.update();time.sleep(.03)
        from PIL import ImageGrab
        x,y=app.root.winfo_rootx(),app.root.winfo_rooty()
        out=ROOT/'ui-verification/quick-texture';out.mkdir(parents=True,exist_ok=True)
        ImageGrab.grab(bbox=(x,y,x+app.root.winfo_width(),y+app.root.winfo_height())).save(out/'直观调节.png')
        print('PASS: 150 model/mode/slider combinations; real UI linkage, manual edits, disabled states, preview recovery')
    finally:app.close()
