"""Exercise actual aspect/custom and independent-rise dialog controls; no printer."""
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import tempfile,sys,time,math,json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
from vase_studio.studio_ui import App
from vase_studio.simulator_ui import GcodeSimulator

def settle(root,seconds=.15):
    end=time.monotonic()+seconds
    while time.monotonic()<end:root.update();time.sleep(.01)

with tempfile.TemporaryDirectory() as folder,patch('vase_studio.studio_ui.install_file_drop',return_value=SimpleNamespace(supported=False,error='',close=lambda:None)):
    path=Path(folder)/'tall-cup.gcode'
    lines=['G90','M83','G92 X0 Y0 Z0 E0']
    for i in range(1201):
        z=i/12;angle=i*.12;r=9+4*math.cos(z*.05)
        lines.append(f'G1 X{30+r*math.cos(angle):.3f} Y{30+r*math.sin(angle):.3f} Z{z:.3f} E.05 F600')
    path.write_text('\n'.join(lines),'utf-8')
    app=App();app.root.withdraw();errors=[]
    app.root.report_callback_exception=lambda kind,error,tb:errors.append(str(error))
    sim=GcodeSimulator(app.root,sys.argv[1] if len(sys.argv)>1 else path)
    sim.withdraw()
    try:
        end=time.monotonic()+60
        while (sim.loading or sim.data is None) and time.monotonic()<end:settle(app.root,.03)
        assert sim.data and sim.selected_indices
        dlg=sim.animation_dialog();v=dlg.animation_values;c=dlg.animation_controls
        assert not dlg.animation_rise_enabled.get()
        assert c['rise_percent'].instate(('disabled',))
        assert tuple(c['motion'].cget('values'))==('固定镜头','缓慢环绕','轻微推进')
        sizes={}
        for ratio,size in [('16:9 横版',(1920,1080)),('4:3 横版',(1440,1080)),('1:1 方形',(1080,1080)),('3:4 竖版',(1080,1440)),('9:16 竖版',(1080,1920))]:
            v['aspect'].set(ratio);dlg.animation_refresh();settle(app.root)
            assert dlg.animation_size()==size
            w=dlg.animation_preview.canvas.winfo_width();h=dlg.animation_preview.canvas.winfo_height()
            assert abs(w/h-size[0]/size[1])<.02,(ratio,w,h)
            sizes[ratio]=dict(pixels=size,preview=(w,h))
        v['format'].set('GIF');settle(app.root)
        assert v['aspect'].get()=='9:16 竖版'
        assert dlg.animation_size()==(540,960)
        v['format'].set('MP4');v['aspect'].set('自定义像素')
        assert c['width'].instate(('!disabled',)) and c['resolution'].instate(('disabled',))
        v['width'].set('641');v['height'].set('1000');dlg.animation_refresh()
        with patch('vase_studio.simulator_ui.filedialog.asksaveasfilename') as picker:
            dlg.animation_save();assert not picker.called
        assert '偶数' in dlg.animation_error.cget('text')
        v['width'].set('');dlg.animation_refresh()
        assert '整数' in dlg.animation_error.cget('text')
        v['aspect'].set('16:9 横版');v['motion'].set('缓慢环绕')
        dlg.animation_rise_enabled.set(True);v['rise_percent'].set('20');dlg.animation_fit()
        assert c['rise_percent'].instate(('!disabled',))
        dlg.animation_timeline.set(0);dlg.animation_refresh()
        begin=dlg.animation_preview.camera_options()
        dlg.animation_timeline.set(100);dlg.animation_refresh()
        end=dlg.animation_preview.camera_options()
        assert abs(end['yaw']-begin['yaw']-60)<1e-6
        assert abs(end['pan'][1]-begin['pan'][1]-.2)<1e-6
        out=ROOT/'ui-verification/animation-canvas';out.mkdir(parents=True,exist_ok=True)
        from PIL import ImageGrab
        def capture(name):
            dlg.attributes('-topmost',True);dlg.lift();settle(app.root,.3)
            x,y=dlg.winfo_rootx(),dlg.winfo_rooty()
            ImageGrab.grab(bbox=(x,y,x+dlg.winfo_width(),y+dlg.winfo_height())).save(out/name)
        dlg.animation_timeline.set(50);dlg.animation_refresh();capture('横版环绕与独立上移.png')
        v['aspect'].set('9:16 竖版');dlg.animation_refresh();capture('竖版画幅.png')
        with patch.object(sim,'export_animation') as export,patch('vase_studio.simulator_ui.filedialog.asksaveasfilename',return_value=str(Path(folder)/'portrait.mp4')):
            dlg.animation_save()
            kw=export.call_args.kwargs
            assert (kw['width'],kw['height'])==(1080,1920)
            assert kw['motion']=='orbit' and kw['rise_enabled'] is True and kw['rise_percent']==20
        # A fresh dialog exposes the same rise option with fixed and push modes.
        dlg=sim.animation_dialog();v=dlg.animation_values
        v['motion'].set('轻微推进');dlg.animation_rise_enabled.set(True);dlg.animation_refresh()
        with patch.object(sim,'export_animation') as export,patch('vase_studio.simulator_ui.filedialog.asksaveasfilename',return_value=str(Path(folder)/'push.mp4')):
            dlg.animation_save();assert export.call_args.kwargs['motion']=='push' and export.call_args.kwargs['rise_enabled']
        assert not errors,errors
        (out/'result.json').write_text(json.dumps(dict(passed=True,sizes=sizes,independent_rise=True,
            orbit_and_rise=True,push_and_rise=True,invalid_custom_blocks_save=True,errors=errors),ensure_ascii=False,indent=2),'utf-8')
        print('PASS: actual aspect preview, custom validation, independent rise and export arguments')
    finally:sim.close();app.close()
