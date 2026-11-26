"""Export an editable GH definition and a portable copy of its shared engine."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import uuid
import zipfile

import numpy as np

from .gh_runtime import prepare_request, run_request
from .stl import Mesh
from . import __version__


ENGINE_FILES = ('__init__.py', 'stl.py', 'slicer.py', 'model.py', 'profiles.py',
                'weave.py', 'motion.py', 'machine_start.py', 'bambu_gcode.py', 'gcode.py',
                'gcode_simulation.py', 'gcode_archive.py', 'gh_runtime.py', 'support.py', 'mesh_repair.py', 'path_geometry.py')


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def export_grasshopper(model, params, settings, output_path, *, progress=None, log=None):
    """One captured task generates GH, mesh/source bundle and baseline G-code.

    The definition invokes the exact shipped CPython sources from its GhPython
    bridge. No Rhino process or GH component is required during platform export.
    Source-bundle IDs prevent a later export from overwriting an old bundle.
    """
    from .gh_archive import write_gh

    output = Path(output_path).resolve()
    if output.suffix.lower() != '.gh':
        raise ValueError('请选择 .gh 文件名。')
    if not model.analyzed or not model.printable:
        raise ValueError('模型尚未通过分析，不能导出 Grasshopper 定义。')
    source = Path(model.path)
    if not source.is_file():
        raise ValueError('输入 STL 已移动，请重新导入后导出。')
    on_disk = Mesh.from_file(str(source))
    if on_disk.tris.shape != model.raw.tris.shape or not np.array_equal(on_disk.tris, model.raw.tris, equal_nan=True):
        raise ValueError('输入 STL 在导入后发生变化，请重新导入以保证 .gh 与本次模型一致。')
    request = prepare_request(model, params, settings, model_path='input/model.stl')
    output.parent.mkdir(parents=True, exist_ok=True)
    task_id = uuid.uuid4().hex[:12]
    # Stable ASCII bundle paths also work with older IronPython installations.
    bundle_name = 'vase_gh_source_' + task_id
    archive_path = output.with_name(output.stem + '_GH完整源文件.zip')
    app = Path(__file__).resolve().parent
    if progress:progress(.03)
    with tempfile.TemporaryDirectory(prefix='.vase-gh-export-', dir=str(output.parent)) as temporary:
        staging = Path(temporary)
        bundle = staging / bundle_name
        (bundle / 'input').mkdir(parents=True)
        engine = bundle / 'engine/vase_studio'
        engine.mkdir(parents=True)
        for name in ENGINE_FILES:
            shutil.copy2(app / name, engine / name)
        shutil.copytree(app / 'machine_presets', engine / 'machine_presets',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        shutil.copy2(source, bundle / 'input/model.stl')
        _json(bundle / 'request.json', request)
        (bundle / 'requirements.txt').write_text('numpy>=1.24,<3\n', encoding='utf-8')
        launcher = '''"""Rebuild this task with the bundled platform sources, offline."""
from pathlib import Path
import argparse
import sys
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'engine'))
from vase_studio.gh_runtime import run_request
if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Rebuild an editable Vase Studio GH task')
    parser.add_argument('request', nargs='?', default=str(ROOT / 'request.json'))
    parser.add_argument('--output', default=str(ROOT / 'rebuilt'))
    args = parser.parse_args()
    run_request(args.request, args.output)
'''
        (bundle / 'rebuild.py').write_text(launcher, encoding='utf-8')
        bridge = (app / 'gh_component.py.txt').read_text(encoding='utf-8')
        bridge = bridge.replace('__BUNDLE_DIRECTORY__', repr(bundle_name))
        with (bundle / 'gh_component.py').open('w', encoding='utf-8', newline='\n') as stream:
            stream.write(bridge)
        if progress:progress(.12)
        if log:log('已保存本次模型、参数和生成源码，正在生成对应 G-code…')
        result = run_request(bundle / 'request.json', bundle / 'baseline')
        # Baseline metadata travels with the bundle; temporary staging paths
        # disappear as soon as the export is published.
        for key in ('gcode_path', 'body_path', 'path_json', 'mesh_json', 'result_path'):
            result[key] = Path(result[key]).relative_to(bundle).as_posix()
        result['stats']['path'] = result['gcode_path']
        result['paths_relative_to'] = 'source_bundle'
        _json(bundle / 'baseline/result.json', result)
        if log:
            support = result['stats']['support']
            log('承托辅助 %s：检查 %d 圈，提示 %d 圈，大偏移 %d 圈，轻度减速 %d 圈；仅为投影几何近似。'
                % (support['mode'],support['checked_turns'],support['risk_turns'],support['severe_turns'],support['slowed_turns']))
        if progress:progress(.65)
        inputs = [
            {'name': 'ModelFile', 'kind': 'text', 'value': 'input/model.stl',
             'description': 'Bundled STL input; relative to the companion source folder.'},
            {'name': 'TextureJSON', 'kind': 'text', 'value': json.dumps(request['texture'], ensure_ascii=False, indent=2),
             'description': 'Editable weave parameters; the full platform algorithm is included.'},
            {'name': 'SettingsJSON', 'kind': 'text', 'value': json.dumps(request['settings'], ensure_ascii=False, indent=2),
             'description': 'Editable printer, layer, line width, speed, extrusion and startup settings.'},
            {'name': 'ModelScale', 'kind': 'number', 'value': 1.0, 'min': .1, 'max': 3.0,
             'description': 'Uniform scale applied after the explicit STL unit conversion.'},
            {'name': 'PythonExe', 'kind': 'text', 'value': 'python',
             'description': 'Python 3.9+ executable with NumPy, or its full local path.'},
        ]
        outputs = [{'name': name, 'description': description} for name, description in (
            ('Model', 'Rebuilt input mesh in printer coordinates (mm).'),
            ('Path', 'Recomputed extrusion polylines, with no fabricated travel links.'),
            ('Travel', 'Recomputed travel polylines, separate from deposited paths.'),
            ('Gcode', 'Recomputed complete G-code; body and machine routines also available separately.'),
            ('Info', 'Task validation, source version and recomputation result.'))]
        definition = staging / output.name
        graph_report = write_gh(definition, bridge, inputs, outputs)
        graph_report['path'] = output.name
        (bundle / 'README.md').write_text('''# Vase Studio 可编辑 Grasshopper 源文件

这份定义从随包 STL 和可编辑参数重新切片、生成路径与 G-code。它通过内置 GhPython（旧版 IronPython 脚本组件）调用随包 CPython 引擎，使用与平台相同的完整源码，没有 Bifocals 或其他第三方 GH 几何插件。日常在平台里导出不需要安装或启动 Rhino。

## 提交与换电脑

请将 .gh 与旁边的 vase_gh_source_* 文件夹一起复制，或直接解压对应“GH完整源文件.zip”。STL、脚本源码、机型数据、参数和基线输出均在源文件夹中；路径不依赖原电脑桌面。

在 Grasshopper 中打开 .gh 后，修改 TextureJSON / SettingsJSON 面板或 ModelScale 滑块可重新生成。ModelFile 可更换输入 STL，模型单位由 request.json 的 model.unit 明确指定。PythonExe 填装有 NumPy 的 Python 3.9+ 命令或完整路径。换电脑先执行 python -m pip install -r requirements.txt。GhPython 源码在组件编辑器和 gh_component.py 中，全部计算源码在 engine/vase_studio/。

也可在没有 Rhino 的电脑运行 python rebuild.py，在 rebuilt/ 中重算 generated.gcode、body.gcode、path.json 与 mesh.json。GH 改参数的输出先写临时目录，不覆盖随包 baseline/。

SettingsJSON 中 support_mode 可取 off（关闭）、check（仅检查，默认）、gentle（轻度减速）。承托辅助只比较前后外圈的 XY 投影；偏移超过 0.25 倍线宽时提示，达到 0.75 倍线宽时记为大偏移。轻度模式最多将中等偏移圈减速 15%，大偏移仅提示，不自动减速。不改变模型坐标、挤出量、温度或风扇，不是重力下垂仿真，阈值未经实机标定。

## 范围与验证

本轮支持已通过检查的 STL 敞口容器、通筒或开放单壁曲面。TextureJSON 包含固定/相对幅度、顶部渐出、累计错位渐变、换带过渡和纹理参照。STL 已有扭转由网格保留，跟随截面只控制纹理方向。request.json 的 model.repair 记录内存修复开关，重算使用同一修复流程；原输入 STL 保留。SettingsJSON 的 min_loop_s 控制每圈最短运动时间，0 关闭。不能从任意外部 G-code 逆向恢复设计源文件。

平台导出与随包源码重建、GH 归档读取是分别验证的层级。当前电脑没有 Rhino/Grasshopper 运行环境，未实际加载并求解脚本组件，也未验证 GH 改参数后的视窗结果；官方文件库读取不等于组件求解。机器启停与校准来自所选模板，均不代表经过实机打印。
''', encoding='utf-8')
        source_files = []
        for file in sorted(bundle.rglob('*')):
            if file.is_file() and '__pycache__' not in file.parts and file.suffix != '.pyc':
                source_files.append({'path': file.relative_to(bundle).as_posix(),
                                     'sha256': _sha(file), 'bytes': file.stat().st_size})
        manifest = {'schema': 'vase-studio-gh-export-v1', 'task_id': task_id,
                    'app_version': __version__,
                    'definition': output.name, 'definition_sha256': _sha(definition),
                    'source_bundle': bundle_name, 'input_model_sha256': _sha(bundle / 'input/model.stl'),
                    'python': platform.python_version(), 'numpy': np.__version__,
                    'same_platform_sources': True, 'grasshopper_runtime_solved': False,
                    'validation_scope': 'Shared-engine offline regeneration and archive structure; not GH component solving.',
                    'files': source_files, 'graph': graph_report, 'baseline': result}
        _json(bundle / 'manifest.json', manifest)
        zip_output = staging / archive_path.name
        with zipfile.ZipFile(zip_output, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.write(definition, output.name)
            for file in sorted(bundle.rglob('*')):
                if file.is_file() and '__pycache__' not in file.parts and file.suffix != '.pyc':
                    archive.write(file, bundle_name + '/' + file.relative_to(bundle).as_posix())
        with zipfile.ZipFile(zip_output) as archive:
            if archive.testzip() is not None:
                raise ValueError('GH 源文件压缩包校验失败。')
        if progress:progress(.92)
        # Publish companions before replacing the definition that references them.
        final_bundle = output.parent / bundle_name
        os.replace(bundle, final_bundle)
        try:
            os.replace(zip_output, archive_path)
            os.replace(definition, output)
        except Exception:
            # Keep complete sources for recovery if final publication is interrupted.
            raise
    if progress:progress(1.)
    if log:log('已导出 .gh 和完整源文件包：' + str(output))
    return {'gh_path': str(output), 'source_dir': str(final_bundle),
            'zip_path': str(archive_path),
            'gcode_path': str(final_bundle / 'baseline/generated.gcode'),
            'manifest_path': str(final_bundle / 'manifest.json'),
            'task_id': task_id, 'grasshopper_runtime_solved': False,
            'support': result['stats']['support']}
