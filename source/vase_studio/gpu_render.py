"""Cached strand geometry rendered by OpenGL, owned by one preview worker.

Instanced conservative quads bound elliptical strands and rounded joins.
The fragment shader resolves their surfaces and writes a hardware depth buffer.
Camera changes only update uniforms; path data is uploaded once per geometry.
No printer, network, thermal solver or external service is used.
"""
from __future__ import annotations

import math
import time
import numpy as np
from PIL import Image
from .bead_render import camera_axes, _camera_values


VERTEX = r'''
#version 330
in vec2 corner;
in vec3 path_start;
in vec3 path_end;
in vec2 path_time;
in float joint;
uniform vec3 center, axis_u, axis_up, axis_eye;
uniform vec2 viewport, origin, offset;
uniform float distance_eye, scale, half_w, half_h, progress;
uniform bool perspective;
flat out vec3 start_pos;
flat out vec2 tangent, normal;
flat out float strand_length, slope, is_joint;

vec2 project(vec3 p) {
    vec3 r = p-center;
    vec2 xy = vec2(dot(r,axis_u), -dot(r,axis_up));
    if (perspective) xy *= distance_eye/max(distance_eye-dot(r,axis_eye),distance_eye*.35);
    return (xy-origin)*scale+offset;
}
void main() {
    if (progress <= 0. || progress < path_time.x || (progress==path_time.x && joint<1.5)) {
        gl_Position=vec4(2.,2.,2.,1.); return;
    }
    float fraction = joint > .5 ? 1. : clamp((progress-path_time.x)/max(path_time.y-path_time.x,1e-12),0.,1.);
    vec3 a=path_start-vec3(0.,0.,half_h);
    vec3 b=mix(path_start,path_end,fraction)-vec3(0.,0.,half_h);
    vec3 d=b-a;
    float len=max(length(d.xy),1e-8);
    vec2 t=joint>.5 ? vec2(1.,0.) : d.xy/len;
    vec2 n=vec2(-t.y,t.x);
    vec2 lo=vec2(1e20), hi=vec2(-1e20);
    for(int e=0;e<2;e++) for(int s=-1;s<=1;s+=2) for(int v=-1;v<=1;v+=2) {
        vec3 p=(e==0?a:b)+vec3(n*half_w*float(s),half_h*float(v));
        vec2 xy=project(p); lo=min(lo,xy); hi=max(hi,xy);
    }
    if(joint>.5) for(int x=-1;x<=1;x+=2) for(int y=-1;y<=1;y+=2) for(int z=-1;z<=1;z+=2) {
        vec2 xy=project(a+vec3(half_w*float(x),half_w*float(y),half_h*float(z)));
        lo=min(lo,xy); hi=max(hi,xy);
    }
    // Conservative bounds also cover antialiasing samples at the edge.
    vec2 xy=mix(lo-vec2(1.),hi+vec2(1.),corner);
    gl_Position=vec4(2.*xy.x/viewport.x-1.,1.-2.*xy.y/viewport.y,0.,1.);
    start_pos=a; tangent=t; normal=n; strand_length=len;
    slope=d.z/len; is_joint=joint>.5?1.:0.;
}
'''

FRAGMENT = r'''
#version 330
uniform vec3 center, axis_u, axis_up, axis_eye, base_color;
uniform vec2 viewport, image_size, origin, offset;
uniform float distance_eye, scale, half_w, half_h;
uniform bool perspective;
flat in vec3 start_pos;
flat in vec2 tangent, normal;
flat in float strand_length, slope, is_joint;
out vec4 color;
void main() {
    vec2 logical=vec2(gl_FragCoord.x, image_size.y-gl_FragCoord.y)*viewport/image_size;
    vec2 plane=(logical-offset)/scale+origin;
    vec3 ro=center+axis_eye*distance_eye;
    vec3 rd=-axis_eye;
    if(perspective) rd+=axis_u*(plane.x/distance_eye)-axis_up*(plane.y/distance_eye);
    else ro+=axis_u*plane.x-axis_up*plane.y;
    vec3 r=ro-start_pos;
    // Work near the strand: far camera origins cause catastrophic cancellation
    // in float32 quadratic discriminants for thin (e.g. 0.2 mm) sections.
    float ray_shift=-dot(r,rd)/dot(rd,rd);
    r+=ray_shift*rd;
    float tx=dot(r.xy,tangent), td=dot(rd.xy,tangent);
    float ux=dot(r.xy,normal)/half_w, ud=dot(rd.xy,normal)/half_w;
    float vx=(r.z-slope*tx)/half_h, vd=(rd.z-slope*td)/half_h;
    float wx=tx/half_w, wd=td/half_w;
    float qa=ud*ud+vd*vd+is_joint*wd*wd;
    float qb=ux*ud+vx*vd+is_joint*wx*wd;
    float qc=ux*ux+vx*vx+is_joint*wx*wx-1.;
    bool parallel=qa<1e-16;
    float closest=parallel?0.:-qb/qa;
    float cu=ux+ud*closest, cv=vx+vd*closest, cw=wx+wd*closest;
    float remaining=1.-cu*cu-cv*cv-is_joint*cw*cw;
    if(remaining < -1e-6 && !(parallel && qc<=0.)) discard;
    float span=parallel?0.:sqrt(max(remaining,0.)/qa);
    float en=parallel?-1e20:closest-span;
    float ex=parallel?1e20:closest+span;
    bool cap_parallel=abs(td)<1e-10;
    float ca=cap_parallel?-1e20:min(-tx/td,(strand_length-tx)/td);
    float cb=cap_parallel?1e20:max(-tx/td,(strand_length-tx)/td);
    if(is_joint>.5) {ca=-1e20;cb=1e20;}
    else if(cap_parallel && (tx<0. || tx>strand_length)) discard;
    float entry=max(en,ca), exit_t=min(ex,cb);
    if(entry>exit_t+1e-5 || entry+ray_shift<0.) discard;
    float depth=(entry+ray_shift)/(2.*distance_eye);
    if(depth<=0. || depth>=1.) discard;
    gl_FragDepth=depth;
    float hu=ux+ud*entry, hv=vx+vd*entry, hw=wx+wd*entry;
    vec3 surface=vec3(normal*hu/half_w-tangent*(hv*slope/half_h)+tangent*(hw*is_joint/half_w),hv/half_h);
    if(ca>en) surface=vec3(-sign(td)*tangent,0.);
    // A fixed matte light, independent of camera. No material/thermal physics.
    float brightness=.62+.38*max(dot(normalize(surface),normalize(vec3(-.25,-.6,1.))),0.);
    color=vec4(base_color*brightness,1.);
}
'''


def prepare_instances(paths, cancel=None):
    """One immutable 9-float instance per segment/join, with progress times."""
    starts, ends, times = [], [], []
    total = len(paths)
    for order, (_k, value) in enumerate(paths):
        if cancel is not None and cancel.is_set():
            return None
        p = np.asarray(value, dtype=np.float32)
        if len(p) < 2:
            continue
        count = len(p)-1
        starts.append(p[:-1]); ends.append(p[1:])
        times.append(np.stack(((order+np.arange(count)/count)/total,
                               (order+(np.arange(count)+1)/count)/total), axis=1))
    if not starts:
        return np.empty((0, 9), np.float32), np.empty(0), 0
    a, b, t = np.concatenate(starts), np.concatenate(ends), np.concatenate(times)
    valid = np.isfinite(a).all(axis=1) & np.isfinite(b).all(axis=1) & (np.linalg.norm(b[:, :2]-a[:, :2], axis=1)>1e-8)
    a, b, t = a[valid], b[valid], t[valid]
    if not len(a):
        return np.empty((0, 9), np.float32), np.empty(0), 0
    delta = b[:, :2]-a[:, :2]
    tangent = delta/np.linalg.norm(delta, axis=1)[:, None]
    connected = np.linalg.norm(a-np.roll(b, 1, axis=0),axis=1)<1e-6
    turning = np.einsum('ij,ij->i',tangent,np.roll(tangent,1,axis=0))<math.cos(.07)
    first = ~connected | turning; first[0] = True
    last = ~np.roll(connected,-1); last[-1] = True
    joints = np.concatenate((a[first],b[last]))
    jt = np.concatenate((t[first,0],t[last,1]))
    segments = np.column_stack((a,b,t,np.zeros(len(a))))
    rounded = np.column_stack((joints,joints,jt,jt,np.r_[np.ones(int(first.sum())),np.full(int(last.sum()),2.)]))
    data = np.concatenate((segments,rounded)).astype(np.float32)
    data = np.ascontiguousarray(data[np.argsort(data[:,6],kind='stable')])
    return data, np.sort(t[:,0]), len(joints)


class GpuBeadRenderer:
    """Create/use/release on the same worker thread. Raises on missing GL."""
    def __init__(self):
        import moderngl
        self.gl = moderngl
        self.ctx = moderngl.create_standalone_context(require=330)
        self.renderer = self.ctx.info.get('GL_RENDERER','OpenGL')
        if any(name in self.renderer.lower() for name in ('llvmpipe','softpipe','gdi generic','software rasterizer')):
            self.ctx.release()
            raise RuntimeError('检测到软件 OpenGL 驱动，未启用硬件加速')
        self.program = self.quad = None
        try:
            self.program = self.ctx.program(vertex_shader=VERTEX,fragment_shader=FRAGMENT)
            self.quad = self.ctx.buffer(np.array(((0,0),(1,0),(1,1),(0,0),(1,1),(0,1)),dtype='f4').tobytes())
        except Exception:
            for item in (self.quad,self.program,self.ctx):
                if item is not None:
                    try:item.release()
                    except Exception:pass
            raise
        self.key = None
        self.paths = None
        self.vbo = self.vao = self.frame = self.resolved = None
        self.dimensions = None
        self.geometry_builds = 0
        self.frames = 0
        self.geometry_seconds = 0.

    def close(self):
        try:
            self._release_framebuffers()
            for name in ('vao','vbo','quad','program'):
                item=getattr(self,name,None)
                if item is not None:
                    item.release()
                    setattr(self,name,None)
        finally:
            self.ctx.release()

    def _release_framebuffers(self):
        # simple_framebuffer owns separate renderbuffers. Releasing the FBO
        # alone leaves their GL storage alive when gc_mode is None.
        for name in ('frame','resolved'):
            frame=getattr(self,name,None)
            if frame is None:
                continue
            attachments=list(frame.color_attachments)
            if frame.depth_attachment is not None:
                attachments.append(frame.depth_attachment)
            frame.release()
            for attachment in attachments:
                attachment.release()
            setattr(self,name,None)
        self.dimensions=None

    def render(self, paths, line_width, layer_height, camera, size=None, *, progress=1., color=(40,124,113), cancel=None):
        started=time.perf_counter()
        if cancel is not None and cancel.is_set():
            return None
        lw,h=float(line_width),float(layer_height)
        if not all(math.isfinite(v) and v>0 for v in (lw,h)):
            raise ValueError('预览线宽与圈高必须为正有限数值')
        viewport=tuple(int(v) for v in camera['viewport'])
        size=tuple(int(v) for v in (size or viewport))
        if min(size)<1 or max(size)>8192:
            raise ValueError('预览尺寸超出范围')
        p=float(np.clip(progress,0.,1.))
        # World geometry is independent of camera, dimensions, color and progress.
        key=id(paths)
        rebuilt=key!=self.key
        if rebuilt:
            build_started=time.perf_counter()
            prepared=prepare_instances(paths,cancel)
            if prepared is None:
                return None
            data,self.segment_times,self.round_joints=prepared
            if cancel is not None and cancel.is_set():
                return None
            for item in (self.vao,self.vbo):
                if item is not None: item.release()
            self.vbo=self.ctx.buffer(data.tobytes() if len(data) else bytes(36))
            self.vao=self.ctx.vertex_array(self.program,[(self.quad,'2f','corner'),
                (self.vbo,'3f 3f 2f 1f /i','path_start','path_end','path_time','joint')])
            self.instance_times=data[:,6].copy()
            self.segment_count=len(self.segment_times)
            self.key=key; self.paths=paths
            self.geometry_builds+=1
            self.geometry_seconds=time.perf_counter()-build_started
        if self.dimensions!=size:
            self._release_framebuffers()
            samples=min(4,self.ctx.max_samples)
            self.frame=self.ctx.simple_framebuffer(size,components=4,samples=samples)
            self.resolved=self.ctx.simple_framebuffer(size,components=4)
            self.dimensions=size
        if cancel is not None and cancel.is_set():
            return None
        u,up,eye=camera_axes(camera)
        center,distance,scale,origin,_viewport,offset=_camera_values(camera)
        uniforms={'center':center,'axis_u':u,'axis_up':up,'axis_eye':eye,
            'viewport':viewport,'image_size':size,'origin':origin,'offset':offset,
            'distance_eye':distance,'scale':scale,'half_w':lw/2.,'half_h':h/2.,
            'progress':p,'perspective':camera.get('view_name','perspective')=='perspective',
            'base_color':tuple(float(v)/255. for v in color)}
        for name,value in uniforms.items():
            self.program[name].value=tuple(value) if isinstance(value,(np.ndarray,tuple,list)) else value
        self.frame.use()
        self.frame.clear(0.,0.,0.,0.,depth=1.)
        self.ctx.enable(self.gl.DEPTH_TEST)
        self.ctx.disable(self.gl.BLEND|self.gl.CULL_FACE)
        count=int(np.searchsorted(self.instance_times,p,side='right')) if p>0 else 0
        if count: self.vao.render(mode=self.gl.TRIANGLES,vertices=6,instances=count)
        self.ctx.copy_framebuffer(self.resolved,self.frame)
        raw=self.resolved.read(components=4,alignment=1)
        picture=Image.frombytes('RGBA',size,raw,'raw','RGBA',0,-1)
        self.frames+=1
        stats={'backend':'OpenGL GPU','gpu_renderer':self.renderer,'render_size':size,
            'progress':p,'turns':min(len(paths),int(math.ceil(p*len(paths)-1e-10))),
            'segments':int(np.searchsorted(self.segment_times,p,side='left')) if 0<p<1 else (self.segment_count if p==1 else 0),
            'dropped_turns':0,'line_width_mm':lw,'layer_height_mm':h,'depth_tested':True,
            'round_joints':self.round_joints,'geometry_builds':self.geometry_builds,
            'geometry_rebuilt':rebuilt,'geometry_seconds':self.geometry_seconds if rebuilt else 0.,
            'frames':self.frames,'seconds':time.perf_counter()-started,
            'cross_section':'flattened ellipse','light':'fixed matte'}
        return picture,stats
