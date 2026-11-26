"""Real Tk wheel regression: scroll/zoom work without changing parameters."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys,time,tempfile,json,tkinter as tk
from tkinter import ttk
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
from vase_studio.studio_ui import App
from vase_studio.simulator_ui import GcodeSimulator

def settle(root):
    for _ in range(8):root.update();time.sleep(.01)

with patch('vase_studio.studio_ui.install_file_drop',return_value=SimpleNamespace(supported=False,error='',close=lambda:None)),tempfile.TemporaryDirectory() as folder:
    app=App();errors=[]
    app.root.report_callback_exception=lambda kind,error,tb:errors.append(str(error))
    sim=None
    try:
        settle(app.root)
        classes=('TSpinbox','Spinbox','TCombobox','TScale','Scale')
        assert all(not app.root.bind_class(c,'<MouseWheel>') for c in classes)
        # Route wheel over a real readonly field into its existing sidebar.
        combo=app.cb_wave;before=combo.get();canvas=app._sidebar_canvases[0]
        canvas.yview_moveto(0);settle(app.root);scroll_before=canvas.yview()
        combo.event_generate('<MouseWheel>',delta=-120,x=2,y=2,
            rootx=combo.winfo_rootx()+2,rooty=combo.winfo_rooty()+2)
        settle(app.root)
        assert combo.get()==before
        assert canvas.yview()[0]>scroll_before[0],(scroll_before,canvas.yview())
        # A new plain spinbox and combo inherit the policy without per-widget
        # opt-in; focus does not re-enable the Tcl wheel binding.
        test=tk.Toplevel(app.root)
        number=tk.StringVar(test,'640');choice=tk.StringVar(test,'720')
        spin=ttk.Spinbox(test,textvariable=number,from_=240,to=2560,increment=2)
        cb=ttk.Combobox(test,textvariable=choice,values=('540','720','1080'),state='readonly')
        spin.pack();cb.pack();settle(app.root)
        for widget,var in [(spin,number),(cb,choice)]:
            before=var.get();widget.focus_force()
            for sequence in ('<MouseWheel>','<Shift-MouseWheel>','<Control-MouseWheel>'):
                for delta in (-240,-120,120,240):widget.event_generate(sequence,delta=delta)
            settle(app.root);assert var.get()==before,(widget,var.get())
        spin.event_generate('<<Increment>>');settle(app.root);assert number.get()=='642'
        spin.event_generate('<<Decrement>>');settle(app.root);assert number.get()=='640'
        cb.event_generate('<Down>');settle(app.root);cb.event_generate('<Escape>')
        test.destroy()
        path=Path(folder)/'path.gcode';path.write_text('G90\nM83\nG92 X0 Y0 Z0 E0\nG1 X10 Y0 Z0 E1\nG1 X10 Y10 Z10 E1\n','utf-8')
        sim=GcodeSimulator(app.root,path)
        deadline=time.monotonic()+10
        while (sim.loading or sim.data is None) and time.monotonic()<deadline:settle(app.root)
        assert sim.data
        dlg=sim.animation_dialog();dlg.animation_values['aspect'].set('自定义像素')
        settle(app.root)
        for key in ('width','height'):
            control=dlg.animation_controls[key];var=dlg.animation_values[key];before=var.get()
            for delta in (-120,120):control.event_generate('<MouseWheel>',delta=delta)
            settle(app.root);assert var.get()==before
        dlg.animation_close()
        # The canvas still owns its zoom binding.
        zoom=sim.view.zoom
        sim.view.canvas.event_generate('<MouseWheel>',delta=120)
        settle(app.root);assert sim.view.zoom!=zoom
        assert not errors,errors
        out=ROOT/'ui-verification/wheel';out.mkdir(parents=True,exist_ok=True)
        from PIL import ImageGrab
        app.root.lift();settle(app.root)
        x,y=app.root.winfo_rootx(),app.root.winfo_rooty()
        ImageGrab.grab(bbox=(x,y,x+app.root.winfo_width(),y+app.root.winfo_height())).save(out/'滚轮修复界面.png')
        (out/'result.json').write_text(json.dumps(dict(passed=True,sidebar_scrolls=True,
            values_unchanged=True,animation_dimensions_unchanged=True,arrows_work=True,canvas_zoom_works=True,errors=errors),ensure_ascii=False,indent=2),'utf-8')
        print('PASS: main/dropdown/animation values unchanged by wheel; sidebar scroll, arrows and canvas zoom retained')
    finally:
        if sim:sim.close()
        app.close()
