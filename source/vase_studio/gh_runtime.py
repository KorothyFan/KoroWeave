"""Portable, read-only-input rebuild used by exported Grasshopper definitions.

The runtime uses the same modules as the desktop exporter.  It never contacts
Rhino or a printer.  Grasshopper's script only passes editable JSON to this
CPython entry point and turns the returned points into Rhino geometry.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re

import numpy as np

from .gcode import generate
from .gcode_simulation import load_gcode
from .model import VaseModel
from .profiles import PrintSettings, validate_settings
from .weave import WeaveParams, validate as validate_weave

SCHEMA = 'vase-studio-gh-request-v1'
RUNTIME_VERSION = '1.0.0'
SETTINGS_KEYS = frozenset(('printer', 'nozzle', 'material', 'layer_h', 'line_w',
    'trans_start', 'trans_end', 't_noz', 't_bed', 'fan', 'speed', 'flow_multiplier',
    'startup_mode', 'bed_level', 'flow_cali', 'continuous_wall', 'support_mode', 'min_loop_s'))
LEGACY_TEXTURE_KEYS = frozenset(('n', 'amp', 'band_rows', 'band_shift', 'wave', 'flat_h', 'ramp_h'))
TEXTURE_KEYS = LEGACY_TEXTURE_KEYS | frozenset(('amp_mode', 'amp_ratio', 'band_shift_top',
    'top_ramp_h', 'blend_turns', 'texture_frame'))
CORE_FILES = ('__init__.py', 'gcode.py', 'gcode_simulation.py', 'gh_runtime.py',
    'model.py', 'profiles.py', 'weave.py', 'stl.py', 'slicer.py', 'motion.py', 'support.py',
    'machine_start.py', 'mesh_repair.py', 'path_geometry.py')


def source_fingerprint():
    package = Path(__file__).resolve().parent
    paths = [package / name for name in CORE_FILES]
    paths.extend(path for path in (package / 'machine_presets').rglob('*') if path.is_file())
    return {path.relative_to(package).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths) if path.is_file() and '__pycache__' not in path.parts}


def _plain(value):
    """Round-trip JSON only; reject NaN/infinity and hidden Python objects."""
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def prepare_request(model, params, settings, model_path='input/model.stl'):
    """Capture the same analysed STL job without copying it or generating code."""
    if not model.analyzed:
        raise ValueError('模型尚未完成分析，不能导出可重算任务。')
    source = Path(model.path)
    if not source.is_file():
        raise ValueError('原始 STL 不存在，无法携带输入模型。')
    unit = 'cm' if math.isclose(model.scale, 10., abs_tol=1e-12) else 'mm'
    if not math.isclose(model.scale, 10. if unit == 'cm' else 1., abs_tol=1e-12):
        raise ValueError('当前模型使用了尚未支持的导入单位缩放。')
    request = {'schema': SCHEMA, 'runtime_version': RUNTIME_VERSION,
        'model': {'path': str(model_path).replace('\\', '/'), 'unit': unit,
                  'name': model.name, 'scale': 1., 'repair': bool(getattr(model,'repair_requested',False)),
                  'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                  'imported_size_mm': [float(v) for v in model.mesh.size]},
        'settings': {key: getattr(settings, key) for key in SETTINGS_KEYS},
        'texture': {key: getattr(params, key) for key in TEXTURE_KEYS},
        'engine_sources': source_fingerprint(),
        'scope': 'STL mesh to editable weave and print parameters; shared desktop Python engine.',
        'unsupported': ['Reverse engineering arbitrary G-code',
                        'Independent twist parameter (not implemented by this platform)']}
    return _plain(request)


def _read_json(path):
    def invalid(value):
        raise ValueError('任务 JSON 含非有限数值：' + value)
    return json.loads(Path(path).read_text(encoding='utf-8-sig'), parse_constant=invalid)


def _make_settings(values):
    if not isinstance(values, dict) or set(values) - SETTINGS_KEYS:
        raise ValueError('打印参数包含未知字段。')
    # Older complete snapshots predate support checks. The default only
    # reports geometry and leaves every executable command unchanged.
    values = dict(values)
    values.setdefault('support_mode', 'check')
    values.setdefault('min_loop_s', 0.)
    if SETTINGS_KEYS - set(values):
        raise ValueError('打印参数快照不完整：' + ', '.join(sorted(SETTINGS_KEYS - set(values))))
    for key in ('bed_level', 'flow_cali', 'continuous_wall'):
        if type(values[key]) is not bool:
            raise ValueError(key + ' 必须是布尔值。')
    return PrintSettings(**_plain(values))


def _make_texture(values):
    if not isinstance(values, dict) or set(values) - TEXTURE_KEYS or LEGACY_TEXTURE_KEYS - set(values):
        raise ValueError('纹理参数字段不完整或含未知字段。')
    values = dict(values)
    defaults = WeaveParams()
    for key in TEXTURE_KEYS - LEGACY_TEXTURE_KEYS:
        values.setdefault(key, getattr(defaults,key))
    for key in TEXTURE_KEYS - {'wave','amp_mode','texture_frame'}:
        if key=='band_shift_top' and values[key] is None:
            continue
        try:
            value = float(values[key])
        except (TypeError, ValueError):
            raise ValueError(key + ' 必须是有限数值。') from None
        if isinstance(values[key], bool) or not math.isfinite(value):
            raise ValueError(key + ' 必须是有限数值。')
        if key in ('n', 'band_rows') and int(value) != value:
            raise ValueError(key + ' 必须是有限整数。')
    return WeaveParams(**_plain(values))


def _body_and_paths(gcode_path):
    text = Path(gcode_path).read_text(encoding='utf-8')
    start_token, end_token = '; KERNEL_BODY_START\n', '; KERNEL_BODY_END\n'
    if text.count(start_token) != 1 or text.count(end_token) != 1:
        raise ValueError('生成文件没有唯一的模型主体边界。')
    body = text.split(start_token, 1)[1].split(end_token, 1)[0]
    lines = text.splitlines()
    first_line = lines.index('; KERNEL_BODY_START') + 1
    final_line = lines.index('; KERNEL_BODY_END') + 1
    data = load_gcode(gcode_path)
    moves, paths, travel_paths = [], [], []
    active, active_kind = None, None
    for event in data.events:
        if not first_line < event.line_number < final_line:
            continue
        if not re.match(r'^G(?:0?0|0?1)(?:\s|$)', event.command, re.I):
            continue
        if event.kind not in ('extrude', 'travel', 'retract', 'prime'):
            active, active_kind = None, None
            continue
        record = {'line_number': event.line_number, 'start': event.start, 'end': event.end,
                  'e': event.extrusion_delta, 'feed': event.feed_mm_min, 'kind': event.kind}
        moves.append(record)
        if event.start is None or event.end is None or event.start == event.end:
            active, active_kind = None, None
            continue
        kind = 'extrude' if event.kind == 'extrude' else 'travel'
        if (active is None or active_kind != kind or tuple(active[-1]) != event.start
                or len(active) >= 12000):
            active = [list(event.start)]
            (paths if kind == 'extrude' else travel_paths).append(active)
            active_kind = kind
        active.append(list(event.end))
    result = {'schema': 'vase-studio-gh-path-v1', 'units': 'mm',
              'extrusion_mode': 'relative', 'feed_units': 'mm/min',
              'scope': 'KERNEL_BODY only; initial positioning included where coordinates are known.',
              'paths': paths, 'travel_paths': travel_paths, 'moves': moves,
              'model_bounds': data.model_bounds,
              'source_gcode_sha256': hashlib.sha256(Path(gcode_path).read_bytes()).hexdigest()}
    return body, result


def run_request(request_path, output_dir):
    """Re-slice the bundled STL with editable parameters and write result files.

    ``model.path`` resolves from the request directory, so a copied bundle has
    no dependency on the author's desktop. Absolute paths are allowed when a
    GH user intentionally chooses a replacement mesh. Input files are not
    modified. The caller should provide a fresh output directory per solution.
    """
    request_path, output_dir = Path(request_path).resolve(), Path(output_dir).resolve()
    request = _read_json(request_path)
    if not isinstance(request, dict) or request.get('schema') != SCHEMA:
        raise ValueError('不是支持的 Grasshopper 重算任务格式。')
    settings, params = _make_settings(request.get('settings')), _make_texture(request.get('texture'))
    specification = request.get('model')
    if not isinstance(specification, dict) or specification.get('unit') not in ('mm', 'cm'):
        raise ValueError('模型必须明确指定 mm 或 cm 单位。')
    model_path = Path(specification.get('path', ''))
    if not model_path.is_absolute():
        model_path = request_path.parent / model_path
    model_path = model_path.resolve()
    if not model_path.is_file() or model_path.suffix.lower() != '.stl':
        raise ValueError('任务输入必须是可读取的 STL 文件。')
    source_hash = hashlib.sha256(model_path.read_bytes()).hexdigest()
    expected_hash = specification.get('sha256')
    if expected_hash and expected_hash != source_hash:
        raise ValueError('STL 与本次任务快照不一致；替换模型时请更新或清除模型 SHA256。')
    scale = float(specification.get('scale', 1.))
    if not math.isfinite(scale) or not 0.01 <= scale <= 100:
        raise ValueError('模型整体缩放必须在 0.01～100 之间。')
    if not math.isfinite(settings.layer_h) or settings.layer_h <= 0:
        raise ValueError('层高必须为正有限数值。')
    repair = specification.get('repair', False)
    if type(repair) is not bool:
        raise ValueError('模型修复选项必须是布尔值。')
    model = VaseModel(str(model_path), layer_height=settings.layer_h, unit=specification['unit'],
                      printer=settings.printer, line_width=settings.line_w,repair=repair)
    model.name = str(specification.get('name') or model_path.name)
    if scale != 1.:
        center = np.array((model.bed_center[0], model.bed_center[1], 0.))
        model.mesh = model.mesh.copy_with((model.mesh.tris - center) * scale + center)
        model.height = float(model.mesh.height)
        model.n_layers = int(math.ceil(model.height / model.layer_height - 1e-9))
        model.unit_note += '；整体缩放 ×%g' % scale
    if model.n_layers <= 0 or model.n_layers > 10000:
        raise ValueError('重算层数应在 1～10000 之间。')
    model.analyze()
    if not model.printable:
        raise ValueError('模型检查未通过：' + '；'.join(model.errors))
    issues = list(validate_settings(settings, model)) + list(validate_weave(model, params)[0])
    errors = [issue.msg for issue in issues if issue.level == 'error']
    if errors:
        raise ValueError('任务参数检查未通过：' + '；'.join(errors))
    output_dir.mkdir(parents=True, exist_ok=True)
    gcode_path, body_path = output_dir / 'generated.gcode', output_dir / 'body.gcode'
    path_json, mesh_json = output_dir / 'path.json', output_dir / 'mesh.json'
    stats = generate(model, params, str(gcode_path), settings=settings)
    body, geometry = _body_and_paths(gcode_path)
    with body_path.open('w', encoding='utf-8', newline='\n') as stream:
        stream.write(body)
    path_json.write_text(json.dumps(geometry, ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
    mesh_json.write_text(json.dumps({'schema': 'vase-studio-gh-mesh-v1', 'units': 'mm',
        'triangles': model.mesh.tris.tolist()}, separators=(',', ':'), allow_nan=False), encoding='utf-8')
    sources = source_fingerprint()
    result = {'schema': 'vase-studio-gh-result-v1', 'runtime_version': RUNTIME_VERSION,
        'gcode_path': str(gcode_path), 'body_path': str(body_path), 'path_json': str(path_json),
        'mesh_json': str(mesh_json), 'request_sha256': hashlib.sha256(request_path.read_bytes()).hexdigest(),
        'source_stl_sha256': source_hash, 'body_sha256': hashlib.sha256(body.encode('utf-8')).hexdigest(),
        'engine_sources': sources, 'engine_sources_match_snapshot': sources == request.get('engine_sources'),
        'model_size_mm': [float(v) for v in model.mesh.size], 'model_scale': scale,
        'model_kind': model.kind, 'layers': model.n_layers,
        'geometry': {'moves': len(geometry['moves']), 'extrusion_paths': len(geometry['paths']),
                     'travel_paths': len(geometry['travel_paths'])},
        'stats': stats, 'warnings': [issue.msg for issue in issues if issue.level == 'warn'],
        'physical_execution_verified': False}
    result_path = output_dir / 'result.json'
    result['result_path'] = str(result_path)
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Rebuild an exported Vase Studio Grasshopper job offline.')
    parser.add_argument('request', help='request.json path')
    parser.add_argument('output', help='fresh output directory')
    arguments = parser.parse_args(argv)
    result = run_request(arguments.request, arguments.output)
    print(json.dumps({'result_path': result['result_path'], 'body_sha256': result['body_sha256']}, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
