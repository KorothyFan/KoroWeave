"""Exercise basic/advanced/fine texture state without showing desktop windows."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import sys
import tkinter as tk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.studio_ui import App


def main():
    original_tk, original_toplevel = tk.Tk, tk.Toplevel
    errors = []

    def hidden_root(*args, **kwargs):
        root = original_tk(*args, **kwargs)
        root.withdraw()
        root.report_callback_exception = lambda kind, error, trace: errors.append(str(error))
        return root

    def hidden_toplevel(*args, **kwargs):
        window = original_toplevel(*args, **kwargs)
        window.withdraw()
        return window

    with patch('tkinter.Tk', hidden_root), patch('tkinter.Toplevel', hidden_toplevel), \
            patch('vase_studio.studio_ui.install_file_drop', return_value=SimpleNamespace(supported=False, error='', close=lambda: None)):
        app = App()
        checks = []
        try:
            app.root.update_idletasks()
            assert app.root.state() == 'withdrawn'
            assert app._texture_advanced_open is False
            assert app._texture_fine_open is False
            assert app.texture_advanced.winfo_manager() == ''
            assert app.texture_fine.winfo_manager() == ''
            assert app.e_cells.master.master.master == app.texture_basic
            assert app.e_rows.master.master.master == app.texture_basic
            assert app.e_shift.master.master.master == app.texture_basic
            assert app.cb_wave.master == app.texture_basic
            assert app.var_amp_mode.get()=='固定毫米幅度'
            assert app.var_amp.get()=='1.90' and app.var_shift.get()=='0.57'
            assert app.var_texture_frame.get()=='固定于打印床'
            assert app.var_top_ramp.get()=='0.00' and app.var_blend.get()=='0.00'
            assert not app.var_shift_gradient.get()
            initial_settings=app._read_settings()
            assert initial_settings.line_w==.42 and initial_settings.layer_h==.2
            assert app.var_lw.get()=='0.42'
            assert app.e_amp.winfo_manager()=='pack' and app.e_ratio.winfo_manager()==''
            assert app.lbl_basic_amp.cget('text')=='起伏 · mm'
            # Exercise the retained relative-mode controls explicitly after
            # checking the development edition's actual initial defaults.
            app.var_amp_mode.set('随截面缩放')
            app.var_top_ramp.set('2.00')
            assert app.e_ratio.variable is app.var_amp_ratio
            assert app.e_ratio.winfo_manager() == 'pack'
            assert app.e_amp.winfo_manager() == ''
            assert not app.e_ratio.instate(['disabled'])
            assert app.e_amp.instate(['disabled'])
            assert app.lbl_basic_amp.cget('text') == '起伏 · %'
            checks.append('five_basic_fields_initial_fixed_and_explicit_relative_amplitude')

            before = [v.get() for v in (app.var_n, app.var_rows, app.var_amp, app.var_amp_ratio,
                                       app.var_shift, app.var_top_ramp, app.var_texture_frame)]
            app._toggle_texture_advanced()
            assert app.texture_advanced.winfo_manager() == 'pack'
            app._toggle_texture_fine()
            assert app.texture_fine.winfo_manager() == 'pack'
            app._toggle_texture_advanced()
            assert app.texture_advanced.winfo_manager() == ''
            assert app.texture_fine.winfo_manager() == 'pack'
            app._toggle_texture_fine()
            assert app.texture_fine.winfo_manager() == ''
            assert before == [v.get() for v in (app.var_n, app.var_rows, app.var_amp, app.var_amp_ratio,
                                               app.var_shift, app.var_top_ramp, app.var_texture_frame)]
            assert '顶部渐出 2.00 mm' in app.var_advanced_summary.get()
            assert '换带过渡关闭' in app.var_fine_summary.get()
            assert app.e_shift_top.master.master.master == app.texture_fine
            checks.append('independent_folds_preserve_values_and_own_active_summaries')

            app.var_amp.set('2.10')
            app.var_amp_mode.set('固定毫米幅度')
            assert app.e_amp.variable is app.var_amp
            assert app.e_amp.winfo_manager() == 'pack' and app.e_ratio.winfo_manager() == ''
            assert app.lbl_basic_amp.cget('text') == '起伏 · mm'
            assert '相对幅度备用值不生效' in app.lbl_amp_mode_help.cget('text')
            app.e_amp._change(1)
            assert app.var_amp.get() == '2.11' and app.var_amp_ratio.get() == '3.00'
            app.var_amp_mode.set('随截面缩放')
            app.e_ratio._change(1)
            assert app.var_amp_ratio.get() == '3.10' and app.var_amp.get() == '2.11'
            checks.append('mode_switch_keeps_separate_values_and_matching_steps')

            app.var_amp_mode.set('保留原始轮廓')
            assert all(w.instate(['disabled']) for w in (app.e_cells, app.e_rows, app.e_shift, app.e_amp, app.e_ratio, app.e_top_ramp))
            assert app.lbl_basic_amp_off.winfo_manager() == 'pack'
            assert '已停用' in app.var_advanced_summary.get()
            assert '已停用' in app.var_fine_summary.get()
            app.var_amp_mode.set('固定毫米幅度')
            assert app.var_amp.get() == '2.11' and app.var_amp_ratio.get() == '3.10'
            assert not app.e_amp.instate(['disabled'])
            checks.append('original_contour_mode_marks_ignored_texture_without_losing_values')

            assert app.e_shift_top.instate(['disabled'])
            assert not app.e_blend.instate(['disabled'])
            app.var_shift_gradient.set(True)
            assert not app.e_shift_top.instate(['disabled'])
            app.var_shift_top.set('0.35')
            assert '顶部错位 0.35 cell' in app.var_fine_summary.get()
            assert '顶部错位' not in app.var_advanced_summary.get()
            app.set_busy(True, '测试')
            assert app.e_amp.instate(['disabled']) and app.e_shift_top.instate(['disabled'])
            app.set_busy(False, '就绪')
            assert not app.e_amp.instate(['disabled']) and not app.e_shift_top.instate(['disabled'])
            checks.append('gradient_and_busy_state_are_consistent')

            app.on_texture_help()
            window = app._texture_help_window
            assert window.winfo_exists() and window.state() == 'withdrawn'
            assert window.grab_current() is None
            notebooks = [w for w in window.winfo_children() if w.winfo_class() == 'TNotebook']
            assert len(notebooks) == 1 and len(notebooks[0].tabs()) == 4
            window.destroy()
            checks.append('offline_keyboard_reachable_nonmodal_lessons')
            app.root.update_idletasks()
            assert not errors, errors
            output = ROOT / 'ui-verification/texture-controls-result.json'
            output.parent.mkdir(exist_ok=True)
            output.write_text(json.dumps({'passed': True, 'checks': checks, 'callback_errors': errors}, ensure_ascii=False, indent=2), encoding='utf-8')
            print(output.read_text(encoding='utf-8'))
        finally:
            app.close()


if __name__ == '__main__':
    main()
