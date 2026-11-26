"""Render an agent's validated job with the same rounded wall paths as the UI."""
from __future__ import annotations
import json
import math
import os
from pathlib import Path
import tempfile
import numpy as np
from PIL import Image
from .agent_api import checked_values, strict_object, file_identity, require_identity
from .path_geometry import PreparedPath
from .bead_render import camera_axes, project_points, render_beads


CAMERA_PROPERTIES={
    'view':{'type':'string','enum':['perspective','front','top']},
    'yaw_degrees':{'type':'number','minimum':-360,'maximum':360},
    'elevation_degrees':{'type':'number','minimum':5,'maximum':85},
    'zoom':{'type':'number','minimum':.25,'maximum':8},
    'pan_x':{'type':'number','minimum':-4096,'maximum':4096},
    'pan_y':{'type':'number','minimum':-4096,'maximum':4096},
    'progress':{'type':'number','minimum':0,'maximum':1},
}
RENDER_PROPERTIES={
    'model_path':{'type':'string'},'model_sha256':{'type':'string'},
    'output_path':{'type':'string','description':'新的本机 .png 路径，不覆盖已有文件。'},
    'unit':{'type':'string','enum':['mm','cm']},'repair':{'type':'boolean'},
    'width':{'type':'integer','minimum':160,'maximum':2560},
    'height':{'type':'integer','minimum':160,'maximum':2560},
    'camera':{'type':'object','additionalProperties':False,'properties':CAMERA_PROPERTIES},
}


def render_preview(engine,args):
    allowed=set(RENDER_PROPERTIES)|{'parameters','printing'}
    strict_object(args,allowed,'render_preview')
    for key in ('model_path','model_sha256','output_path'):
        if key not in args:raise ValueError('缺少 '+key)
    checked_values({k:v for k,v in args.items() if k in RENDER_PROPERTIES},RENDER_PROPERTIES,'render_preview')
    out=Path(args['output_path']).expanduser().resolve()
    if out.suffix.lower()!='.png' or not out.parent.is_dir():
        raise ValueError('output_path 必须是现有目录内的新 .png 文件')
    if out.exists():raise ValueError('预览目标已存在，请换一个新文件名')
    width,height=args.get('width',960),args.get('height',960)
    if width*height>4_194_304:raise ValueError('预览图片最多 4194304 像素')
    result,m,p,s=engine.validate(args['model_path'],model_sha256=args['model_sha256'],
        parameters=args.get('parameters'),printing=args.get('printing'),
        unit=args.get('unit','mm'),repair=args.get('repair',False))
    if not result['valid']:return {'rendered':False,'validation':result}
    key=(id(m),json.dumps(vars(p),sort_keys=True),s.continuous_wall)
    cache=getattr(engine,'_agent_preview_paths',None)
    if cache is None or cache[0]!=key:
        prepared=PreparedPath(m,p)
        paths=[]
        for k in range(m.n_layers):
            is_base=m.kind=='container' and k<m.bottom_layers and not s.continuous_wall
            points=prepared.turn(k,spiral=k>0 and not is_base)
            points=np.fromiter((round(float(v),3) for v in points.flat),dtype=np.float64,count=points.size).reshape(points.shape)
            paths.append((k,points))
        pts=np.concatenate([value for _k,value in paths])
        bounds=np.stack((pts.min(axis=0),pts.max(axis=0)))
        engine._agent_preview_paths=(key,paths,bounds)
    else:
        _key,paths,bounds=cache
    options=dict(view='perspective',yaw_degrees=-32.,elevation_degrees=24.,zoom=1.,pan_x=0.,pan_y=0.,progress=1.)
    options.update(args.get('camera') or {})
    camera={'view_name':options['view'],'yaw':math.radians(options['yaw_degrees']),
        'elevation':math.radians(options['elevation_degrees']),'center':bounds.mean(axis=0),
        'bounds':bounds,'scale':1.,'origin':(0.,0.),'viewport':(width,height),'pan':(0.,0.)}
    mn,mx=bounds
    corners=np.array([[x,y,z] for x in (mn[0],mx[0]) for y in (mn[1],mx[1]) for z in (mn[2],mx[2])])
    projected,_=project_points(corners,camera)
    offset=np.array((width/2.,height/2.+4.))
    low,high=(projected-offset).min(0),(projected-offset).max(0)
    span=np.maximum(high-low,1.)
    camera['origin']=(low+high)/2.
    camera['scale']=min(max(width-80,1)/span[0],max(height-84,1)/span[1])*.87*options['zoom']
    camera['pan']=(options['pan_x'],options['pan_y'])
    gpu=None
    fallback=None
    try:
        from .gpu_render import GpuBeadRenderer
        gpu=GpuBeadRenderer()
        picture,stats=gpu.render(paths,s.line_w,s.layer_h,camera,progress=options['progress'])
    except Exception as error:
        fallback=str(error)
        picture,stats=render_beads(paths,s.line_w,s.layer_h,camera,progress=options['progress'])
        stats.update(backend='软件兼容预览',gpu_error=fallback)
    finally:
        if gpu is not None:
            try:gpu.close()
            except Exception:pass
    # The same quiet background as the workbench, with opaque readable output.
    background=Image.new('RGBA',picture.size,'#f1f3ef')
    background.alpha_composite(picture)
    fd,temp_path=tempfile.mkstemp(suffix='.png',prefix='.vase-preview-',dir=str(out.parent))
    os.close(fd)
    try:
        background.convert('RGB').save(temp_path,format='PNG')
        require_identity(file_identity(args['model_path']),args['model_sha256'])
        os.link(temp_path,str(out))
    finally:
        Path(temp_path).unlink(missing_ok=True)
    return {'rendered':True,'path':str(out),'bytes':out.stat().st_size,'validation':result,
        'stats':stats,'camera':options,
        'scope':'与主预览相同的全部外壁路径，按实际导出精度取整；不含底填充、启动或结束动作。实际G-code请导出后在仿真器读取。'}
