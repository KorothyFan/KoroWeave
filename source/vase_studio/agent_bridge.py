"""Authenticated loopback bridge; every Tk access stays on the Tk thread."""
from __future__ import annotations

import copy
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import queue
import secrets
import sys
import threading
import time
import urllib.request

from .agent_api import (StudioEngine, file_identity, require_identity, strict_object, json_safe,
                        checked_values, PRINT_PROPERTIES)
from .profiles import PrintSettings, PRINTER_LABELS, MATERIAL_LABELS, layer_options, validate_settings


def session_directory():
    folder=Path(os.environ.get('LOCALAPPDATA',str(Path.home()))) / 'Vase Studio' / 'mcp' / 'sessions'
    folder.mkdir(parents=True,exist_ok=True)
    return folder


def revision(snapshot):
    relevant={k:snapshot.get(k) for k in ('model','parameters','printing','analysis_options')}
    return hashlib.sha256(json.dumps(relevant,sort_keys=True,ensure_ascii=False,allow_nan=False).encode('utf-8')).hexdigest()


def bridge_request(session,method,arguments=None,timeout=120):
    data=json.dumps({'method':method,'arguments':arguments or {}},ensure_ascii=False,allow_nan=False).encode('utf-8')
    request=urllib.request.Request('http://127.0.0.1:%d/rpc'%session['port'],data=data,
        headers={'Authorization':'Bearer '+session['token'],'Content-Type':'application/json'},method='POST')
    # Ignore proxy settings: the bridge is always local to this machine.
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request,timeout=timeout) as response:
        result=json.loads(response.read(4*1024*1024).decode('utf-8'))
    if not result.get('ok'):raise ValueError(result.get('error','工作台请求失败'))
    return result['result']


def sessions():
    found=[]
    for path in session_directory().glob('*.json'):
        try:
            entry=json.loads(path.read_text(encoding='utf-8'))
            if entry.get('host')!='127.0.0.1' or not isinstance(entry.get('port'),int):continue
            state=bridge_request(entry,'get_state',timeout=2)
            found.append((entry,state))
        except Exception:
            continue
    return found


def live_session(session_id=None):
    available=sessions()
    if session_id:
        available=[pair for pair in available if pair[0]['session_id']==session_id]
    if not available:raise ValueError('没有可用工作台。请先启动 KoroWeave，或从 MCP / Agent 接入窗口检查本地连接。')
    if len(available)>1:raise ValueError('打开了多个工作台，请先 list_workbenches 并指定 session_id')
    return available[0]


def capture_state(app,session_id):
    model=app.model
    identity=None
    if model is not None:
        identity=file_identity(model.path)
        loaded_hash=getattr(model,'source_sha256',None)
        if loaded_hash is not None and loaded_hash!=identity['sha256']:
            raise ValueError('源 STL 已在导入后改变，请重新导入后再操作')
    package=__import__('vase_studio')
    result={'session_id':session_id,'version':package.__version__,
        'edition':getattr(package,'__edition__','正式基础版'),
        'busy':bool(app.busy),'preview_loading':bool(app.preview.is_loading),
        'model':identity,'parameters':vars(app._read_params(model)) if model is not None else None,
        'printing':vars(app._read_settings()),'analysis_options':{
            'unit':app._model_unit,'repair':bool(model.repair_requested) if model is not None else False},
        'printable_in_current_mode':bool(model is not None and model.printable)}
    result['preview']={'view':app.preview.view_name,'yaw_degrees':math.degrees(app.preview._yaw),
        'elevation_degrees':math.degrees(app.preview._elevation),'zoom':app.preview.zoom,
        'pan_x':float(app.preview.pan[0]),'pan_y':float(app.preview.pan[1]),
        'progress':app.preview.progress,'render_mode':app.preview.render_mode}
    result=json_safe(result)
    result['revision']=revision(result)
    return result


def write_printing(app,values):
    s=PrintSettings(**values)
    app.var_printer.set(PRINTER_LABELS[s.printer])
    app.var_nozzle.set(str(s.nozzle));app.var_material.set(MATERIAL_LABELS[s.material])
    app.var_layer.set(str(s.layer_h));app.var_lw.set(str(s.line_w))
    app._last_nozzle=s.nozzle
    app.cb_layer.configure(values=[f'{v:.2f}' for v in layer_options(s.nozzle)])
    app._write_settings(s)
    # Preserve agent precision: the normal UI formatter uses six significant digits.
    app.var_flow.set(repr(s.flow_multiplier*100))
    app.var_min_loop.set(repr(s.min_loop_s))
    for target,source in ((app.var_t_noz,s.t_noz),(app.var_t_bed,s.t_bed),(app.var_fan,s.fan),(app.var_spd,s.speed)):
        for zone,value in source.items():target[zone].set(str(value))
    if app.var_continuous.get()!=s.continuous_wall:app.var_continuous.set(s.continuous_wall)


def same_values(left,right):
    if isinstance(left,dict) and isinstance(right,dict):
        return set(left)==set(right) and all(same_values(left[key],right[key]) for key in left)
    if isinstance(left,(float,int)) and not isinstance(left,bool) and isinstance(right,(float,int)) and not isinstance(right,bool):
        return math.isclose(left,right,rel_tol=1e-12,abs_tol=1e-12)
    return left==right


def apply_texture_atomic(app,snapshot,candidate,session_id,new_model=None):
    """Called on Tk thread after complete worker-side validation."""
    current=capture_state(app,session_id)
    if current['busy'] or current['revision']!=snapshot['revision']:
        raise ValueError('工作台模型或参数已变化，请重新读取状态并计算；本次未写入')
    p=candidate['parameters']
    target_model=new_model if new_model is not None else app.model
    if target_model.kind!='container' and (p['flat_h']!=0 or p['ramp_h']!=0):
        raise ValueError('当前模型不是敞口容器，界面 flat_h / ramp_h 必须为 0；本次未写入')
    names={'n':'var_n','amp':'var_amp','band_rows':'var_rows','band_shift':'var_shift',
        'flat_h':'var_flat','ramp_h':'var_ramp','top_ramp_h':'var_top_ramp','blend_turns':'var_blend'}
    variables={attribute:getattr(app,attribute) for attribute in names.values()}
    for attribute in ('var_amp_ratio','var_amp_mode','var_wave','var_texture_frame','var_shift_gradient','var_shift_top'):
        variables[attribute]=getattr(app,attribute)
    old={name:v.get() for name,v in variables.items()}
    old_model=app.model
    old_flag=app._setting_defaults
    old_issues=app.issues
    old_params=copy.copy(app.preview._params)
    try:
        app._setting_defaults=True
        geometry_changed=any(snapshot['printing'][key]!=candidate['printing'][key] for key in ('printer','layer_h','line_w'))
        if geometry_changed and new_model is not None:app.model=new_model
        write_printing(app,candidate['printing'])
        for key,attribute in names.items():variables[attribute].set(str(p[key]))
        app.var_amp_ratio.set(str(p['amp_ratio']*100))
        app.var_amp_mode.set({'fixed':'固定毫米幅度','relative':'随截面缩放','none':'保留原始轮廓'}[p['amp_mode']])
        app.var_wave.set({'triangle':'三角波','sine':'正弦波','square':'方波','sawtooth':'锯齿波'}[p['wave']])
        app.var_texture_frame.set('跟随截面' if p['texture_frame']=='follow' else '固定于打印床')
        app.var_shift_gradient.set(p['band_shift_top'] is not None)
        if p['band_shift_top'] is not None:app.var_shift_top.set(str(p['band_shift_top']))
        # Reading back catches widget/adapter mismatches before committing.
        if not same_values(vars(app._read_params(app.model)),p) or not same_values(vars(app._read_settings()),candidate['printing']):
            raise ValueError('界面参数回读与已校验参数不一致')
        app._sync_texture_controls()
        app._draw_wave()
        current_params=app._read_params(app.model)
        if geometry_changed:
            app.preview.set_model(app.model,current_params)
        elif candidate['parameters']!=snapshot['parameters']:
            app.preview.set_params(current_params)
        app.preview.set_material_dimensions(app._line_w(),app._layer_h())
        app._refresh_print_hints();app._sync_startup_controls();app._set_actions()
        app._show_model_info(app.model)
        sx,sy,sz=app.model.mesh.size
        kind={'container':'敞口容器','tube':'通筒','surface':'单壁曲面'}.get(app.model.kind,'未知类型')
        app.lbl_meta.configure(text=f'{kind}   ·   {sx:.1f} × {sy:.1f} × {sz:.1f} mm   ·   {app.model.n_layers} 层')
        app._update_hint(app._read_params(app.model))
        app.issues=[]
        app.lbl_validation.configure(text='Agent 参数已应用 · 全路径校验通过，仍需核对工艺提示')
        app.log('本地 Agent 已填写通过校验的参数；原始 STL 未改变。','ok')
        for issue in candidate.get('issues',[]):
            if issue['level']=='warn':app.log(issue['message'],'warn')
    except Exception:
        app.model=old_model
        write_printing(app,snapshot['printing'])
        for name,value in old.items():variables[name].set(value)
        app.issues=old_issues
        app._sync_texture_controls()
        app._draw_wave()
        if old_params is not None:app.preview.set_model(old_model,old_params)
        raise
    finally:
        app._setting_defaults=old_flag
    return capture_state(app,session_id)


class StudioAgentBridge:
    def __init__(self,app):
        self.app=app
        self.session_id='%d-%s'%(os.getpid(),secrets.token_hex(6))
        self.token=secrets.token_urlsafe(32)
        self.pending=queue.Queue()
        self.closed=False
        self.poll_id=None
        self.engine=StudioEngine()
        self.operation_lock=threading.Lock()
        owner=self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                if self.path!='/rpc' or not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+owner.token):
                    self.send_error(403);return
                try:
                    length=int(self.headers.get('Content-Length','0'))
                    if not 0<length<=1024*1024:raise ValueError('请求大小无效')
                    body=json.loads(self.rfile.read(length).decode('utf-8'),parse_constant=lambda _:(_ for _ in ()).throw(ValueError('非有限 JSON')))
                    strict_object(body,('method','arguments'),'请求')
                    method=body.get('method');args=body.get('arguments',{})
                    if method=='get_state':
                        strict_object(args,(),'arguments')
                        result=owner.on_tk(lambda:capture_state(app,owner.session_id))
                    elif method=='apply_parameters':
                        strict_object(args,('parameters','printing','model_sha256','expected_revision'),'arguments')
                        with owner.operation_lock:
                            before=owner.on_tk(lambda:capture_state(app,owner.session_id))
                            if before['busy']:raise ValueError('工作台正在处理任务，请完成后重试')
                            if before['model'] is None:raise ValueError('请先在工作台导入模型')
                            require_identity(before['model'],args.get('model_sha256'))
                            if args.get('expected_revision')!=before['revision']:raise ValueError('工作台状态已变化，请重新 get_workbench_state')
                            options=before['analysis_options']
                            candidate,_m,_p,_s=owner.engine.validate(before['model']['path'],
                                parameters=args.get('parameters'),printing=args.get('printing'),unit=options['unit'],repair=options['repair'],
                                model_sha256=args['model_sha256'],base_parameters=before['parameters'],base_printing=before['printing'])
                            if not candidate['valid']:
                                result=dict(candidate,applied=False)
                            else:
                                state=owner.on_tk(lambda:apply_texture_atomic(app,before,candidate,owner.session_id,_m))
                                result={'applied':True,'state':state,'validation':candidate}
                    elif method=='load_model':
                        strict_object(args,('model_path','model_sha256','unit','repair','printing','expected_revision'),'arguments')
                        identity=file_identity(args.get('model_path'))
                        require_identity(identity,args.get('model_sha256'))
                        unit=args.get('unit','mm');repair=args.get('repair',False)
                        if unit not in ('mm','cm') or type(repair) is not bool:raise ValueError('unit 或 repair 无效')
                        before=owner.on_tk(lambda:capture_state(app,owner.session_id))
                        if before['busy']:raise ValueError('工作台正在处理任务，不能覆盖导入')
                        if args.get('expected_revision')!=before['revision']:raise ValueError('工作台状态已改变，请重新读取')
                        printing=copy.deepcopy(before['printing'])
                        updates=args.get('printing',{})
                        checked_values(updates,PRINT_PROPERTIES,'printing')
                        for key,item in updates.items():
                            if isinstance(item,dict):printing[key].update(item)
                            else:printing[key]=item
                        checked_values(printing,PRINT_PROPERTIES,'printing')
                        from types import SimpleNamespace
                        errors=[i.msg for i in validate_settings(PrintSettings(**printing),SimpleNamespace(n_layers=5000)) if i.level=='error']
                        if errors:raise ValueError('打印设置未通过：'+'；'.join(errors))
                        def start_load():
                            now=capture_state(app,owner.session_id)
                            if now['busy'] or now['revision']!=before['revision']:raise ValueError('工作台状态已改变，未导入')
                            old_flag=app._setting_defaults;old_unit=app.var_unit.get()
                            app._setting_defaults=True
                            try:
                                write_printing(app,printing)
                                app.var_unit.set(unit)
                                app._refresh_print_hints();app._sync_startup_controls()
                                app._start_analysis(identity['path'],keep_tex=False,repair=repair)
                                if not app.busy:raise ValueError('工作台未接受导入，请检查打印参数')
                            except Exception:
                                write_printing(app,before['printing']);app.var_unit.set(old_unit)
                                raise
                            finally:app._setting_defaults=old_flag
                            return {'accepted':bool(app.busy),'model':identity,'status':'分析中，请轮询 get_workbench_state'}
                        result=owner.on_tk(start_load)
                    elif method=='set_preview':
                        strict_object(args,('model_sha256','camera','render_mode'),'arguments')
                        camera=args.get('camera',{})
                        from .agent_preview import CAMERA_PROPERTIES
                        checked_values(camera,CAMERA_PROPERTIES,'camera')
                        mode=args.get('render_mode')
                        if mode is not None and mode not in ('material','lines'):raise ValueError('render_mode 无效')
                        def update_preview():
                            now=capture_state(app,owner.session_id)
                            if now['busy'] or now['model'] is None:raise ValueError('请等待模型分析完成')
                            require_identity(now['model'],args.get('model_sha256'))
                            preview=app.preview
                            if 'view' in camera:preview.view_name=camera['view']
                            if 'yaw_degrees' in camera:preview._yaw=math.radians(camera['yaw_degrees'])
                            if 'elevation_degrees' in camera:preview._elevation=math.radians(camera['elevation_degrees'])
                            if 'zoom' in camera:preview.zoom=camera['zoom']
                            if 'pan_x' in camera:preview.pan[0]=camera['pan_x']
                            if 'pan_y' in camera:preview.pan[1]=camera['pan_y']
                            if 'progress' in camera:
                                app._stop_play();app.var_progress.set(camera['progress']*100)
                                app._progress_changed(camera['progress']*100)
                            if mode is not None:app.var_render_mode.set('线材体积' if mode=='material' else '细线路径')
                            preview._fit_signature=None;preview._schedule_draw();preview._notify()
                            return capture_state(app,owner.session_id)
                        result=owner.on_tk(update_preview)
                    elif method=='open_simulator':
                        strict_object(args,('gcode_path',),'arguments')
                        path=Path(args.get('gcode_path','')).expanduser().resolve()
                        if path.suffix.lower() not in ('.gcode','.3mf') or not path.is_file():raise ValueError('找不到 .gcode 或 3MF 切片包')
                        if path.stat().st_size>256*1024*1024:raise ValueError('当前最多回放 256 MiB 的文件')
                        def open_replay():
                            if app.busy:raise ValueError('工作台正忙，请完成后重试')
                            app.last_output=str(path);app.on_simulate()
                            return {'opened':True,'path':str(path),'sent_to_printer':False}
                        result=owner.on_tk(open_replay)
                    else:raise ValueError('未知本地操作')
                    payload={'ok':True,'result':result}
                except Exception as exc:
                    payload={'ok':False,'error':str(exc)}
                data=json.dumps(json_safe(payload),ensure_ascii=False,allow_nan=False).encode('utf-8')
                try:
                    self.send_response(200);self.send_header('Content-Type','application/json; charset=utf-8')
                    self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
                except OSError:pass

        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=True
        self.file=session_directory()/(self.session_id+'.json')
        self.file.write_text(json.dumps({'session_id':self.session_id,'host':'127.0.0.1','port':self.server.server_address[1],
            'token':self.token,'pid':os.getpid()},ensure_ascii=False),encoding='utf-8')
        threading.Thread(target=self.server.serve_forever,daemon=True,name='vase-agent-loopback').start()
        self.poll_id=app.root.after(25,self.poll)

    def on_tk(self,callback):
        if self.closed:raise ValueError('工作台已关闭')
        done=threading.Event();slot={}
        self.pending.put((callback,done,slot))
        if not done.wait(20):
            slot['expired']=True
            raise ValueError('工作台暂未响应，请完成弹窗或操作后重试')
        if 'error' in slot:raise ValueError(slot['error'])
        return slot['result']

    def poll(self):
        if self.closed:return
        for _ in range(8):
            try:callback,done,slot=self.pending.get_nowait()
            except queue.Empty:break
            if slot.get('expired'):continue
            try:slot['result']=callback()
            except Exception as exc:slot['error']=str(exc)
            finally:done.set()
        self.poll_id=self.app.root.after(25,self.poll)

    def close(self):
        self.closed=True
        if self.poll_id is not None:
            try:self.app.root.after_cancel(self.poll_id)
            except Exception:pass
        try:self.file.unlink(missing_ok=True)
        except OSError:pass
        threading.Thread(target=self.server.shutdown,daemon=True).start()
        self.server.server_close()


def client_configuration():
    resources=Path(__file__).resolve().parents[1]
    if getattr(sys,'frozen',False):
        command=str(Path(getattr(sys,'_MEIPASS',resources))/'KoroWeave MCP.exe')
        args=['--mcp']
    else:
        command=sys.executable
        args=[str(resources/'run.py'),'--mcp']
    return {'mcpServers':{'vase-studio':{'command':command,'args':args}}}


def show_connection_help(app):
    import tkinter as tk
    from tkinter import ttk
    existing=getattr(app,'_mcp_help_window',None)
    if existing is not None:
        try:existing.lift();return
        except tk.TclError:pass
    window=tk.Toplevel(app.root);app._mcp_help_window=window
    scale=app.ui_scale
    width=min(round(780*scale),max(500,app.root.winfo_screenwidth()-round(44*scale)))
    height=min(round(650*scale),max(420,app.root.winfo_screenheight()-round(90*scale)))
    window.title('KoroWeave · MCP / Agent 接入');window.geometry(f'{width}x{height}')
    box=ttk.Frame(window,padding=18);box.pack(fill='both',expand=True)
    ttk.Label(box,text='让你自己的 Agent 分析模型并填写参数',font=('Microsoft YaHei UI',14,'bold')).pack(anchor='w')
    ttk.Label(box,text='本地接口不内置 AI，不需要 API Key；AI 服务由你使用的 Agent 自行选择。',wraplength=max(400,width-round(70*scale))).pack(anchor='w',pady=(8,12))
    config=json.dumps(client_configuration(),ensure_ascii=False,indent=2)
    document=ttk.Frame(box);document.pack(fill='both',expand=True)
    text=tk.Text(document,wrap='word',font=('Microsoft YaHei UI',10),height=18)
    scrollbar=ttk.Scrollbar(document,orient='vertical',command=text.yview)
    text.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side='right',fill='y');text.pack(side='left',fill='both',expand=True)
    content=('1. 将下面配置加入支持本地 stdio MCP 的 Agent 客户端，然后重启其连接。\n'
        '2. 在工作台导入 STL、选择实际打印配置；也可让 Agent inspect_stl 后用 load_model 导入。\n'
        '3. 让 Agent 先 get_profiles / get_workbench_state / inspect_stl，再计算与 validate_parameters。\n'
        '4. apply_parameters 校验模型标识、当前状态与全部路径；通过后才原子填写基础、进阶、精细及白名单打印参数。\n'
        '5. set_preview 可调整视角与路径进度；render_preview 可导出 PNG 并直接返回给 Agent 检视。\n'
        '6. export_gcode 导出实际轨迹；export_3mf 导出保留原始路径的 .gcode.3mf 切片任务包（kind 默认且仅支持 sliced），无需重新切片。只写入新文件，不发送打印机。\n'
        '7. open_simulator 可回放 G-code、本程序导出的切片任务包或第三方单盘 3MF 切片包。\n\n'
        '多个工作台同时打开时，先 list_workbenches 再指定 session_id。\n'
        '接口只连接本机回环地址；关闭工作台后实时填参连接结束。\n\n客户端配置：\n'+config+
        '\n\n可给 Agent 的任务示例：\n读取当前工作台和 STL 截面，分析不同高度的周长、细腰和局部风险；'
        '根据现有引擎支持的基础、进阶、精细参数给出数值及依据，先校验，通过后填写。'
        '不要修改 STL，不要更换我的机型或自动发送打印。\n\n几何校验不等于实机打印验证。')
    text.insert('1.0',content);text.configure(state='disabled')
    row=ttk.Frame(box);row.pack(fill='x',pady=(12,0))
    def copy_config():
        window.clipboard_clear();window.clipboard_append(config)
        status.configure(text='已复制 MCP 配置')
    ttk.Button(row,text='复制 MCP 配置',command=copy_config).pack(side='left')
    status=ttk.Label(row,text='本地桥接可用' if getattr(app,'_agent_bridge',None) is not None else '本地桥接不可用，查看运行日志')
    status.pack(side='left',padx=12)
    ttk.Button(row,text='关闭',command=window.destroy).pack(side='right')
