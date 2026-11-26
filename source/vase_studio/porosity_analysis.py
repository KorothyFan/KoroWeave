"""Bounded, camera-defined openness search on actual nominal wall toolpaths.

Scores are mean transparent pixels in four fixed central side-wall windows.
They are NOT surface/volume porosity, material physics or a global optimum.
Only relief amplitude and constant band shift change in the candidate copies.
No settings, models or printer are written.
"""
from __future__ import annotations
import copy
import math
import time
import numpy as np
from PIL import Image, ImageFilter
from .weave import validate, amp_limits
from .path_geometry import PreparedPath, turn_projection_intersects

METHOD = 'four-view-nominal-transparency-20261105'
MAX_POINTS = 1_200_000
MAX_LAYERS = 3000


def _cancel(event):
    if event is not None and event.is_set():
        raise InterruptedError('已取消镂空依据计算；原参数未改变')


def candidate_values(current):
    """Both endpoints retained: a full-period blend differs from zero blend."""
    return sorted({round(i*.05,6) for i in range(21)} | {.48,.52,round(float(current),6)})


def refined_values(rows, seen):
    best=sorted(rows,key=lambda r:(-r['mean_fraction'],r['shift']))[:2]
    return sorted({round(max(0.,min(1.,r['shift']+d)),6)
        for r in best for d in (-.02,-.01,.01,.02)}-set(seen))


def snapshot_contours(model,event=None):
    if not 1<=model.n_layers<=MAX_LAYERS:
        raise ValueError(f'本次计算支持1～{MAX_LAYERS}圈，当前{model.n_layers}圈；不通过抽层估算')
    contours={};points=0
    for k in range(model.n_layers):
        _cancel(event)
        q,n,_,_=model.contour(k)
        q,n=np.array(q,dtype=float,copy=True),np.array(n,dtype=float,copy=True)
        if q.ndim!=2 or q.shape[1]!=2 or n.shape!=q.shape or not np.isfinite(q).all() or not np.isfinite(n).all():
            raise ValueError(f'第{k+1}圈基础轮廓含无效坐标')
        points+=len(q)+1
        if points>MAX_POINTS:
            raise ValueError(f'完整路径超过{MAX_POINTS:,}点的计算预算；请先简化模型。未抽层、未伪造结果')
        contours[k]=(q,n,float(model.layer_z(k)),float(model.print_z(k)),False)
    return contours,points


def make_paths(contours,h,height,p,event=None):
    prepared=PreparedPath.from_contours(contours,h,height,p,cancel=event)
    paths=[]
    for k in range(len(contours)):
        _cancel(event)
        xyz=prepared.turn(k)
        # Match scalar Writer.move rounding at half ties, not np.round.
        xyz=np.fromiter((round(float(v),3) for v in xyz.flat),dtype=float,count=xyz.size).reshape(xyz.shape)
        paths.append((k,xyz))
    return paths


def camera_windows(contours,h,height,resolution=1.):
    """Identical camera/world windows reused for every candidate.

    Elevation adapts to aspect ratio: an ROI ray's possible Z drift across the
    entire XY bounding box stays <=0.275H. Central Z margin excludes end rims.
    Reference masks further exclude source silhouettes, concavities and holes.
    """
    q=np.concatenate([r[0] for r in contours.values()])
    low=q.min(axis=0);high=q.max(axis=0);span=high-low
    center=np.r_[(low+high)/2,height/2]
    diagonal=max(float(np.linalg.norm(span)),1e-6)
    elevation=min(math.radians(20),math.atan(.55*height/diagonal))
    views=[]
    for yaw in (0.,math.pi/4,math.pi/2,3*math.pi/4):
        projected=abs(math.cos(yaw))*span[0]+abs(math.sin(yaw))*span[1]
        width=max(3*h,.32*projected);up=max(3*h,.20*height*math.cos(elevation))
        scale=min(4/h*resolution,1800/(width+2*h),1200/(up+2*h))
        if scale*h<1.5:
            raise ValueError('模型尺寸/层高使线材低于1.5像素，无法可靠估计；请缩小模型尺寸后计算')
        size=(max(64,int(math.ceil((width+2*h)*scale))),max(64,int(math.ceil((up+2*h)*scale))))
        cam=dict(view_name='orthographic',center=center.copy(),bounds=np.array((np.r_[low,0.],np.r_[high,height])),
            scale=scale,origin=(0.,0.),viewport=size,pan=(0.,0.),yaw=yaw,elevation=elevation)
        y,x=np.indices((size[1],size[0]))
        roi=(abs(x-size[0]/2)<width*scale/2)&(abs(y-(size[1]/2+4))<up*scale/2)
        views.append((cam,roi))
    return views


def reference_masks(renderer,paths,width,h,views,event=None):
    masks=[]
    for cam,roi in views:
        _cancel(event)
        result=renderer.render(paths,width,h,cam,cancel=event)
        if result is None:raise InterruptedError('已取消')
        alpha=np.asarray(result[0])[:,:,3]
        # Erosion removes reference silhouette antialiasing and border pixels.
        opaque=Image.fromarray(np.uint8(alpha>127)*255).filter(ImageFilter.MinFilter(5))
        mask=roi&(np.asarray(opaque)>127)
        if mask.sum()<512 or mask.sum()<roi.sum()*.5:
            raise ValueError('中央侧壁有效测量区域不足；该模型不适合此视角指标，请手动检查预览')
        masks.append(mask)
    return masks


def measure(renderer,paths,width,h,views,masks,event=None):
    values=[]
    for (cam,_),mask in zip(views,masks):
        _cancel(event)
        result=renderer.render(paths,width,h,cam,cancel=event)
        if result is None:raise InterruptedError('已取消')
        values.append(float(np.mean(np.asarray(result[0])[:,:,3][mask]<128)))
    return {'mean_fraction':float(np.mean(values)),'min_fraction':min(values),
            'max_fraction':max(values),'per_view':values}


def geometry_error(paths,build,width,event=None,full=False):
    pad=width/2
    for k,xyz in paths:
        _cancel(event)
        if (xyz[:,0].min()-pad<-.001 or xyz[:,1].min()-pad<-.001
            or xyz[:,0].max()+pad>build[0]+.001 or xyz[:,1].max()+pad>build[1]+.001
            or xyz[:,2].max()>build[2]+.001):
            return f'第{k+1}圈路径越出打印范围'
        if full and turn_projection_intersects(xyz[:,:2]):
            return f'第{k+1}圈 / Z={xyz[-1,2]:.3f}mm 路径回折或自交'
    return None


def analyze_openness(model,p,width,*,cancel=None,progress=None,renderer_factory=None):
    start=time.monotonic()
    def notify(value,text):
        _cancel(cancel)
        if progress:progress(value,text)
    if p.amp_mode=='none':raise ValueError('保留原始轮廓模式没有可搜索的新增纹理')
    if p.band_shift_top is not None:raise ValueError('本次只扫描恒定每带错位；请先手动关闭顶部错位渐变，不会自动覆盖渐变')
    if not math.isfinite(width) or width<=0:raise ValueError('线宽必须为正有限数值')
    if not getattr(model,'printable',False):raise ValueError('模型检查未通过，先处理模型问题')
    errors=[i.msg for i in validate(model,p,check_geometry=False)[0] if i.level=='error']
    if errors:raise ValueError(errors[0])
    notify(0,'准备完整轮廓，不抽层')
    contours,points=snapshot_contours(model,cancel)
    h,H=model.layer_height,model.height
    views=camera_windows(contours,h,H)
    ref=copy.copy(p);ref.amp_mode='none';ref.band_shift_top=None;ref.blend_turns=0
    refpaths=make_paths(contours,h,H,ref,cancel)
    if renderer_factory is None:
        from .gpu_render import GpuBeadRenderer
        renderer_factory=GpuBeadRenderer
    try:renderer=renderer_factory()
    except Exception as error:
        raise ValueError('计算需要可用的OpenGL 3.3显卡预览；当前未启用：'+str(error)) from error
    rows=[];excluded=[]
    try:
        masks=reference_masks(renderer,refpaths,width,h,views,cancel)
        key='amp_ratio' if p.amp_mode=='relative' else 'amp'
        def evaluate(shift,amplitude):
            q=copy.copy(p);q.band_shift=shift;setattr(q,key,amplitude)
            errs=[i.msg for i in validate(model,q)[0] if i.level=='error']
            if errs:excluded.append({'shift':shift,'amplitude':amplitude,'reason':errs[0]});return
            paths=make_paths(contours,h,H,q,cancel)
            err=geometry_error(paths,model.build,width,cancel)
            if err:excluded.append({'shift':shift,'amplitude':amplitude,'reason':err});return
            score=measure(renderer,paths,width,h,views,masks,cancel)
            rows.append(dict(shift=shift,amplitude=amplitude,amplitude_key=key,**score))
        current_amplitude=getattr(p,key)
        recommended,_,hard,_=amp_limits(model,p)
        lower=.0001 if key=='amp_ratio' else .05
        upper=min(.95*recommended,.8*hard)
        levels=sorted({current_amplitude,*[max(lower,upper*f) for f in (.35,.65,1.)]})
        coarse=[(s,current_amplitude) for s in candidate_values(p.band_shift)]
        coarse.extend((round(i*.1,6),a) for a in levels if a!=current_amplitude for i in range(11))
        for i,(s,a) in enumerate(coarse):
            notify(.05+.53*i/len(coarse),f'联合粗扫 {i+1}/{len(coarse)} · 错位 {s:.3f} cell')
            evaluate(s,a)
        if not rows:raise ValueError('扫描候选均未通过几何/平台检查；请先降低起伏或调整单元数量')
        seen=set(coarse)
        leaders=sorted(rows,key=lambda r:(-r['mean_fraction'],r['shift']))[:2]
        fine=sorted({(round(max(0.,min(1.,r['shift']+d)),6),r['amplitude'])
            for r in leaders for d in (-.02,-.01,.01,.02)}-seen)
        for i,(s,a) in enumerate(fine):
            notify(.58+.17*i/max(1,len(fine)),f'细扫错位 {s:.3f} cell · {i+1}/{len(fine)}')
            evaluate(s,a)
        # All finalists use the *same* finer metric; no mixed-resolution ranking.
        fineviews=camera_windows(contours,h,H,resolution=2.)
        finemasks=reference_masks(renderer,refpaths,width,h,fineviews,cancel)
        finalists=[];rejected=set()
        for r in sorted(rows,key=lambda x:(-x['mean_fraction'],x['shift'])):
            notify(.76+.19*len(finalists)/3,f'逐圈校验与高分辨率复核 {r["shift"]:.3f} cell')
            q=copy.copy(p);q.band_shift=r['shift'];setattr(q,key,r['amplitude'])
            paths=make_paths(contours,h,H,q,cancel)
            err=geometry_error(paths,model.build,width,cancel,full=True)
            if err:
                rejected.add((r['shift'],r['amplitude']))
                excluded.append({'shift':r['shift'],'amplitude':r['amplitude'],'reason':err})
                continue
            precise=measure(renderer,paths,width,h,fineviews,finemasks,cancel)
            finalists.append(dict(shift=r['shift'],amplitude=r['amplitude'],amplitude_key=key,coarse_mean_fraction=r['mean_fraction'],
                sampling_difference_pp=100*abs(precise['mean_fraction']-r['mean_fraction']),
                full_path_geometry_checked=True,**precise))
            if len(finalists)==3:break
        if not finalists:raise ValueError('高分候选未通过逐圈路径检查；没有可应用建议，请降低起伏')
        rows=[r for r in rows if (r['shift'],r['amplitude']) not in rejected]
        # Always give current setting a comparable finer baseline, without
        # implying it passed full geometry checks if it was not a finalist.
        current=next((dict(r) for r in finalists if abs(r['shift']-p.band_shift)<1e-7 and abs(r['amplitude']-current_amplitude)<1e-10),None)
        if current is None:
            paths=make_paths(contours,h,H,p,cancel)
            current=dict(shift=p.band_shift,amplitude=current_amplitude,amplitude_key=key,full_path_geometry_checked=False,
                **measure(renderer,paths,width,h,fineviews,finemasks,cancel))
        finalists.sort(key=lambda x:(-x['mean_fraction'],x['shift']))
        result=dict(method=METHOD,best=finalists[0],finalists=finalists,current=current,
            candidates=rows,excluded=excluded,parameters=vars(copy.copy(p)),line_width_mm=width,
            layer_height_mm=h,layers=model.n_layers,path_points=points,
            source_name=getattr(model,'name','model'),source_sha256=getattr(model,'source_sha256',None),
            renderer=getattr(renderer,'renderer','test renderer'),seconds=round(time.monotonic()-start,2),
            objective='Mean transparent pixel fraction in four fixed central side-wall projections',
            scope='Best rechecked sampled amplitude/shift pair, not a continuous global maximum or physical porosity',
            yaw_degrees=[0,45,90,135],elevation_degrees=math.degrees(views[0][0]['elevation']),
            roi='Central 32% projected XY width and 20% height; eroded opaque source reference mask; fixed across candidates',
            coarse_layer_pixels=[v[0]['scale']*h for v in views],
            refined_layer_pixels=[v[0]['scale']*h for v in fineviews],
            warnings=['名义线材体积，不模拟材料下垂、粘接、冷却和喷嘴碰撞',
                '全局几何孔口率与实物开孔率未计算；改变其他参数需重新扫描',
                '仅最终建议逐圈检查自交；导出仍执行原有完整校验'])
        notify(1,'错位依据计算完成，原参数未改变')
        return result
    finally:renderer.close()
