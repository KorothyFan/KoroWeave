# -*- coding: utf-8 -*-
"""Strict, offline renderer for the bundled official Bambu machine templates.

Only the combinations listed in machine_presets/manifest.json are supported.
This module renders machine firmware programs; it never sends them to a printer.
Template expressions are interpreted by an AST whitelist, never Python eval.
"""
from __future__ import annotations

import ast
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re

from .profiles import MATERIALS, vol_flow_limit, nozzle_temp_range, bead_cross_section, line_width_range


_ROOT = Path(__file__).resolve().parent / 'machine_presets'
_TOKEN = re.compile(r'\{([^{}]*)\}|\[([A-Za-z_][A-Za-z_0-9]*)\]', re.DOTALL)
_PLATE = 'Textured PEI Plate'
_CONSTANT_TYPES = (int, float, str, bool)


class MachineTemplateError(ValueError):
    """Invalid/unsupported profile, input, or machine template."""


def _number(value, label, minimum=None, maximum=None):
    if isinstance(value, bool):
        raise MachineTemplateError(label + '必须是数值')
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise MachineTemplateError(label + '必须是有限数值') from exc
    if not math.isfinite(result):
        raise MachineTemplateError(label + '必须是有限数值')
    if minimum is not None and result < minimum:
        raise MachineTemplateError('%s不能小于 %g' % (label, minimum))
    if maximum is not None and result > maximum:
        raise MachineTemplateError('%s不能大于 %g' % (label, maximum))
    return result


@lru_cache(maxsize=1)
def _manifest():
    return json.loads((_ROOT / 'manifest.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=64)
def _source(category, name):
    relative = 'official/%s/%s.json' % (category, name)
    record = _manifest()['files'].get(relative)
    if not record:
        raise MachineTemplateError('启动配置引用了未验证的官方文件：' + relative)
    data = (_ROOT / relative).read_bytes()
    if hashlib.sha256(data).hexdigest() != record['sha256']:
        raise MachineTemplateError('官方配置文件校验失败：' + relative)
    return json.loads(data.decode('utf-8-sig'))


def _resolve(category, name, stack=()):
    if name in stack:
        raise MachineTemplateError('官方配置继承出现循环：' + name)
    data = _source(category, name)
    result = {}
    chain = stack + (name,)
    if data.get('inherits'):
        result.update(_resolve(category, data['inherits'], chain))
    for included in data.get('include', []):
        result.update(_resolve(category, included, chain))
    result.update(data)
    return result


def _scalar(profile, key):
    if key not in profile:
        raise MachineTemplateError('官方配置缺少变量：' + key)
    value = profile[key]
    if isinstance(value, list):
        # P2S Generic profiles repeat some values for nozzle flow categories.
        # A repeated scalar is unambiguous; do not guess a category if unequal.
        if not value or any(item != value[0] for item in value):
            raise MachineTemplateError('当前配置需要明确的单一参数值：' + key)
        value = value[0]
    return value


def _profile_number(profile, key, minimum=0, maximum=None):
    return _number(_scalar(profile, key), key, minimum, maximum)


def _expression_source(source):
    """Translate only the Boolean operators used by the official placeholders."""
    result = []
    index = 0
    quote = None
    while index < len(source):
        char = source[index]
        if quote:
            result.append(char)
            if char == '\\' and index + 1 < len(source):
                index += 1
                result.append(source[index])
            elif char == quote:
                quote = None
        elif char in ('"', "'"):
            quote = char
            result.append(char)
        elif source[index:index + 2] == '&&':
            result.append(' and ')
            index += 1
        elif source[index:index + 2] == '||':
            result.append(' or ')
            index += 1
        elif char == '!' and source[index:index + 2] != '!=':
            result.append(' not ')
        else:
            result.append(char)
        index += 1
    # Official P2S conditions can span several physical lines.
    return ' '.join(''.join(result).split())


class _Expression:
    def __init__(self, source, variables):
        self.source = source
        self.variables = variables
        try:
            self.tree = ast.parse(_expression_source(source), mode='eval').body
        except (SyntaxError, ValueError) as exc:
            raise MachineTemplateError('不支持的启动模板表达式：' + source) from exc
        self._validate(self.tree)

    def _validate(self, node):
        if isinstance(node, ast.Constant):
            if type(node.value) not in _CONSTANT_TYPES:
                raise MachineTemplateError('启动模板常量类型不受支持')
            if type(node.value) in (int, float):
                _number(node.value, '启动模板常量')
        elif isinstance(node, ast.Name):
            if node.id not in self.variables:
                raise MachineTemplateError('未知启动模板变量：' + node.id)
        elif isinstance(node, ast.Subscript):
            if not isinstance(node.value, ast.Name):
                raise MachineTemplateError('启动模板只支持已知变量的数组索引')
            self._validate(node.value)
            self._validate(node.slice)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            self._validate(node.left)
            self._validate(node.right)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.UAdd, ast.USub)):
            self._validate(node.operand)
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            for value in node.values:
                self._validate(value)
        elif isinstance(node, ast.Compare):
            if any(not isinstance(op, (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in node.ops):
                raise MachineTemplateError('启动模板比较运算符不受支持')
            self._validate(node.left)
            for value in node.comparators:
                self._validate(value)
        else:
            raise MachineTemplateError('启动模板语法不受支持：' + type(node).__name__)

    def value(self, node=None):
        node = self.tree if node is None else node
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return self.variables[node.id]
        if isinstance(node, ast.Subscript):
            collection = self.value(node.value)
            index = self.value(node.slice)
            if not isinstance(collection, (list, tuple)) or type(index) is not int or not 0 <= index < len(collection):
                raise MachineTemplateError('启动模板数组索引无效：' + self.source)
            return collection[index]
        if isinstance(node, ast.UnaryOp):
            value = self.value(node.operand)
            if isinstance(node.op, ast.Not):
                return not bool(value)
            value = _number(value, '启动模板运算值')
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(bool(self.value(value)) for value in node.values)
            return any(bool(self.value(value)) for value in node.values)
        if isinstance(node, ast.BinOp):
            left = _number(self.value(node.left), '启动模板运算值')
            right = _number(self.value(node.right), '启动模板运算值')
            if isinstance(node.op, ast.Add):
                result = left + right
            elif isinstance(node.op, ast.Sub):
                result = left - right
            elif isinstance(node.op, ast.Mult):
                result = left * right
            else:
                if right == 0:
                    raise MachineTemplateError('启动模板表达式除以零')
                result = left / right
            return _number(result, '启动模板计算结果')
        if isinstance(node, ast.Compare):
            left = self.value(node.left)
            for operator, expression in zip(node.ops, node.comparators):
                right = self.value(expression)
                if isinstance(operator, ast.Eq):
                    matched = left == right
                elif isinstance(operator, ast.NotEq):
                    matched = left != right
                elif isinstance(operator, ast.Lt):
                    matched = left < right
                elif isinstance(operator, ast.LtE):
                    matched = left <= right
                elif isinstance(operator, ast.Gt):
                    matched = left > right
                else:
                    matched = left >= right
                if not matched:
                    return False
                left = right
            return True
        raise MachineTemplateError('启动模板内部解析错误')


def _format_value(value):
    if isinstance(value, str):
        if any(char in value for char in '\n\r{}[];'):
            raise MachineTemplateError('启动模板字符串值包含非法字符')
        return value
    if isinstance(value, bool):
        return '1' if value else '0'
    value = _number(value, '启动模板输出值')
    # Match Studio's compact precision while avoiding platform-dependent repr.
    return format(value, '.6g')


def _render_template(template, variables):
    """Resolve all slicer placeholders; preserve firmware M622/M623 branches."""
    pieces = []
    stack = []
    active = True
    cursor = 0
    for token in _TOKEN.finditer(template):
        if active:
            pieces.append(template[cursor:token.start()])
        cursor = token.end()
        expression, legacy = token.groups()
        if legacy is not None:
            if legacy not in variables:
                raise MachineTemplateError('未知启动模板变量：' + legacy)
            if active:
                value = variables[legacy]
                if isinstance(value, (list, tuple)):
                    if len(value) != 1:
                        raise MachineTemplateError('旧式模板只支持单耗材变量：' + legacy)
                    value = value[0]
                pieces.append(_format_value(value))
            continue
        expression = expression.strip()
        if expression.startswith('if '):
            condition = _Expression(expression[3:].strip(), variables)
            matched = bool(condition.value()) if active else False
            stack.append({'parent': active, 'matched': matched, 'else': False})
            active = active and matched
        elif expression.startswith('elsif '):
            if not stack or stack[-1]['else']:
                raise MachineTemplateError('启动模板 elsif 没有匹配的 if')
            state = stack[-1]
            condition = _Expression(expression[6:].strip(), variables)
            active = state['parent'] and not state['matched'] and bool(condition.value())
            state['matched'] = state['matched'] or active
        elif expression == 'else':
            if not stack or stack[-1]['else']:
                raise MachineTemplateError('启动模板 else 没有匹配的 if')
            state = stack[-1]
            state['else'] = True
            active = state['parent'] and not state['matched']
        elif expression == 'endif':
            if not stack:
                raise MachineTemplateError('启动模板 endif 没有匹配的 if')
            active = stack.pop()['parent']
        else:
            value = _Expression(expression, variables)
            if active:
                pieces.append(_format_value(value.value()))
    if stack:
        raise MachineTemplateError('启动模板 if 缺少 endif')
    if active:
        pieces.append(template[cursor:])
    result = ''.join(pieces)
    if any(char in result for char in '{}[]'):
        raise MachineTemplateError('启动模板存在未解析的占位符')
    return result.rstrip() + '\n'


def filament_profile_name(printer, nozzle, material):
    """Select the exact bundled material profile, including nozzle overrides."""
    try:
        value = _manifest()['profiles'][printer]['filament_names'][material]
        return value['%.1f' % float(nozzle)] if isinstance(value, dict) else value
    except (KeyError, TypeError, ValueError) as exc:
        raise MachineTemplateError('没有对应的官方耗材配置：%s / %s / %s' % (printer, nozzle, material)) from exc


def supports_official(printer, nozzle, material):
    """Whether a bundled, verified machine/material combination exists."""
    profile = _manifest()['profiles'].get(printer)
    try:
        value = _number(nozzle, '喷嘴直径')
    except MachineTemplateError:
        return False
    if not (profile and value in (0.4, 0.8) and material in profile['filament_names']):
        return False
    try:
        filament_profile_name(printer, value, material)
    except MachineTemplateError:
        return False
    return True


def _apply_temperature_guards(start, printer, temperature):
    """Add explicit hot waits at two audited material/calibration handoffs.

    Keep the source profiles intact and preserve A1's low-current service
    routine. These waits do not disable firmware cold-extrusion protection.
    Fail if an upstream change makes the expected insertion point ambiguous.
    """
    value = _number(temperature, '校准等待温度', 100, 300)
    wait = 'M109 S' + _format_value(value)
    guards = []
    if printer == 'A1mini':
        anchor = 'G1 X-13.5 Y0 Z10 F10000\nG1 E1.2 F500'
        replacement = ('G1 X-13.5 Y0 Z10 F10000\n'
                       '; Vase Studio thermal guard: wait before post-leveling load extrusion\n'
                       + wait + '\nG1 E1.2 F500')
        reason = 'Wait at purge position before the post-leveling E1.2 load move.'
    elif printer == 'P2S':
        anchor = ';===== auto extrude cali start ========================='
        replacement = ('; Vase Studio thermal guard: wait before all extrusion-calibration branches\n'
                       + wait + '\n' + anchor)
        reason = 'Explicit hot wait shared by calibration J0/J1/J2; no reliance on loading macros.'
    elif printer == 'A1':
        return start, guards
    else:
        raise MachineTemplateError('没有该机型的温度等待策略：' + str(printer))
    if start.count(anchor) != 1:
        raise MachineTemplateError('机型启动模板的温度等待插入点不唯一或已变化，请重新核对官方流程')
    start = start.replace(anchor, replacement, 1)
    guards.append({'printer': printer, 'temperature_c': value, 'reason': reason})
    return start, guards


def render_machine(settings, first_layer_bbox, model_height, *, bed_level=True,
                   flow_cali=True, vibration_cali=True, plate=_PLATE):
    """Render a complete official start/end pair and its provenance/limits.

    first_layer_bbox is (xmin, ymin, xmax, ymax) in printer coordinates.
    bed_level/flow_cali are firmware requests, not proof of execution.
    A1 bed leveling follows the print-task flag; its set syntax is unverified.
    """
    printer = settings.printer
    nozzle = _number(settings.nozzle, '喷嘴直径')
    material = settings.material
    if not supports_official(printer, nozzle, material):
        raise MachineTemplateError('官方启动模板仅支持 A1 mini / A1 / P2S，0.4 / 0.8 mm 喷嘴及 Generic PLA / Generic PETG / Bambu PLA Translucent')
    if plate != _PLATE:
        raise MachineTemplateError('当前官方启动模板只验证了 Textured PEI Plate')
    if any(type(flag) is not bool for flag in (bed_level, flow_cali, vibration_cali)):
        raise MachineTemplateError('校准开关必须是布尔值')
    if not vibration_cali:
        raise MachineTemplateError('当前官方启动模板必须保留完整机械检查，不支持关闭震动检测')
    preset = _manifest()['profiles'][printer]
    machine_name = preset['machine_names']['%.1f' % nozzle]
    material_name = filament_profile_name(printer, nozzle, material)
    machine = _resolve('machine', machine_name)
    filament = _resolve('filament', material_name)
    build = preset['build']
    try:
        if len(first_layer_bbox) != 4:
            raise TypeError
        xmin, ymin, xmax, ymax = [_number(item, '首层包围盒') for item in first_layer_bbox]
    except TypeError as exc:
        raise MachineTemplateError('首层包围盒必须含 xmin、ymin、xmax、ymax 四个数值') from exc
    if not (0 <= xmin < xmax <= build[0] and 0 <= ymin < ymax <= build[1]):
        raise MachineTemplateError('首层包围盒超出机型打印范围或面积为零')
    clearance = preset['required_end_clearance_mm']
    height = _number(model_height, '模型打印高度', 0.001, build[2] - clearance)
    layer_h = _number(settings.layer_h, '层高', 0.001, nozzle)
    width_min, width_max = line_width_range(nozzle)
    line_w = _number(settings.line_w, '本程序常规走线宽度（非物理硬极限）', width_min, width_max)
    bead_cross_section(line_w, layer_h)
    flow_multiplier = _number(getattr(settings, 'flow_multiplier', 1.0), '流量倍率', 0.001, 3)
    temp_min, temp_max = nozzle_temp_range(material)
    temperature = [_number(settings.t_noz_at(zone), zone + '喷嘴温度', temp_min, temp_max)
                   for zone in ('first', 'other')]
    bed = _number(settings.t_bed_at('first'), '首层热床温度', 0, 80 if printer == 'A1mini' else 100)
    speed = _number(settings.speed_at('other'), '外壁速度', 0.001, 1000)
    actual_flow = _number(settings.flow_mm3(speed), '外壁体积流量', 0.000001)
    official_max_flow = _profile_number(filament, 'filament_max_volumetric_speed', 0.001, 100)
    program_max_flow = _number(vol_flow_limit(nozzle, material, printer), '程序体积流量上限', 0.001, 100)
    calibration_flow = min(actual_flow, official_max_flow, program_max_flow)
    flush_flow = _profile_number(filament, 'filament_flush_volumetric_speed', 0, 100)
    flush_flow = flush_flow or official_max_flow
    flush_temp = _profile_number(filament, 'filament_flush_temp', 0, 300)
    flush_temp = flush_temp or _profile_number(filament, 'nozzle_temperature_range_high', 100, 300)
    vitrification = _profile_number(filament, 'temperature_vitrification', 0, 150)
    context = {
        'initial_extruder': 0, 'initial_no_support_extruder': 0,
        'initial_no_support_filament_id': 0, 'initial_filament_id': 0,
        'initial_nozzle_id': 0, 'current_extruder': 0,
        'nozzle_diameter': nozzle, 'nozzle_diameter_at_nozzle_id': [nozzle],
        'filament_type': [MATERIALS[material]['filament_type']], 'nozzle_temperature': [temperature[1]],
        'nozzle_temperature_initial_layer': [temperature[0]],
        'first_layer_temperature': [temperature[0]],
        'bed_temperature_initial_layer_single': bed,
        'first_layer_print_min': [xmin, ymin],
        'first_layer_print_size': [xmax - xmin, ymax - ymin],
        'first_layer_center_no_wipe_tower': [(xmin + xmax) / 2, (ymin + ymax) / 2],
        'max_layer_z': height, 'max_print_z': height,
        'spiral_mode': True, 'print_sequence': 'by layer', 'curr_bed_type': plate,
        'overall_chamber_temperature': 0, 'hold_chamber_temp_for_flat_print': False,
        'min_vitrification_temperature': vitrification,
        'filament_max_volumetric_speed': [official_max_flow],
        'flush_volumetric_speeds': [flush_flow], 'flush_temperatures': [flush_temp],
        'outer_wall_volumetric_speed': calibration_flow,
    }
    start = _render_template(_scalar(machine, 'machine_start_gcode'), context)
    start, temperature_guards = _apply_temperature_guards(start, printer, temperature[1])
    end = _render_template(_scalar(machine, 'machine_end_gcode'), context)
    requests = [
        '; Vase Studio: pinned official Bambu machine program',
        '; BambuStudio commit ' + _manifest()['commit'],
        '; Calibration flags are requests; compatible firmware/task settings decide execution.',
        'M1002 set_flag extrude_cali_flag=%d' % flow_cali,
    ]
    if preset['bed_level_mode'] == 'set_flag_request':
        requests.append('M1002 set_flag g29_before_print_flag=%d' % bed_level)
    else:
        requests.append('; A1 bed leveling follows g29_before_print_flag from the print task; requested=%d' % bed_level)
    start = '\n'.join(requests) + '\n' + start
    metadata = {
        'source': 'BambuStudio official profiles',
        'repository': _manifest()['repository'], 'commit': _manifest()['commit'],
        'machine_profile': machine_name, 'filament_profile': material_name,
        'printer_model': preset['printer_model'], 'printer_model_id': preset['printer_model_id'],
        'bed_type': plate, 'bed_level_requested': bed_level,
        'bed_level_mode': preset['bed_level_mode'],
        'bed_level_request_applied': preset['bed_level_mode'] == 'set_flag_request',
        'flow_cali_requested': flow_cali, 'flow_cali_mode': preset['flow_cali_mode'],
        'calibration_execution_verified': False,
        'calibration_note': 'Firmware/task controls execution; P2S zero-flow-calibration branch still contains official M983.3 adjustment.',
        'vibration_cali': True,
        'required_end_clearance_mm': clearance, 'max_model_height_mm': build[2] - clearance,
        'program_requested_volume_mm3_s': actual_flow,
        'program_volumetric_limit_mm3_s': program_max_flow,
        'official_material_volumetric_limit_mm3_s': official_max_flow,
        'outer_wall_context_volume_mm3_s': calibration_flow,
        'calibration_volume_mm3_s': official_max_flow if printer == 'P2S' else calibration_flow,
        'calibration_volume_source': ('official selected filament maximum' if printer == 'P2S' else 'capped actual programmed outer-wall flow'),
        'flush_volume_mm3_s': flush_flow, 'flush_temperature_c': flush_temp,
        'flow_context_model': 'rounded_rectangle (line_w * layer_h - (1 - pi/4) * layer_h^2) * speed * effective_flow_ratio',
        'flow_multiplier': flow_multiplier, 'layer_height_mm': layer_h, 'line_width_mm': line_w,
        'temperature_source': 'user first/other settings',
        'temperature_guards': temperature_guards,
        'temperature_guard_scope': 'Explicit waits at audited material handoffs; firmware-private service/macro behavior still requires matching firmware.',
        'start_modal': {'xyz': 'absolute', 'extrusion': 'relative', 'xy_position': 'firmware-dependent',
                        'soft_endstops': 'disabled by official start',
                        'last_explicit_z_mm': {'A1mini': 5, 'A1': 0.2, 'P2S': 1}[printer]},
        'service_motion_note': 'Official wipe/probe/macro moves can leave the model build area; validate body boundaries independently.',
        'body_handoff': 'Explicitly restore G90/M83/G92 E0, wait for first-layer nozzle temperature, then move safe Z before XY.',
        'file_format': _manifest()['file_format'],
        'human_chosen_context': _manifest()['human_chosen_context'],
    }
    return {'start': start, 'end': end, 'metadata': metadata}


def render_start(settings, first_layer_bbox, model_height, **kwargs):
    return render_machine(settings, first_layer_bbox, model_height, **kwargs)['start']


def render_end(settings, first_layer_bbox, model_height, **kwargs):
    return render_machine(settings, first_layer_bbox, model_height, **kwargs)['end']
