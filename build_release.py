"""Build the Windows portable KoroWeave release from a prepared source folder."""
from pathlib import Path
from importlib.metadata import version
import argparse
import json
import os
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent


def create_icon(path):
    from PIL import Image, ImageDraw
    image = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, 248, 248), radius=52, fill='#e7f0e9')
    profile = [(90, 49), (166, 49), (157, 70), (154, 94), (170, 118),
               (184, 151), (177, 184), (157, 211), (99, 211), (79, 184),
               (72, 151), (86, 118), (102, 94), (99, 70)]
    draw.polygon(profile, fill='#23796b')
    mask = Image.new('L', image.size, 0)
    ImageDraw.Draw(mask).polygon(profile, fill=255)
    weave = Image.new('RGBA', image.size, (0, 0, 0, 0))
    weave_draw = ImageDraw.Draw(weave)
    for offset in range(-120, 240, 23):
        weave_draw.line((50, offset, 206, offset + 156), fill='#abd0c3', width=4)
        weave_draw.line((50, offset + 156, 206, offset), fill='#abd0c3', width=4)
    weave.putalpha(Image.composite(weave.getchannel('A'), Image.new('L', image.size), mask))
    image = Image.alpha_composite(image, weave)
    ImageDraw.Draw(image).line((90, 49, 166, 49), fill='#174f45', width=6)
    image.save(path, format='ICO', sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', default=str(ROOT/'source'), help='Source directory; defaults to this repository/source')
    parser.add_argument('--name',default='KoroWeave v0.8.3')
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('The portable build currently requires Windows x64.')
    source = Path(args.source).resolve()
    assert (source / 'run.py').is_file(), source
    assert (source / 'vase_studio/gh_export.py').is_file()
    assert '__version__ = "0.8.3"' in (source / 'vase_studio/__init__.py').read_text(encoding='utf-8')
    assert (source / 'vase_studio/support.py').is_file(), 'Support engine source is required for v0.8.3'
    icon = ROOT / 'vase_studio.ico'
    create_icon(icon)
    version_file = ROOT / 'windows_version_info.txt'
    version_file.write_text('''VSVersionInfo(
  ffi=FixedFileInfo(filevers=(0, 8, 3, 0), prodvers=(0, 8, 3, 0),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('080404B0', [
    StringStruct('CompanyName', 'KoroWeave'),
    StringStruct('FileDescription', 'KoroWeave 编织路径工作台'),
    StringStruct('FileVersion', '0.8.3'),
    StringStruct('InternalName', 'KoroWeave'),
    StringStruct('OriginalFilename', '启动 KoroWeave.exe'),
    StringStruct('ProductName', 'KoroWeave'),
    StringStruct('ProductVersion', '0.8.3')])]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])])
''', encoding='utf-8')
    spec_path = ROOT / 'KoroWeave.spec'
    spec = '''# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata
source = Path(__SOURCE__)
datas = [(str(file), 'vase_studio') for file in (source / 'vase_studio').glob('*.py')]
datas += [(str(source / 'vase_studio/gh_component.py.txt'), 'vase_studio'),
          (str(source / 'vase_studio/machine_presets'), 'vase_studio/machine_presets'),
          (str(source / '示例模型'), '示例模型'),
          (str(source / '课程连续走线示例'), '课程连续走线示例'),
          (__ICON__, '.')]
datas += copy_metadata('numpy') + copy_metadata('Pillow')
datas += [(str(file), '第三方许可') for file in (source / '第三方许可').glob('*') if file.is_file()]
a = Analysis([str(source / 'run.py')], pathex=[str(source)], binaries=[], datas=datas,
    hiddenimports=['PIL.Image', 'PIL.ImageDraw', 'PIL.ImageFont', 'PIL.GifImagePlugin',
        'moderngl', 'glcontext.wgl', 'vase_studio.gpu_render', 'vase_studio.gh_archive', 'vase_studio.gh_export',
        'vase_studio.gh_runtime', 'vase_studio.simulator_ui', 'vase_studio.simulation_animation'],
    hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=['imageio_ffmpeg'], noarchive=False, optimize=0)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='启动 KoroWeave',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False, version=__VERSION__,
    icon=__ICON__, contents_directory='程序文件')
mcp_exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='KoroWeave MCP',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=True, disable_windowed_traceback=False, version=__VERSION__,
    icon=__ICON__, contents_directory='.')
coll = COLLECT(exe, mcp_exe, a.binaries, a.datas, strip=False, upx=False, name=__RELEASE_NAME__)
'''
    spec = spec.replace('__SOURCE__', repr(str(source))).replace('__ICON__', repr(str(icon))).replace('__VERSION__', repr(str(version_file))).replace('__RELEASE_NAME__',repr(args.name))
    spec_path.write_text(spec, encoding='utf-8')
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
               '--distpath', str(ROOT / 'dist'), '--workpath', str(ROOT / 'build'), str(spec_path)]
    with (ROOT / 'pyinstaller-build.log').open('w', encoding='utf-8') as log:
        completed = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT)
    if completed.returncode:
        print((ROOT / 'pyinstaller-build.log').read_text(encoding='utf-8')[-14000:])
        raise SystemExit(completed.returncode)
    release = ROOT / 'dist' / args.name
    (release / 'KoroWeave MCP.exe').replace(release / '程序文件/KoroWeave MCP.exe')
    # Public repository documentation is copied without local publishing scripts.
    for name in ('使用说明.txt','版本更新说明.txt','使用说明.html','版本更新记录.html'):
        shutil.copy2(ROOT/'docs'/name,release/name)
    shutil.copy2(ROOT/'THIRD_PARTY_NOTICES.md',release/'程序文件/第三方许可/THIRD_PARTY_NOTICES.md')
    for notice in (ROOT/'LICENSES').glob('PyInstaller*'):
        shutil.copy2(notice,release/'程序文件/第三方许可'/notice.name)
    (release/'程序文件/构建环境.json').write_text(json.dumps({
        'python':sys.version,'platform':sys.platform,'build_command':'python build_release.py',
        'dependency_versions':{name:version(name)
            for name in ('numpy','Pillow','moderngl','glcontext','PyInstaller')}
    },ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    bundled_ffmpeg = [p for p in release.rglob('*') if p.is_file() and 'ffmpeg' in p.name.lower()]
    assert not bundled_ffmpeg, f'Portable release must not bundle FFmpeg binaries: {bundled_ffmpeg}'
    print(json.dumps({'release': str(release), 'files': len([p for p in release.rglob('*') if p.is_file()]),
                      'bytes': sum(p.stat().st_size for p in release.rglob('*') if p.is_file()),
                      'executable': str(release / '启动 KoroWeave.exe')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
