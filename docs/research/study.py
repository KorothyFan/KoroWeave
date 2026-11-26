"""Reproducible phase study using the shipped v0.8.2 path and bead renderer.

No G-code is sent to a printer. Image transparency measures a fixed camera ROI,
not surface porosity or physical printability. All path turns are retained.
"""
from pathlib import Path
import sys, math, json, csv, time
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1] / 'source'))
from vase_studio.weave import WeaveParams, wave_value
from vase_studio.path_geometry import PreparedPath, arc_fraction
from vase_studio.gpu_render import GpuBeadRenderer
from vase_studio.support import nearest_distances


def fixture(shape='cylinder', m=384, h=.2, height=32.):
    result = {}
    for k in range(round(height/h)):
        z=(k+1)*h
        t=np.arange(m)*2*math.pi/m
        if shape=='cylinder':
            r=np.full(m,20.)
        else:
            # Fixed seam direction, rotating noncircular section with a waist.
            a=math.radians(90)*z/height
            r=(18.+3.*((z-height/2)/(height/2))**2)*(1.+.12*np.cos(3*(t-a)))
        q=np.column_stack((r*np.cos(t),r*np.sin(t)))
        edge=np.roll(q,-1,axis=0)-np.roll(q,1,axis=0)
        n=np.column_stack((edge[:,1],-edge[:,0]))
        n/=np.linalg.norm(n,axis=1)[:,None]
        result[k]=(q,n,z,z,False)
    return result,h,height


def camera(height,yaw=0.,scale=25.,size=(1200,1000),elevation=0.):
    return dict(view_name='orthographic',center=np.array((0.,0.,height/2)),
        bounds=np.array(((-30.,-30.,0.),(30.,30.,height))),scale=scale,
        origin=(0.,0.),viewport=size,pan=(0.,0.),yaw=yaw,elevation=elevation)


def render_measure(renderer,paths,width,h,height,yaw=0.,scale=25.,save=None,elevation=0.):
    cam=camera(height,yaw,scale,(round(48*scale),round((height+8)*scale)),elevation)
    img,stats=renderer.render(paths,width,h,cam)
    alpha=np.asarray(img)[:,:,3]
    # Fixed central 24 x 8 mm camera-plane ROI. H=32, |elev|<=.4 and
    # radius<=24 keep every ROI ray away from the open top/bottom rims.
    y,x=np.indices(alpha.shape)
    mask=(np.abs(x-alpha.shape[1]/2)<12*scale)&(np.abs(y-(alpha.shape[0]/2+4))<4*scale)
    if save:
        bg=Image.new('RGBA',img.size,'#f3f5f2');bg.alpha_composite(img)
        bg.convert('RGB').save(save)
    return dict(transparent_roi_fraction=float(np.mean(alpha[mask]<128)),
        roi_pixels=int(mask.sum()),renderer=stats.get('gpu_renderer'),segments=stats.get('segments'))


def ideal_study():
    u=np.arange(200000)/200000
    rows=[]
    errors=[]
    for wave in ('triangle','sine','square','sawtooth'):
        a=wave_value(wave,u)
        for shift in np.linspace(0,1,201):
            delta=wave_value(wave,u-shift)-a
            d=min(shift,1-shift)
            if wave=='triangle': rms=4*d*math.sqrt(max(0,1-4*d/3))
            elif wave=='sine':rms=math.sqrt(2)*abs(math.sin(math.pi*d))
            elif wave=='square':rms=math.sqrt(8*d)
            else:rms=2*math.sqrt(d*(1-d))
            err=abs(np.sqrt(np.mean(delta**2))-rms)
            errors.append(err)
            # Exact nonzero sine/triangle differences at band junctions are not
            # nearest curve distances; keep this distinction in output columns.
            rows.append(dict(wave=wave,shift=float(shift),rms_over_A=float(np.sqrt(np.mean(delta**2))),
                mean_abs_over_A=float(np.mean(abs(delta))),max_over_A=float(np.max(abs(delta))),
                analytic_rms_over_A=rms))
    write_csv(ROOT/'ideal-phase.csv',rows)
    return {'samples_per_period':len(u),'max_rms_numeric_formula_error':max(errors)}


def write_csv(path,rows):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


def actual_study(pilot=False):
    renderer=GpuBeadRenderer()
    print('GPU:',renderer.renderer,flush=True)
    rows=[]
    shifts=[0,.25,.48,.5,.52,.75,1.] if pilot else [0,.1,.25,.4,.48,.5,.52,.6,.75,.9,1.]
    configs=[('cylinder','fixed','bed',0.),('twisted_waist','fixed','bed',0.),
        ('cylinder','fixed','bed',.5),('twisted_waist','fixed','follow',.5),
        ('cylinder','relative','bed',0.)]
    if pilot:configs=configs[:1]
    try:
        for shape,mode,frame,blend in configs:
            contours,h,H=fixture(shape)
            for shift in shifts:
                p=WeaveParams(n=14,amp=1.5,amp_ratio=.075,band_rows=3,band_shift=shift,
                    amp_mode=mode,texture_frame=frame,blend_turns=blend,flat_h=0,ramp_h=0)
                prepared=PreparedPath.from_contours(contours,h,H,p)
                paths=[(k,np.round(prepared.turn(k),3)) for k in range(len(contours))]
                # Adjacent *band* endpoint-normal displacement is different from
                # nearest distance between actual consecutive emitted turns.
                all_d=[];boundary_d=[]
                for k in range(1,len(paths)):
                    prev=paths[k-1][1][:,:2];cur=paths[k][1][:,:2]
                    samples=(cur[:-1]+cur[1:])/2
                    dist=nearest_distances(samples,prev)
                    all_d.extend(dist.tolist())
                    if k%3==2:boundary_d.extend(dist.tolist())
                for yaw,elevation in ((0.,0.),(math.pi/2,0.),(0.,.4),(math.pi/2,.4)):
                    save=ROOT/f'{shape}-{mode}-{frame}-blend{blend}-shift{shift:.2f}-yaw{yaw:.2f}-elev{elevation:.1f}.png' if shift in (.48,.5,.52) else None
                    measured=render_measure(renderer,paths,.42,h,H,yaw,save=save,elevation=elevation)
                    row=dict(shape=shape,amp_mode=mode,frame=frame,blend=blend,shift=shift,yaw=yaw,elevation=elevation,
                        mean_xy_distance_mm=float(np.mean(all_d)),
                        p95_xy_distance_mm=float(np.percentile(all_d,95)),
                        max_xy_distance_mm=float(np.max(all_d)),
                        boundary_mean_xy_distance_mm=float(np.mean(boundary_d)),**measured)
                    rows.append(row)
                    print(shape,blend,shift,round(yaw,2),'void',round(measured['transparent_roi_fraction'],5),flush=True)
        write_csv(ROOT/'actual-path.csv',rows)
        return {'rows':len(rows),'gpu':renderer.renderer,'xyz_precision_mm':.001,
                'line_width_mm':.42,'layer_height_mm':.2,'A_mm':1.5,'n':14,'band_rows':3,
                'cylinder_height_mm':32,'roi':'24 x 8 mm fixed central camera-plane window; avoids end rims for all tested views',
                'scope':'Two-wall camera transparency, nominal elliptical strands; not physical/surface porosity'}
    finally:renderer.close()


if __name__=='__main__':
    result={'ideal':ideal_study(),'actual':actual_study('--pilot' in sys.argv)}
    (ROOT/'method-and-checks.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False),flush=True)
