"""Native arrow input with decimal steps and no accidental wheel changes."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
import sys
import tkinter as tk
from tkinter import ttk


def disable_value_wheel(widget):
    """Remove native wheel-to-value bindings for this Tk application.

    Leave the event free to reach a containing scroller. Canvas zoom and the
    open dropdown list have their own classes and retain normal wheel input.
    Arrow buttons, typing and keyboard bindings are unchanged.
    """
    for name in ('TSpinbox', 'Spinbox', 'TCombobox', 'TScale', 'Scale'):
        for sequence in ('<MouseWheel>', '<Shift-MouseWheel>', '<Control-MouseWheel>',
                         '<Control-Shift-MouseWheel>', '<Button-4>', '<Button-5>'):
            widget.unbind_class(name, sequence)


class PrecisionSpinbox(ttk.Spinbox):
    """Editable native spinbox; arrow and keyboard steps use decimal text.

    ``bounds`` may return a fresh (minimum, maximum) pair on each step. Neither
    creating this widget nor changing its bounds rewrites the supplied value.
    Invalid/incomplete typed text remains available for correction. The wheel
    is deliberately delegated to the host instead of editing a print setting.
    """

    def __init__(self, master, *, textvariable, step, minimum, maximum,
                 decimal_places=2, bounds=None, on_wheel=None, **kwargs):
        self._step = self._decimal(step)
        if self._step <= 0:
            raise ValueError('数值步长必须大于 0')
        if type(decimal_places) is not int or not 0 <= decimal_places <= 12:
            raise ValueError('显示小数位应为 0～12 的整数')
        self.decimal_places = decimal_places
        self._minimum, self._maximum = self._decimal(minimum), self._decimal(maximum)
        if self._minimum > self._maximum:
            raise ValueError('数值下限不能大于上限')
        if bounds is not None and not callable(bounds):
            raise TypeError('bounds must be callable')
        if on_wheel is not None and not callable(on_wheel):
            raise TypeError('on_wheel must be callable')
        self._bounds_callback = bounds
        self._wheel_callback = on_wheel
        self.variable = textvariable
        self.last_step_message = ''
        self._integer_only = decimal_places == 0 and self._step == self._step.to_integral_value()
        # Native arrows and auto-repeat emit these virtual events. Keep their
        # look and gestures, replacing only Tcl's float-based value update.
        kwargs.setdefault('from_', str(self._minimum))
        kwargs.setdefault('to', str(self._maximum))
        kwargs.setdefault('increment', str(self._step))
        kwargs.setdefault('wrap', False)
        super().__init__(master, textvariable=textvariable, **kwargs)
        self.bind('<<Increment>>', lambda event: self._change(1))
        self.bind('<<Decrement>>', lambda event: self._change(-1))
        for sequence in ('<MouseWheel>', '<Shift-MouseWheel>', '<Button-4>', '<Button-5>'):
            self.bind(sequence, self._wheel)

    @staticmethod
    def _decimal(value):
        text = str(value).strip()
        if not text or len(text) > 96:
            raise ValueError('请输入有限数值')
        try:
            number = Decimal(text)
        except (InvalidOperation, ValueError):
            raise ValueError('请输入有限数值')
        if (not number.is_finite() or len(number.as_tuple().digits) > 64
                or number.adjusted() > 12 or number.as_tuple().exponent < -24):
            raise ValueError('数值超出可调整的精度或范围')
        return number

    def set_bounds(self, minimum, maximum):
        """Change arrow limits without replacing a user's typed text."""
        low, high = self._decimal(minimum), self._decimal(maximum)
        if low > high:
            raise ValueError('数值下限不能大于上限')
        self._minimum, self._maximum = low, high
        self.configure(from_=str(low), to=str(high))

    def _limits(self):
        if self._bounds_callback is None:
            return self._minimum, self._maximum
        try:
            low, high = self._bounds_callback()
        except Exception as error:
            raise ValueError('当前参数范围尚不可用：' + str(error)) from error
        low, high = self._decimal(low), self._decimal(high)
        if low > high:
            raise ValueError('当前参数没有有效的可调范围')
        return low, high

    def _change(self, direction):
        if self.instate(('disabled',)) or self.instate(('readonly',)):
            return 'break'
        try:
            current = self._decimal(self.variable.get())
            if self._integer_only and current != current.to_integral_value():
                raise ValueError('该参数需要整数')
            low, high = self._limits()
            with localcontext() as context:
                context.prec = 96
                candidate = min(high, max(low, current + self._step * direction))
                limited = candidate != current + self._step * direction
                if self._integer_only and candidate != candidate.to_integral_value():
                    raise ValueError('整数参数需要整数上下限')
                places = max(self.decimal_places, max(0, -candidate.as_tuple().exponent))
                text = format(candidate, '.%df' % places)
                if '.' in text and places > self.decimal_places:
                    text = text.rstrip('0').rstrip('.')
                    if self.decimal_places:
                        whole, _, fraction = text.partition('.')
                        text = whole + '.' + fraction.ljust(self.decimal_places, '0')
                if candidate == 0:
                    text = format(Decimal(0), '.%df' % self.decimal_places)
            if self.variable.get() != text:
                self.variable.set(text)
            self.selection_range(0, tk.END)
            self.icursor(tk.END)
            self.event_generate('<<NumericStepped>>', when='tail')
            self.last_step_message = ('已到当前范围边界：%s～%s' % (low, high)) if limited else ''
            if limited:
                self.event_generate('<<NumericLimit>>', when='tail')
        except (ValueError, TypeError, InvalidOperation, OverflowError) as error:
            self.last_step_message = str(error)
            self.event_generate('<<NumericError>>', when='tail')
            self.bell()
        return 'break'

    def _wheel(self, event):
        if self._wheel_callback is not None:
            if getattr(event, 'num', None) in (4, 5):
                event.delta = 120 if event.num == 4 else -120
            try:
                self._wheel_callback(event)
            except Exception:
                self._root().report_callback_exception(*sys.exc_info())
        return 'break'
