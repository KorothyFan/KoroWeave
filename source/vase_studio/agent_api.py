"""Offline, typed operations shared by the MCP server and local GUI bridge.

No arbitrary code evaluation, printer connection or external model service.
All numeric input is checked before constructors can coerce/truncate it.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

import numpy as np
from .model import VaseModel
from .weave import WeaveParams, validate, amp_limits, WAVES
from .profiles import default_settings, PrintSettings, validate_settings, PRINTERS, MATERIALS, NOZZLES, OFFICIAL_MATERIALS
from .gcode import generate
from .defaults import initial_parameters


PARAMETER_PROPERTIES = {
    'n': {'type':'integer','minimum':3,'maximum':200,'description':'一圈纹理周期数量。'},
    'band_rows': {'type':'integer','minimum':1,'maximum':40,'description':'每带圈数，不是层高。'},
    'amp': {'type':'number','minimum':.05,'description':'fixed 模式名义正负幅度，mm；实际上限随模型、波形和单元数量计算，须调用校验。'},
    'band_shift': {'type':'number','minimum':0,'maximum':1,'description':'相邻带错位，cell；1 cell=完整纹理周期。'},
    'amp_mode': {'type':'string','enum':['fixed','relative','none']},
    'amp_ratio': {'type':'number','exclusiveMinimum':0,'description':'比例，不是百分数；0.03=3%，基准=当地周长/(2π)；动态上限须调用校验，与预览和导出一致。'},
    'band_shift_top': {'type':['number','null'],'minimum':0,'maximum':1,'description':'null关闭高度渐变；非空为顶部相邻带错位，cell。'},
    'top_ramp_h': {'type':'number','minimum':0,'description':'顶部渐出高度，mm；不封顶。'},
    'blend_turns': {'type':'number','minimum':0,'maximum':1,'description':'换带相位过渡圈程。'},
    'wave': {'type':'string','enum':list(WAVES)},
    'flat_h': {'type':'number','minimum':0,'description':'平壁高度，mm。'},
    'ramp_h': {'type':'number','minimum':0,'description':'底部起伏渐入高度，mm。'},
    'texture_frame': {'type':'string','enum':['bed','follow']},
}
ZONE_SCHEMA = {'type':'object','additionalProperties':False,'properties':{
    z:{'type':'number'} for z in ('first','mid','other')}}
TEMPERATURE_SCHEMA = {'type':'object','additionalProperties':False,'properties':{
    z:{'type':'integer'} for z in ('first','mid','other')}}
PRINT_PROPERTIES = {
    'printer':{'type':'string','enum':list(PRINTERS)},
    'nozzle':{'type':'number','enum':list(NOZZLES)},
    'material':{'type':'string','enum':list(MATERIALS)},
    'layer_h':{'type':'number','minimum':.06,'maximum':.48},
    'line_w':{'type':'number','exclusiveMinimum':0,'maximum':1.20,
        'description':'名义线宽mm；常规工艺限所选喷嘴的75%～150%，且必须大于层高。'},
    'flow_multiplier':{'type':'number','minimum':.001,'maximum':3},
    'trans_start':{'type':'integer','minimum':1},'trans_end':{'type':'integer','minimum':1},
    't_noz':TEMPERATURE_SCHEMA,'t_bed':TEMPERATURE_SCHEMA,'fan':ZONE_SCHEMA,'speed':ZONE_SCHEMA,
    'startup_mode':{'type':'string','enum':['basic','vendor']},
    'bed_level':{'type':'boolean'},'flow_cali':{'type':'boolean'},'continuous_wall':{'type':'boolean'},
    'support_mode':{'type':'string','enum':['off','check','gentle']},
    'min_loop_s':{'type':'number','minimum':0,'maximum':120},
}


def strict_object(value, allowed, label):
    if not isinstance(value,dict):
        raise ValueError(label+'必须为 JSON 对象')
    extra=set(value)-set(allowed)
    if extra:
        raise ValueError(label+'包含未知字段：'+', '.join(sorted(extra)))


def checked_values(value, properties, label):
    strict_object(value,properties,label)
    for key,item in value.items():
        schema=properties[key]
        kind=schema['type']
        if item is None and isinstance(kind,list) and 'null' in kind:
            continue
        if isinstance(kind,list): kind=kind[0]
        if kind in ('number','integer'):
            if isinstance(item,bool) or not isinstance(item,(float,int)) or not math.isfinite(item):
                raise ValueError(label+'.'+key+'必须是有限数值')
            if kind=='integer' and (not isinstance(item,int)):
                raise ValueError(label+'.'+key+'必须是整数，不能自动取整')
            if ('minimum' in schema and item<schema['minimum']) or ('maximum' in schema and item>schema['maximum']):
                raise ValueError(label+'.'+key+'超出允许范围')
            if 'exclusiveMinimum' in schema and item<=schema['exclusiveMinimum']:
                raise ValueError(label+'.'+key+'必须大于 '+str(schema['exclusiveMinimum']))
        elif kind=='boolean' and type(item) is not bool:
            raise ValueError(label+'.'+key+'必须是布尔值')
        elif kind=='string' and not isinstance(item,str):
            raise ValueError(label+'.'+key+'必须是字符串')
        elif kind=='object':
            checked_values(item,schema['properties'],label+'.'+key)
        if 'enum' in schema and item not in schema['enum']:
            raise ValueError(label+'.'+key+'不是支持的选项')


def file_identity(path):
    if not isinstance(path,str) or not path or '\x00' in path:
        raise ValueError('model_path 必须是本机 STL 文件路径')
    p=Path(path).expanduser().resolve()
    if p.suffix.lower()!='.stl' or not p.is_file():
        raise ValueError('找不到 STL 文件：'+str(p))
    if p.stat().st_size>256*1024*1024:
        raise ValueError('当前接口最多分析 256 MiB 的 STL')
    digest=hashlib.sha256()
    with p.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return {'path':str(p),'sha256':digest.hexdigest(),'bytes':p.stat().st_size}


def require_identity(identity,expected):
    if not isinstance(expected,str) or len(expected)!=64 or expected.lower()!=identity['sha256']:
        raise ValueError('模型 SHA-256 不匹配；请重新 inspect_stl / get_workbench_state，不能套用其他模型的参数')


def default_parameters(model):
    return vars(initial_parameters(model))


def printing_values(printing=None, base_printing=None, model=None):
    """Choose a coherent machine/material preset before applying overrides."""
    printing = {} if printing is None else printing
    checked_values(printing, PRINT_PROPERTIES, 'printing')
    if base_printing is not None:
        result = copy.deepcopy(base_printing)
    else:
        result = vars(default_settings(
            printer=printing.get('printer', 'P2S'),
            nozzle=printing.get('nozzle', .4), material=printing.get('material', 'PETG'),
            layer_h=printing.get('layer_h', model.layer_height if model is not None else None),
            line_w=printing.get('line_w', model.line_width if model is not None else None),
            n_layers=model.n_layers if model is not None else 200, continuous_wall=True))
    for key, item in printing.items():
        if isinstance(item, dict):
            result[key].update(item)
        else:
            result[key] = item
    checked_values(result, PRINT_PROPERTIES, 'printing')
    return result


def configuration(model,parameters=None,printing=None,base_parameters=None,base_printing=None):
    parameters={} if parameters is None else parameters
    printing={} if printing is None else printing
    checked_values(parameters,PARAMETER_PROPERTIES,'parameters')
    checked_values(printing,PRINT_PROPERTIES,'printing')
    pv=copy.deepcopy(base_parameters if base_parameters is not None else default_parameters(model))
    pv.update(parameters)
    checked_values(pv,PARAMETER_PROPERTIES,'parameters')
    s=printing_values(printing,base_printing,model)
    return WeaveParams(**pv),PrintSettings(**s)


def json_safe(value):
    if isinstance(value,np.ndarray):return value.tolist()
    if isinstance(value,np.generic):return value.item()
    if isinstance(value,dict):return {str(k):json_safe(v) for k,v in value.items()}
    if isinstance(value,(tuple,list)):return [json_safe(v) for v in value]
    return value


class StudioEngine:
    def __init__(self):
        self._cache=None

    def model(self,path,unit='mm',printer='P2S',layer_height=.2,line_width=.42,repair=False,expected=None):
        if unit not in ('mm','cm'):raise ValueError('请明确使用 mm 或 cm；接口不猜测单位')
        if printer not in PRINTERS:raise ValueError('不支持的打印机')
        for label,v,lo,hi in (('layer_height',layer_height,.06,.48),('line_width',line_width,.1,1.20)):
            if isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or not lo<=v<=hi:
                raise ValueError(label+'超出支持范围')
        if type(repair) is not bool:raise ValueError('repair 必须是布尔值')
        identity=file_identity(path)
        if expected is not None:require_identity(identity,expected)
        key=(identity['sha256'],identity['path'],unit,printer,float(layer_height),float(line_width),repair)
        if self._cache is None or self._cache[0]!=key:
            m=VaseModel(identity['path'],unit=unit,printer=printer,layer_height=layer_height,line_width=line_width,repair=repair)
            if m.source_sha256!=identity['sha256']:
                raise ValueError('STL 在读取过程中改变，请重新分析')
            if m.n_layers>5000:raise ValueError('超过 5000 个分析截面，请核对模型单位/尺寸或层高')
            m.analyze()
            self._cache=(key,m,identity)
        return self._cache[1],copy.deepcopy(identity)

    def inspect(self,**args):
        count=args.pop('sample_count',12)
        include=args.pop('include_layer_table',False)
        if isinstance(count,bool) or not isinstance(count,int) or not 3<=count<=50:
            raise ValueError('sample_count 必须是 3～50 的整数')
        if type(include) is not bool:raise ValueError('include_layer_table 必须是布尔值')
        m,identity=self.model(**args)
        topo={k:m.topology[k] for k in ('boundary_edges','nonmanifold_edges','boundary_branch_vertices','component_faces')}
        sections=[]
        indices=sorted(set(np.linspace(0,m.n_layers-1,min(count,m.n_layers)).astype(int).tolist()))
        for k in indices:
            layer=m.layers[k]
            info={key:layer[key] for key in ('z','n','area','perimeter','open')}
            info.update(layer=k+1,unit='mm',equivalent_radius_mm=layer['perimeter']/(2*math.pi))
            for key in ('n_outer','relation','small_loop_count'):
                if key in layer:info[key]=layer[key]
            points=layer.get('outer')
            if points is not None and len(points)>=3:
                p=np.asarray(points); center=p.mean(0); cov=np.cov((p-center).T)
                eigenvectors=np.linalg.eigh(cov)[1]; axis=eigenvectors[:,-1]
                eigenvalues=np.linalg.eigvalsh(cov)
                info.update(outline_mm=p[::max(1,int(math.ceil(len(p)/64)))].tolist(),
                    bbox_xy_mm=[p.min(0).tolist(),p.max(0).tolist()],
                    principal_axis_degrees=float(math.degrees(math.atan2(axis[1],axis[0]))%180),
                    principal_axis_note='仅轮廓点协方差方向，圆形/近对称截面不宜据此推断扭转',
                    axis_anisotropy=float(eigenvalues[-1]/max(eigenvalues[0],1e-12)))
            sections.append(info)
        result={'model':identity,'coordinate_system':'已按单位缩放、Z落床并放置到所选打印床中心；截面XY为此坐标',
            'size_mm':m.mesh.size.tolist(),'height_mm':m.height,'layer_height_mm':m.layer_height,'layer_count':m.n_layers,
            'kind':m.kind,'printable_in_current_mode':m.printable,'topology':topo,
            'checks':[{'name':c.name,'ok':c.ok,'level':c.level,'detail':c.detail} for c in m.checks],
            'repair_report':m.repair_report,'sections':sections,'default_parameters':default_parameters(m),
            'analysis_options':{'unit':args.get('unit','mm'),'printer':m.printer,'layer_height':m.layer_height,
                                'line_width':m.line_width,'repair':args.get('repair',False)},
            'limits':'几何检查与代表截面不模拟材料下垂，不保证实机；同层多外轮廓不支持严格连续花瓶走线。'}
        if include:
            result['layer_table']=[{key:L[key] for key in ('z','n','area','perimeter','open')} for L in m.layers]
        return json_safe(result)

    def validate(self,path,parameters=None,printing=None,unit='mm',repair=False,model_sha256=None,
                 base_parameters=None,base_printing=None):
        printing={} if printing is None else printing
        checked_values(printing,PRINT_PROPERTIES,'printing')
        resolved=printing_values(printing,base_printing)
        m,identity=self.model(path,unit=unit,repair=repair,expected=model_sha256,
            printer=resolved['printer'],layer_height=resolved['layer_h'],line_width=resolved['line_w'])
        p,s=configuration(m,parameters,printing,base_parameters,base_printing)
        issues=[{'level':c.level,'message':c.name+'：'+c.detail,'source':'model'} for c in m.checks if not c.ok]
        issues.extend({'level':i.level,'message':i.msg,'source':'printing'} for i in validate_settings(s,m))
        weave_issues,notes,_=validate(m,p)
        issues.extend({'level':i.level,'message':i.msg,'source':'texture'} for i in weave_issues)
        stats=None
        if not any(i['level']=='error' for i in issues):
            # Reuse the actual generator for all-turn, machine-boundary and
            # serialized continuity checks. Nothing is sent to a printer.
            fd,temp_path=tempfile.mkstemp(suffix='.gcode',prefix='vase-agent-check-')
            os.close(fd)
            try:
                stats=generate(m,p,temp_path,settings=s)
            except Exception as exc:
                issues.append({'level':'error','message':str(exc),'source':'full_path'})
            finally:
                Path(temp_path).unlink(missing_ok=True)
        lo,hi=p.amplitude_range(m)
        result={'valid':not any(i['level']=='error' for i in issues),'model':identity,
            'parameters':vars(p),'printing':vars(s),'issues':issues,'notes':notes,
            'effective_amplitude_mm':[lo,hi],'all_turns_checked':stats is not None,
            'scope':'当前模型/配置的几何、工艺范围及实际导出路径校验；不保证实机成型'}
        if stats is not None:
            result['generation_summary']={key:stats[key] for key in ('layers','time_s','filament_mm','support','continuity') if key in stats}
        return json_safe(result),m,p,s

    def export(self,path,output_path,model_sha256,**kwargs):
        if not isinstance(output_path,str):raise ValueError('output_path 必须是明确的本机路径')
        out=Path(output_path).expanduser().resolve()
        if out.suffix.lower()!='.gcode':raise ValueError('只允许导出 .gcode 文件')
        if not out.parent.is_dir():raise ValueError('导出目录不存在，请先创建目录')
        if out.exists():raise ValueError('目标文件已存在；接口不覆盖，请选择新文件名')
        result,m,p,s=self.validate(path,model_sha256=model_sha256,**kwargs)
        if not result['valid']:return dict(result,exported=False)
        fd,temp_path=tempfile.mkstemp(suffix='.gcode',prefix='.vase-export-',dir=str(out.parent))
        os.close(fd)
        try:
            stats=generate(m,p,temp_path,settings=s)
            # Recheck source identity before publishing the generated file.
            require_identity(file_identity(path),model_sha256)
            os.link(temp_path,str(out))  # atomic create; cannot overwrite a race
        finally:
            Path(temp_path).unlink(missing_ok=True)
        return json_safe({'exported':True,'path':str(out),'bytes':out.stat().st_size,
            'model':result['model'],'parameters':vars(p),'printing':vars(s),'issues':result['issues'],
            'stats':stats,'sent_to_printer':False})

    def export_3mf(self,path,output_path,model_sha256,kind='sliced',**kwargs):
        """Publish an exact sliced task; never overwrite or send to a printer."""
        from .three_mf import export_sliced_3mf,_validate_sliced_settings
        if kind!='sliced':raise ValueError('kind 仅支持 sliced；模型 3MF 导出已移除')
        if not isinstance(output_path,str):raise ValueError('output_path 必须是明确的本机路径')
        out=Path(output_path).expanduser().resolve()
        if not out.name.lower().endswith('.gcode.3mf'):
            raise ValueError('切片任务包必须使用 .gcode.3mf 后缀')
        if not out.parent.is_dir():raise ValueError('导出目录不存在，请先创建目录')
        if out.exists():raise ValueError('目标文件已存在；接口不覆盖，请选择新文件名')
        result,m,p,s=self.validate(path,model_sha256=model_sha256,**kwargs)
        if not result['valid']:return dict(result,exported=False)
        _validate_sliced_settings(s)
        fd,temp_path=tempfile.mkstemp(suffix='.gcode.3mf',prefix='.vase-export-',dir=str(out.parent))
        os.close(fd)
        try:
            stats=export_sliced_3mf(m,p,s,temp_path,overwrite=True)
            require_identity(file_identity(path),model_sha256)
            os.link(temp_path,str(out))
        finally:
            Path(temp_path).unlink(missing_ok=True)
        stats=dict(stats,path=str(out))
        return json_safe({'exported':True,'format':'3mf','kind':kind,'path':str(out),'bytes':out.stat().st_size,
            'model':result['model'],'parameters':vars(p),'printing':vars(s),'issues':result['issues'],
            'stats':stats,'sent_to_printer':False})


def profiles():
    return {'printers':json_safe(PRINTERS),'materials':json_safe(MATERIALS),'nozzles_mm':list(NOZZLES),
        'combination_defaults':[vars(default_settings(printer=printer,nozzle=nozzle,material=material,
            continuous_wall=True)) for printer in ('A1mini','A1','P2S') for nozzle in (.4,.8) for material in OFFICIAL_MATERIALS],
        'parameter_groups':{'basic':['wave','n','band_rows','active_amplitude','band_shift'],
            'advanced':['amp_mode','top_ramp_h','texture_frame','flat_h','ramp_h'],
            'fine':['band_shift_top','blend_turns']},
        'effective_conditions':{
            'active_amplitude':'amp_mode=fixed 使用 amp(mm)；relative 使用 amp_ratio(比例)；none 保留原轮廓且纹理参数不生效。',
            'flat_h_ramp_h':'仅 container 使用；tube 模型的界面值固定为 0，不能在实时填参时设置非零。',
            'band_shift_top':'null=关闭高度错位渐变；数字=顶部错位，底部为 band_shift。',
            'texture_frame':'bed 固定打印床；follow 跟随各截面起点/轮廓局部坐标，不是通用形状扭转角估计。',
            'current_engine':'支持全局起伏、随当地周长缩放和高度错位渐变；不支持任意自定义逐层函数或运行代码。'},
        'parameter_schema':{'type':'object','additionalProperties':False,'properties':PARAMETER_PROPERTIES},
        'printing_schema':{'type':'object','additionalProperties':False,'properties':PRINT_PROPERTIES},
        'units':{'amp':'mm (名义 ±A)','amp_ratio':'0.03 = 3% of perimeter/(2π)',
                 'band_shift':'cell (完整周期)','band_shift_top':'cell','layer_h':'mm','line_w':'mm',
                 'flow_multiplier':'1.0 = 100%','flat_h':'mm','ramp_h':'mm','top_ramp_h':'mm'}}
