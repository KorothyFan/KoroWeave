"""Field navigation and live explanations for the existing parameter sidebar."""
from __future__ import annotations

import math
import tkinter as tk
from .profiles import layer_options, line_width_range
from .weave import amp_limits


FIELDS = (
    ('n', '单元数量 n', 'cells', 0), ('rows', '每带圈数', 'rows', 0),
    ('amp', '固定起伏', 'amplitude', 0), ('amp_ratio', '相对起伏', 'ratio', 0),
    ('shift', '带间错位', 'shift', 0), ('shift_top', '顶部错位', 'shift', 0),
    ('blend', '换带过渡', 'blend', 0), ('top_ramp', '顶部渐出', 'top_ramp', 0),
    ('flat', '平壁高度', 'flat', 0), ('ramp', '渐入高度', 'ramp', 0),
    ('layer', '层高', None, 1), ('lw', '线宽', None, 1),
    ('flow', '流量倍率', 'flow', 1), ('min_loop', '每圈最短时间', 'loop_time', 1),
    ('ts', '过渡区起始层', 'transition_start', 1), ('te', '过渡区结束层', 'transition_end', 1),
)


def field_keys(message, active_amp='amp'):
    """Bridge legacy engine messages to editor IDs, preserving the full message."""
    result = []
    tokens = (
        ('单元', 'n'), ('n（cells）', 'n'), ('每带圈数', 'rows'), ('band_rows', 'rows'),
        ('相对幅度', 'amp_ratio'), ('相对起伏', 'amp_ratio'),
        ('固定幅度', 'amp'), ('固定起伏', 'amp'), ('带间错位', 'shift'),
        ('顶部错位', 'shift_top'), ('换带过渡', 'blend'), ('顶部渐出', 'top_ramp'),
        ('顶部收口', 'top_ramp'), ('平壁', 'flat'), ('渐入', 'ramp'),
        ('线宽', 'lw'), ('走线宽度', 'lw'), ('层高', 'layer'), ('流量倍率', 'flow'),
        ('每圈最短', 'min_loop'), ('起始层', 'ts'), ('结束层', 'te'),
    )
    for token, key in tokens:
        if token in message and key not in result:
            result.append(key)
    for prefix, key in (('固定起伏', 'amp'), ('相对起伏', 'amp_ratio'), ('单元数量', 'n')):
        if message.startswith(prefix) and key in result:
            result.remove(key)
            result.insert(0, key)
    if any(token in message for token in ('自交', '折返', '幅度超过', '纹理幅度', '起伏幅度', '超出成型空间')):
        if active_amp not in result:
            result.insert(0, active_amp)
    for zone, cn in (('first', '首层'), ('mid', '过渡区'), ('other', '其他层')):
        if cn in message:
            for token, key in (('喷嘴温度', 't_noz'), ('热床温度', 't_bed'), ('风扇', 'fan'), ('速度', 'spd')):
                if token in message:
                    result.insert(0, key + ':' + zone)
    return result


class ParameterFeedback:
    def _init_parameter_feedback(self):
        self._feedback_registry = {}
        self._feedback_current = []
        self._feedback_active = None
        for key, label, kind, page in FIELDS:
            var = getattr(self, 'var_' + key)
            widget = self._numeric_inputs.get(str(var))
            if key in ('layer', 'lw'):
                widget = getattr(self, 'cb_' + key)
            self._feedback_registry[key] = (label, var, kind, page, widget)
        for attr, cn, kind in (('t_noz', '喷嘴温度', 'nozzle_temperature'),
                                ('t_bed', '热床温度', 'bed_temperature'),
                                ('fan', '风扇', 'fan'), ('spd', '速度', 'speed')):
            for zone, zone_cn in (('first', '首层'), ('mid', '过渡区'), ('other', '其他层')):
                var = getattr(self, 'var_' + attr)[zone]
                key = attr + ':' + zone
                self._feedback_registry[key] = (zone_cn + cn, var, kind, 1, self._numeric_inputs.get(str(var)))
        for key, (_label, _var, _kind, _page, widget) in self._feedback_registry.items():
            if widget is not None:
                widget.bind('<FocusIn>', lambda event, k=key: self._show_field_limit(k), add='+')
                widget.bind('<<NumericLimit>>', lambda event, k=key: self._numeric_step_error(k), add='+')
                widget.bind('<<NumericError>>', lambda event, k=key: self._numeric_step_error(k), add='+')
        self._write_parameter_report([], [], select=False)

    def _field_range(self, key):
        _label, _var, kind, _page, _widget = self._feedback_registry[key]
        if key == 'layer':
            return '可选 ' + ' / '.join('%.2f' % v for v in layer_options(self._nozzle())) + ' mm'
        if key == 'lw':
            lo, hi = line_width_range(self._nozzle())
            return '本程序常规范围 %.2f～%.2f mm；须大于层高，非喷嘴物理极限' % (lo, hi)
        low, high = self._numeric_limits(kind, 4)
        unit = {'amplitude':' mm', 'ratio':'%', 'shift':' cell', 'blend':' 圈',
                'flat':' mm', 'ramp':' mm', 'top_ramp':' mm', 'loop_time':' 秒',
                'flow':'%', 'fan':'%', 'speed':' mm/s', 'nozzle_temperature':'°C',
                'bed_temperature':'°C'}.get(kind, '')
        if low > high:
            return '当前组合没有有效范围；先调整相关参数'
        text = '允许 %g～%g%s' % (low, high, unit)
        if kind in ('amplitude', 'ratio') and self.model is None:
            return '请先导入模型确定起伏上限；固定起伏须 ≥ 0.05 mm，相对起伏须 > 0'
        if kind in ('cells', 'rows', 'transition_start', 'transition_end'):
            text += '，整数'
        if kind == 'cells' and self.model is not None:
            p = self._read_params(self.model)
            length = self.model.min_perimeter(from_layer=max(0, int(p.flat_h/self.model.layer_height))) or self.model.min_perimeter()
            text += '；当前最短有效周长 %.2f mm，启用起伏时 n ≤ %d（单元宽度至少2 mm）' % (length, min(200, int(length/2)))
        if kind in ('amplitude', 'ratio') and self.model is not None:
            p = self._read_params(self.model)
            p.amp_mode = 'relative' if kind == 'ratio' else 'fixed'
            rec, why, hard, reason = amp_limits(self.model, p)
            scale = 100 if kind == 'ratio' else 1
            rec = math.floor(rec*scale*10000)/10000
            hard = math.floor(hard*scale*10000)/10000
            # The engine accepts every strictly positive relative ratio.
            text = ('须 > 0；' if kind == 'ratio' else '须 ≥ 0.05 mm；') + '推荐 ≤ %.4f%s（%s）；模型计算硬上限 %.4f%s（%s）' % (rec, unit, why, hard, unit, reason)
            text += '；上限随模型、波形和单元数量变化，仍须逐圈检查自交'
        if kind == 'speed':
            text += '；随线宽、层高、材料、倍率及机型重新计算'
        return text

    def _show_field_limit(self, key):
        if not hasattr(self, '_feedback_registry'):
            return
        self._feedback_active = key
        label, var, _kind, _page, _widget = self._feedback_registry[key]
        try:
            limit = self._field_range(key)
        except (ValueError, KeyError, OverflowError, TypeError) as error:
            limit = '暂不能计算范围：%s；先修正关联参数' % error
        compact = limit if len(limit) <= 105 else limit[:105] + '…完整说明见参数诊断'
        self.lbl_field_feedback.configure(text='%s · 当前 %s\n%s' % (label, var.get(), compact))

    def _numeric_step_error(self, key):
        self._show_field_limit(key)
        widget = self._feedback_registry[key][-1]
        if widget is not None:
            detail = getattr(widget, 'last_step_message', '')
            self.lbl_validation.configure(text=self._feedback_registry[key][0] + '：' + detail, fg='#a43935')

    def _feedback_widgets(self, message):
        active = 'amp_ratio' if self.var_amp_mode.get() == '随截面缩放' else 'amp'
        return [key for key in field_keys(message, active) if key in self._feedback_registry]

    def _write_parameter_report(self, issues, notes=(), select=False):
        if not hasattr(self, '_feedback_registry'):
            return
        self._feedback_current = list(issues)
        for *_rest, widget in self._feedback_registry.values():
            if widget is not None:
                widget.state(('!invalid',))
        text = self.txt_parameters
        text.configure(state='normal')
        text.delete('1.0', 'end')
        text.insert('end', '参数诊断 · 点击问题可定位输入框\n', 'title')
        if not issues:
            text.insert('end', '尚无参数错误；导出前会再次完整校验。\n', 'ok')
        for i, issue in enumerate(issues):
            keys = self._feedback_widgets(issue.msg)
            for key in keys:
                if issue.level == 'error':
                    widget = self._feedback_registry[key][-1]
                    if widget is not None:
                        widget.state(('invalid',))
            tag = 'parameter-link-%d' % i
            start = text.index('end-1c')
            text.insert('end', ('错误：' if issue.level == 'error' else '提示：') + issue.msg + '\n',
                        ('err' if issue.level == 'error' else 'warn', tag))
            if keys:
                text.tag_configure(tag, underline=True)
                text.tag_bind(tag, '<Button-1>', lambda event, k=keys[0]: self._locate_parameter(k))
            text.tag_add(tag, start, 'end-1c')
        for note in notes:
            text.insert('end', str(note) + '\n', 'dim')
        text.insert('end', '\n范围说明：数值范围是程序支持条件；推荐上限是几何粗估；硬限制会阻止导出。它们都不等于实际打印成型保证。\n', 'dim')
        text.insert('end', '\n当前值与可用范围\n', 'title')
        for key, (label, var, _kind, _page, _widget) in self._feedback_registry.items():
            try:
                limit = self._field_range(key)
            except (ValueError, KeyError, OverflowError, TypeError) as error:
                limit = '范围暂不可用：%s；请先修正关联参数' % error
            tag = 'range-link-' + key
            text.insert('end', '%s · 当前 %s：%s\n' % (label, var.get(), limit), tag)
            text.tag_configure(tag, underline=True)
            text.tag_bind(tag, '<Button-1>', lambda event, k=key: self._locate_parameter(k))
        text.configure(state='disabled')
        if select:
            self.nb_details.select(text.master)
        if self._feedback_active:
            self._show_field_limit(self._feedback_active)

    def _locate_parameter(self, key):
        if not hasattr(self, '_feedback_registry') or key not in self._feedback_registry:
            return
        _label, _var, _kind, page, widget = self._feedback_registry[key]
        self.nb_settings.select(page)
        if key in ('flat', 'ramp', 'top_ramp') and not self._texture_advanced_open:
            self._toggle_texture_advanced()
        if key in ('shift_top', 'blend') and not self._texture_fine_open:
            self._toggle_texture_fine()
        self.root.update_idletasks()
        if widget is not None:
            canvas = self._sidebar_canvases[page]
            region = canvas.bbox('all')
            if region and region[3] > 0:
                # Use content coordinates, including when a tab was just
                # unmapped. Root screen coordinates can scroll to blank space.
                content_y, node = 0, widget
                while node is not None and node.master is not canvas:
                    content_y += node.winfo_y()
                    node = node.master
                target = 0 if key in ('n', 'rows') else max(0, (content_y-65*self.ui_scale)/region[3])
                canvas.yview_moveto(target)
            widget.focus_set()
            try:
                widget.selection_range(0, tk.END)
            except tk.TclError:
                pass
        self._show_field_limit(key)

    def _show_parameter_exception(self, error, select=True):
        from .profiles import SettingIssue
        self._write_parameter_report([SettingIssue('error', str(error))], select=select)

    def _parameter_live_feedback(self, weave_issues=None, notes=()):
        if not hasattr(self, '_feedback_registry'):
            return
        from .profiles import validate_settings, SettingIssue
        issues = list(weave_issues or ())
        try:
            issues += validate_settings(self._read_settings(), self.model)
        except (ValueError, KeyError, OverflowError) as error:
            issues.append(SettingIssue('error', str(error)))
        self._write_parameter_report(issues, notes, select=False)
        return issues

