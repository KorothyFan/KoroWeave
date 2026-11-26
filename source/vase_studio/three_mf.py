"""Offline Bambu-compatible sliced task export, preserving exact G-code bytes.

The source STL is read only. Task archives contain no re-sliceable mesh.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
from pathlib import Path
import tempfile
import zipfile
from xml.etree import ElementTree as ET

import numpy as np
from PIL import Image

from . import __version__, __edition__
from .gcode import generate
from .gcode_archive import GCODE_MEMBER, MAX_GCODE_BYTES, read_gcode_bytes
from .profiles import PRINTERS, MATERIALS
from .machine_start import supports_official, filament_profile_name
from .path_geometry import PreparedPath
from .bead_render import project_points, render_beads

CORE='http://schemas.microsoft.com/3dmanufacturing/core/2015/02'
REL='http://schemas.openxmlformats.org/package/2006/relationships'
MODEL_REL='http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel'
MACHINE_IDS={'A1mini':'N1','A1':'N2S','P2S':'N7'}
FILAMENT_IDS={key:value.get('filament_id','') for key,value in MATERIALS.items()}
SLICED_COMPATIBILITY_VERSION='02.09.01.70'


def _xml(root):return ET.tostring(root,encoding='utf-8',xml_declaration=True)
def _json(value):return json.dumps(value,ensure_ascii=False,allow_nan=False,indent=2).encode('utf-8')
def _meta(parent,key,value):ET.SubElement(parent,'metadata',key=key,value=str(value))


def _relationships(items):
    root=ET.Element('Relationships',xmlns=REL)
    for i,(target,kind) in enumerate(items,1):ET.SubElement(root,'Relationship',Target=target,Id='rel-'+str(i),Type=kind)
    return _xml(root)


def _project(settings):
    pr=PRINTERS[settings.printer];mat=MATERIALS[settings.material]
    x,y,z=pr['build']
    return {'printer_technology':'FFF','printer_model':pr['model'],'printer_variant':str(settings.nozzle),
        'printer_settings_id':pr['model']+' '+str(settings.nozzle)+' nozzle',
        'gcode_flavor':'marlin','nozzle_diameter':[str(settings.nozzle)],'filament_diameter':['1.75'],
        'filament_type':[mat['filament_type']],'filament_ids':[FILAMENT_IDS[settings.material]],
        'filament_settings_id':[filament_profile_name(settings.printer,settings.nozzle,settings.material)
            if supports_official(settings.printer,settings.nozzle,settings.material) else mat['display']],
        'filament_vendor':['Bambu Lab' if settings.material=='PLA-Translucent' else 'Generic'],
        'filament_colour':['#287C71'],
        'filament_density':[str(settings.density)],'filament_flow_ratio':[str(settings.effective_flow_ratio)],
        'nozzle_temperature':[str(int(settings.t_noz['other']))],
        'nozzle_temperature_initial_layer':[str(int(settings.t_noz['first']))],
        'textured_plate_temp':[str(int(settings.t_bed['other']))],
        'textured_plate_temp_initial_layer':[str(int(settings.t_bed['first']))],
        'curr_bed_type':'Textured PEI Plate','printable_area':[f'0x0',f'{x}x0',f'{x}x{y}',f'0x{y}'],
        'printable_height':str(z),'layer_height':str(settings.layer_h),'initial_layer_print_height':str(settings.layer_h),
        'line_width':str(settings.line_w),'outer_wall_line_width':str(settings.line_w),
        'outer_wall_speed':str(settings.speed['other']),'initial_layer_speed':str(settings.speed['first']),
        'wall_loops':'1','sparse_infill_density':'0%','top_shell_layers':'0','bottom_shell_layers':'0',
        'spiral_mode':'0','enable_support':'0','enable_prime_tower':'0'}


def _entries(model,params,settings,stats,thumbnail):
    if settings.printer not in MACHINE_IDS:
        raise ValueError('3MF 导出目前支持 A1 mini、A1 和 P2S')
    types=ET.Element('Types',xmlns='http://schemas.openxmlformats.org/package/2006/content-types')
    for ext,kind in [('rels','application/vnd.openxmlformats-package.relationships+xml'),
        ('model','application/vnd.ms-package.3dmanufacturing-3dmodel+xml'),('png','image/png'),
        ('gcode','text/x.gcode'),('config','application/xml'),('json','application/json'),('md5','text/plain')]:
        ET.SubElement(types,'Default',Extension=ext,ContentType=kind)
    # The native importer uses this prefix to select its sliced-plate path.
    # Keep the actual generator separately; this is a compatibility marker,
    # not a claim that Bambu Studio generated these custom toolpaths.
    application='BambuStudio-'+SLICED_COMPATIBILITY_VERSION
    core=(f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xml:lang="en-US" xmlns="{CORE}" '
        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">'
        f'<metadata name="Application">{application}</metadata>'
        f'<metadata name="VaseStudio:Generator">Vase Studio-{__version__}</metadata>'
        '<metadata name="BambuStudio:3mfVersion">1</metadata>'
        '<metadata name="CoordinateSystem">original_coordinate</metadata>'
        '<metadata name="Description">Vase Studio sliced toolpaths; edit parameters in Vase Studio.</metadata>'
        '<resources/><build/></model>').encode('utf-8')
    config=ET.Element('config')
    plate=ET.SubElement(config,'plate')
    for k,v in [('plater_id',1),('plater_name','Vase Studio'),('locked','false'),('filament_maps',1)]:_meta(plate,k,v)
    _meta(plate,'gcode_file',GCODE_MEMBER)
    _meta(plate,'thumbnail_file','Metadata/plate_1.png')
    custom={'application':'Vase Studio','version':__version__,'edition':__edition__,
        'kind':'sliced','source_name':Path(model.path).name,
        'source_sha256':getattr(model,'source_sha256',None),'parameters':vars(params),'printing':vars(settings),
        'estimates_scope':'model motion only; excludes preparation and heating',
        'geometry_scope':'exact generated G-code'}
    entries={'[Content_Types].xml':_xml(types),'3D/3dmodel.model':core,
        '_rels/.rels':_relationships([('/3D/3dmodel.model',MODEL_REL),
            ('/Metadata/plate_1.png',REL+'/metadata/thumbnail')]),
        'Metadata/model_settings.config':_xml(config),'Metadata/project_settings.config':_json(_project(settings)),
        'Metadata/vase_studio.json':_json(custom),'Metadata/plate_1.png':thumbnail}
    _validate_sliced_settings(settings)
    custom.update(compatibility_target='BambuStudio-'+SLICED_COMPATIBILITY_VERSION,
        application_marker_scope='Native sliced-plate import compatibility; actual generator is Vase Studio.',
        printer_execution_verified=False)
    entries['Metadata/vase_studio.json']=_json(custom)
    picture=Image.open(io.BytesIO(thumbnail)).convert('RGB')
    picture.thumbnail((128,128))
    small=io.BytesIO();picture.save(small,format='PNG')
    entries['Metadata/plate_1_small.png']=small.getvalue()
    root=ET.Element('config');header=ET.SubElement(root,'header')
    ET.SubElement(header,'header_item',key='X-BBL-Client-Type',value='vase-studio')
    ET.SubElement(header,'header_item',key='X-BBL-Client-Version',value=__version__)
    plate=ET.SubElement(root,'plate')
    for k,v in [('index',1),('printer_model_id',MACHINE_IDS[settings.printer]),
        ('nozzle_diameters',settings.nozzle),('extruder_type',0),('nozzle_volume_type',0),
        ('prediction',int(math.ceil(stats['seconds']))),('weight',f"{stats['weight_g']:.3f}"),
        ('timelapse_type',-1),('pause_count',0),('outside','false'),('support_used','false'),
        ('label_object_enabled','false'),('filament_maps',1)]:_meta(plate,k,v)
    ET.SubElement(plate,'filament',id='1',tray_info_idx=FILAMENT_IDS[settings.material],
        type=MATERIALS[settings.material]['filament_type'],color='#287C71',used_m=f"{stats['filament_mm']/1000:.6f}",
        used_g=f"{stats['weight_g']:.6f}",group_id='0',nozzle_diameter=f'{settings.nozzle:.2f}',
        volume_type='Standard',used_for_object='true',used_for_support='false',directly_used='true',
        total_load_time='0',total_unload_time='0')
    ET.SubElement(plate,'nozzle',id='0',extruder_id='1',nozzle_diameter=str(settings.nozzle),volume_type='Standard')
    entries['Metadata/slice_info.config']=_xml(root)
    entries['Metadata/_rels/model_settings.config.rels']=_relationships([
        ('/'+GCODE_MEMBER,'http://schemas.bambulab.com/package/2021/gcode')])
    entries['Metadata/filament_sequence.json']=_json({'plate_1':{'nozzle_sequence':[0],'optimal_assignment':[0],'sequence':[1]}})
    return entries


def _validate_sliced_settings(settings):
    if not supports_official(settings.printer,settings.nozzle,settings.material):
        raise ValueError('切片任务 3MF 仅支持已验证档案的 A1 mini / A1 / P2S、0.4 / 0.8 mm、Generic PLA / PETG / Bambu PLA Translucent')
    if not FILAMENT_IDS.get(settings.material):
        raise ValueError('切片任务 3MF 缺少所选耗材的官方 ID，不能借用其他耗材身份')


def verify_sliced_3mf(path,expected_gcode=None):
    """Check the native import links and consistent machine/material metadata.

    This checks the archive contract, not firmware execution or GUI delivery.
    Read entries in memory without extracting archive paths to the filesystem.
    """
    data=read_gcode_bytes(path)
    if expected_gcode is not None and data!=expected_gcode:
        raise ValueError('切片任务 3MF 打包改变了 G-code 内容')
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:raise ValueError('切片任务 3MF ZIP 校验失败')
        names=set(archive.namelist())
        for name in ('3D/3dmodel.model','_rels/.rels','Metadata/model_settings.config',
            'Metadata/_rels/model_settings.config.rels','Metadata/project_settings.config',
            'Metadata/slice_info.config','Metadata/filament_sequence.json','Metadata/plate_1.png',
            'Metadata/plate_1_small.png','Metadata/vase_studio.json'):
            if name not in names:raise ValueError('切片任务 3MF 缺少条目：'+name)
        core=ET.fromstring(archive.read('3D/3dmodel.model'))
        metadata={item.get('name'):item.text for item in core.findall('{'+CORE+'}metadata')}
        if not metadata.get('Application','').startswith('BambuStudio-'):
            raise ValueError('切片任务 3MF 的 Application 兼容标记无效')
        for source,target,kind in (('_rels/.rels','/3D/3dmodel.model',MODEL_REL),
            ('Metadata/_rels/model_settings.config.rels','/'+GCODE_MEMBER,'http://schemas.bambulab.com/package/2021/gcode')):
            rels=ET.fromstring(archive.read(source))
            matches=[item for item in rels if item.get('Target')==target and item.get('Type')==kind]
            if len(matches)!=1:raise ValueError('切片任务 3MF 的关联关系无效：'+source)
        plate=ET.fromstring(archive.read('Metadata/model_settings.config')).find('plate')
        if plate is None:raise ValueError('切片任务 3MF 缺少盘配置')
        model_plate={item.get('key'):item.get('value') for item in plate.findall('metadata')}
        if model_plate.get('gcode_file')!=GCODE_MEMBER or model_plate.get('plater_id')!='1':
            raise ValueError('切片任务 3MF 的盘与 G-code 不匹配')
        project=json.loads(archive.read('Metadata/project_settings.config'))
        slice_plate=ET.fromstring(archive.read('Metadata/slice_info.config')).find('plate')
        if slice_plate is None:raise ValueError('切片任务 3MF 缺少切片盘信息')
        info={item.get('key'):item.get('value') for item in slice_plate.findall('metadata')}
        filament=slice_plate.find('filament');nozzle=slice_plate.find('nozzle')
        model_to_id={PRINTERS[key]['model']:value for key,value in MACHINE_IDS.items()}
        if info.get('printer_model_id')!=model_to_id.get(project.get('printer_model')):
            raise ValueError('切片任务 3MF 的机型信息不一致')
        if filament is None or nozzle is None:raise ValueError('切片任务 3MF 缺少耗材或喷嘴信息')
        if [filament.get('tray_info_idx')]!=project.get('filament_ids') or [filament.get('type')]!=project.get('filament_type'):
            raise ValueError('切片任务 3MF 的耗材信息不一致')
        diameter=float(project['nozzle_diameter'][0])
        diameters=[diameter]+[float(value) for value in
            (info.get('nozzle_diameters','nan'),nozzle.get('nozzle_diameter','nan'),filament.get('nozzle_diameter','nan'))]
        if not all(math.isfinite(value) and abs(value-diameter)<1e-6 for value in diameters):
            raise ValueError('切片任务 3MF 的喷嘴信息不一致')
    return dict(gcode_sha256=hashlib.sha256(data).hexdigest(),entries=len(names),
        compatibility_target=metadata['Application'],printer_model=project['printer_model'],
        filament_id=project['filament_ids'][0],nozzle_diameter=diameter)


def _thumbnail(model,params,settings):
    prepared=PreparedPath(model,params);paths=[]
    for k in range(model.n_layers):
        is_base=model.kind=='container' and k<model.bottom_layers and not settings.continuous_wall
        p=prepared.turn(k,spiral=k>0 and not is_base)
        paths.append((k,np.round(p,3)))
    points=np.concatenate([p for _,p in paths]);bounds=np.stack((points.min(0),points.max(0)))
    size=(256,256)
    camera=dict(view_name='perspective',yaw=math.radians(-32),elevation=math.radians(24),
        center=bounds.mean(0),bounds=bounds,scale=1.,origin=(0.,0.),viewport=size,pan=(0.,0.))
    mn,mx=bounds
    corners=np.array([[x,y,z] for x in (mn[0],mx[0]) for y in (mn[1],mx[1]) for z in (mn[2],mx[2])])
    projected,_=project_points(corners,camera);xy=projected-np.array((128.,132.))
    low,high=xy.min(0),xy.max(0);camera['origin']=(low+high)/2
    camera['scale']=224./max(float((high-low).max()),1.)
    gpu=None
    try:
        from .gpu_render import GpuBeadRenderer
        gpu=GpuBeadRenderer();picture,_=gpu.render(paths,settings.line_w,settings.layer_h,camera)
    except Exception:
        picture,_=render_beads(paths,settings.line_w,settings.layer_h,camera)
    finally:
        if gpu is not None:
            try:gpu.close()
            except Exception:pass
    bg=Image.new('RGBA',size,'#f1f3ef');bg.alpha_composite(picture)
    stream=io.BytesIO();bg.convert('RGB').save(stream,format='PNG')
    return stream.getvalue()


def _verify_source(model):
    expected=getattr(model,'source_sha256',None)
    if expected and hashlib.sha256(Path(model.path).read_bytes()).hexdigest()!=expected:
        raise ValueError('源 STL 已在导入后改变，请重新导入再导出')


def _target(out,overwrite):
    path=Path(out).expanduser().resolve()
    if path.suffix.lower()!='.3mf' or not path.parent.is_dir():raise ValueError('请选择现有目录内的 .3mf 路径')
    if not overwrite and path.exists():raise ValueError('目标文件已存在，请选择新的文件名')
    return path


def _publish(temp,out,overwrite):
    if overwrite:os.replace(temp,out)
    else:os.link(temp,out)


def export_sliced_3mf(model,params,settings,out,progress=None,log=None,overwrite=True):
    """Package the exact generated program as one native-compatible sliced plate."""
    _validate_sliced_settings(settings)
    if not str(out).lower().endswith('.gcode.3mf'):
        raise ValueError('切片任务包请使用 .gcode.3mf 后缀')
    target=_target(out,overwrite);_verify_source(model)
    with tempfile.TemporaryDirectory(prefix='.vase-3mf-',dir=str(target.parent)) as folder:
        temp=Path(folder);gcode=temp/'plate_1.gcode'
        stats=generate(model,params,str(gcode),settings=settings,progress=(lambda p:progress(p*.85)) if progress else None,log=log)
        data=gcode.read_bytes()
        entries=_entries(model,params,settings,stats,_thumbnail(model,params,settings))
        entries[GCODE_MEMBER]=data;entries[GCODE_MEMBER+'.md5']=hashlib.md5(data).hexdigest().upper().encode('ascii')
        entries['Metadata/vase_studio.json']=_json(dict(json.loads(entries['Metadata/vase_studio.json']),gcode_sha256=hashlib.sha256(data).hexdigest()))
        packaged=temp/'output.3mf'
        with zipfile.ZipFile(packaged,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
            for name,value in entries.items():archive.writestr(name,value)
        verification=verify_sliced_3mf(packaged,data)
        _verify_source(model);_publish(packaged,target,overwrite)
    if progress:progress(1.)
    if log:log('切片 3MF 已保存，包内 G-code 保持原始指令；请在 Bambu Studio 打开后核对机型。')
    return dict(stats,path=str(target),format='3mf',kind='sliced',gcode_member=GCODE_MEMBER,
        bytes=target.stat().st_size,gcode_sha256=hashlib.sha256(data).hexdigest(),
        requires_reslicing=False,continuous_toolpath_preserved=True,archive_verification=verification)

