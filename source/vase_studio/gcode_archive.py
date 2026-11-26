"""Read plain G-code or one checked 3MF plate without rendering dependencies."""
from pathlib import Path
import hashlib
import re
import zipfile


GCODE_MEMBER = 'Metadata/plate_1.gcode'
MAX_GCODE_BYTES = 256 * 1024 * 1024


def read_gcode_bytes(path, max_bytes=MAX_GCODE_BYTES):
    """Read in memory; never extract archive paths to the filesystem."""
    source = Path(path)
    if source.suffix.lower() != '.3mf':
        if source.stat().st_size > max_bytes:
            raise ValueError('G-code 超过回放大小限制')
        return source.read_bytes()
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            names = [entry.filename.casefold() for entry in entries]
            if len(names) != len(set(names)):
                raise ValueError('3MF 包含重复条目，无法确定实际轨迹')
            candidates = [entry for entry in entries if re.fullmatch(
                r'Metadata/plate_[1-9]\d*\.gcode', entry.filename, re.I)]
            if not candidates:
                raise ValueError('这是模型 3MF，未包含回放轨迹；请在切片软件中重新切片，或在工作台另行导出 G-code 用于回放')
            if len(candidates) != 1:
                raise ValueError('当前回放只支持单板切片 3MF，请分别导出每一板')
            member = candidates[0]
            if member.file_size > max_bytes:
                raise ValueError('3MF 内解压后的 G-code 超过回放大小限制')
            with archive.open(member) as stream:
                data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError('3MF 内 G-code 超过回放大小限制')
            checksum = member.filename + '.md5'
            if checksum not in archive.namelist():
                raise ValueError('切片 3MF 缺少 G-code MD5 校验')
            if archive.getinfo(checksum).file_size > 128:
                raise ValueError('3MF 的 MD5 校验格式无效')
            expected = archive.read(checksum).decode('ascii').strip()
            if not re.fullmatch('[0-9a-fA-F]{32}', expected) or hashlib.md5(data).hexdigest() != expected.lower():
                raise ValueError('3MF 内 G-code MD5 校验失败，文件可能损坏')
            return data
    except (zipfile.BadZipFile, UnicodeError, RuntimeError) as error:
        raise ValueError('无法读取切片 3MF：' + str(error)) from error
