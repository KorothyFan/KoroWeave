"""Exercise real widgets, invalid input recovery, navigation and arrow limits."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import sys
import tempfile
import time
import tkinter as tk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'source'))
from vase_studio.studio_ui import App
from vase_studio.model import VaseModel
from test_mesh_repair import shell, write_stl


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    checks, errors = [], []
    output = ROOT/'ui-verification/parameter-feedback'
    output.mkdir(parents=True, exist_ok=True)
    native_tk = tk.Tk
    def hidden_root(*args, **kwargs):
        root = native_tk(*args, **kwargs)
        root.withdraw()
        root.report_callback_exception = lambda kind, error, trace: errors.append(repr(error))
        return root
    with tempfile.TemporaryDirectory() as temp, patch('tkinter.Tk', hidden_root), \
         patch('vase_studio.studio_ui.install_file_drop', return_value=SimpleNamespace(supported=False, error='', close=lambda:None)):
        path = Path(temp)/'open-surface.stl'
        write_stl(path, shell())
        model = VaseModel(str(path), unit='mm', layer_height=.2, line_width=.42)
        model.analyze()
        assert model.printable
        app = App()
        try:
            app.var_amp.set('.1')
            app._on_model(model, unit='mm')
            app.var_n.set('200'); app._update_preview()
            text = app.txt_parameters.get('1.0','end')
            assert app.e_cells.instate(('invalid',)), text
            assert 'n 最多 62' in text and '2.0 mm' in text
            app._locate_parameter('n')
            assert app.nb_settings.index(app.nb_settings.select()) == 0
            checks.append('cell_width_error_marks_field_and_explains_model_limit')

            app.var_n.set('14'); app.var_amp.set('50'); app._update_preview()
            assert app.e_amp.instate(('invalid',))
            assert '计算硬上限' in app.txt_parameters.get('1.0','end')
            assert '层 / Z=' in app.txt_parameters.get('1.0','end')
            app.var_amp.set('.1'); app._update_preview()
            assert not app.e_amp.instate(('invalid',))
            assert not app.e_cells.instate(('invalid',))
            assert '预览已更新' in app.lbl_validation.cget('text')
            checks.append('model_amplitude_limit_and_recovery_clear_stale_error')

            app.var_top_ramp.set('999'); app._update_preview()
            assert app.e_top_ramp.instate(('invalid',))
            app._locate_parameter('top_ramp')
            assert app._texture_advanced_open
            app.var_top_ramp.set('0'); app.var_blend.set('2'); app._update_preview()
            app._locate_parameter('blend')
            assert app._texture_fine_open and app.e_blend.instate(('invalid',))
            app.var_blend.set('0'); app._update_preview()
            checks.append('advanced_and_fine_errors_expand_the_right_section')

            app.var_n.set('abc'); app._update_preview()
            assert app.e_cells.instate(('invalid',))
            assert '单元数量请输入数字' in app.txt_parameters.get('1.0','end')
            app.var_n.set('14'); app.var_flow.set('500'); app._refresh_print_hints()
            assert app.e_flow.instate(('invalid',))
            app.var_flow.set('100'); app.var_lw.set('1.00'); app._refresh_print_hints()
            assert app.cb_lw.instate(('invalid',))
            app.var_lw.set('.42'); app._refresh_print_hints()
            assert not app.cb_lw.instate(('invalid',))
            checks.append('typed_non_numeric_flow_and_linewidth_errors_are_locatable')

            app.var_shift.set('1.00'); app.e_shift._change(1)
            app.root.update()
            assert app.var_shift.get() == '1.00'
            assert app.e_shift.last_step_message and '范围边界' in app.e_shift.last_step_message
            app.var_shift.set('.5'); app._update_preview()
            app._show_field_limit('amp')
            assert '当前' in app.lbl_field_feedback.cget('text')
            app.on_check()
            assert not [i.msg for i in app.issues if i.level == 'error']
            checks.append('arrow_limit_announced_and_valid_parameters_pass_full_check')

            # Capture the actual modified native window with multiple real errors.
            app.var_n.set('200'); app.var_top_ramp.set('999'); app._update_preview()
            app._write_parameter_report(app._feedback_current, select=True)
            if app._texture_advanced_open: app._toggle_texture_advanced()
            if app._texture_fine_open: app._toggle_texture_fine()
            app._locate_parameter('n')
            app.root.deiconify(); app.root.geometry('1260x840+30+30')
            app.root.attributes('-topmost', True)
            app.root.lift()
            deadline=time.monotonic()+1.3
            while time.monotonic()<deadline:
                app.root.update(); time.sleep(.025)
            app._locate_parameter('n')
            deadline=time.monotonic()+.6
            while time.monotonic()<deadline:
                app.root.update(); time.sleep(.025)
            from PIL import ImageGrab
            x,y=app.root.winfo_rootx(),app.root.winfo_rooty()
            ImageGrab.grab(bbox=(x,y,x+app.root.winfo_width(),y+app.root.winfo_height())).save(output/'参数诊断窗口.png')
            app.root.attributes('-topmost', False)
            assert not errors, errors
            result={'passed':True,'checks':checks,'callback_errors':errors,'connected_to_printer':False}
            (output/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            print(json.dumps(result,ensure_ascii=False))
        finally:
            app.close()


if __name__ == '__main__':main()
