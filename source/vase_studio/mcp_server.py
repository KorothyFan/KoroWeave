"""Local stdio MCP transport, deliberately independent of a hosted AI SDK.

One UTF-8 JSON-RPC message per line. Stdout contains protocol messages only.
The desktop bridge uses a random per-process bearer token on loopback only.
"""
from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
import sys

from . import __version__
from .agent_api import (StudioEngine, PARAMETER_PROPERTIES, PRINT_PROPERTIES,
                        checked_values, profiles, strict_object)
from .agent_bridge import sessions, live_session, bridge_request
from .agent_preview import CAMERA_PROPERTIES, RENDER_PROPERTIES, render_preview


PROTOCOL_VERSIONS=('2024-11-05','2025-03-26','2025-06-18')
MAX_REQUEST=1024*1024
OBJECT=lambda properties,required=():dict(type='object',additionalProperties=False,
    properties=copy.deepcopy(properties),**({'required':list(required)} if required else {}))
PATH={'type':'string','description':'本机已有 STL 的绝对路径；不下载远程模型。'}
HASH={'type':'string','description':'先 inspect_stl 或 get_workbench_state 获得的当前模型 SHA-256。'}
SESSION={'type':'string','description':'多个工作台打开时必须指定；先 list_workbenches 获得。'}
REVISION={'type':'string','description':'刚从 get_workbench_state 取得的 revision；状态改变会拒绝写入。'}
PARAMETERS=OBJECT(PARAMETER_PROPERTIES)
PRINTING=OBJECT(PRINT_PROPERTIES)
COMMON={'model_path':PATH,'unit':{'type':'string','enum':['mm','cm']},'repair':{'type':'boolean'}}
JOB=dict(COMMON,model_sha256=HASH,parameters=PARAMETERS,printing=PRINTING)


def tool(name,description,properties=None,required=(),read_only=True):
    return {'name':name,'description':description,'inputSchema':OBJECT(properties or {},required),
        'annotations':{'readOnlyHint':read_only,'destructiveHint':False,
                       'idempotentHint':read_only,'openWorldHint':False}}


TOOLS=[
    tool('get_profiles','读取支持的全部基础/进阶/精细字段、单位、生效条件、机型材料限制及18组默认打印配置。'),
    tool('inspect_stl','分析真实 STL：尺寸、拓扑、模型修复报告、各高度周长/轮廓与局部风险。不会改写 STL。对称截面方向不能可靠反推出扭转。',
        dict(COMMON,printer=PRINT_PROPERTIES['printer'],layer_height=PRINT_PROPERTIES['layer_h'],
             line_width=PRINT_PROPERTIES['line_w'],sample_count={'type':'integer','minimum':3,'maximum':50},
             include_layer_table={'type':'boolean'}),('model_path',)),
    tool('list_workbenches','枚举本机已打开的工作台及当前状态；不返回桥接凭证。'),
    tool('get_workbench_state','读取当前工作台模型、所有纹理/打印参数、相机和 revision。busy 时可轮询；未导入则 model 为 null。',
        {'session_id':SESSION}),
    tool('load_model','把已分析的 STL 导入当前工作台，按明确单位分析；修复只在内存中进行。异步返回 accepted 后轮询 busy，不能覆盖正在执行的任务。',
        dict(COMMON,model_sha256=HASH,printing=PRINTING,expected_revision=REVISION,session_id=SESSION),
        ('model_path','model_sha256','expected_revision'),False),
    tool('validate_parameters','独立校验模型、参数、工艺、完整实际 G-code 路径、边界及连续性，不填写界面、不发送打印机。需要与工作台一致时请传入 get_workbench_state 返回的完整 parameters / printing。',
        JOB,('model_path','model_sha256')),
    tool('apply_parameters','对当前工作台原子填写全部已支持的基础/进阶/精细及白名单打印参数。部分字段以当前界面为基准合并；模型 SHA 与 revision 必须吻合，完整路径校验通过才写入。固定毫米与相对比例不会互相换算。',
        {'model_sha256':HASH,'expected_revision':REVISION,'parameters':PARAMETERS,'printing':PRINTING,'session_id':SESSION},
        ('model_sha256','expected_revision'),False),
    tool('set_preview','调整当前工作台视图/角度/缩放/平移/路径进度和线材体积/细线路径显示；不改变打印参数。',
        {'model_sha256':HASH,'camera':OBJECT(CAMERA_PROPERTIES),'render_mode':{'type':'string','enum':['material','lines']},'session_id':SESSION},
        ('model_sha256',),False),
    tool('render_preview','使用同一生成路径绘制线材体积 PNG，供 Agent 检查起伏、错位、疏密和几何外形；先完整校验，输出到新 PNG。默认额外返回图片内容；非实机/材料下垂仿真。',
        dict(RENDER_PROPERTIES,parameters=PARAMETERS,printing=PRINTING,include_image={'type':'boolean'}),
        ('model_path','model_sha256','output_path'),False),
    tool('export_gcode','全路径校验通过后导出指定的新 .gcode；拒绝覆盖文件，不修改 STL，不自动发送打印机。应明确传入最终确认的完整纹理和打印配置。',
        dict(JOB,output_path={'type':'string'}),('model_path','model_sha256','output_path'),False),
    tool('export_3mf','导出保留原始 G-code 的 .gcode.3mf 切片任务包，kind 仅支持 sliced（默认）；仅已覆盖机型/喷嘴/耗材组合。完整校验、拒绝覆盖，不发送打印机。',
        dict(JOB,output_path={'type':'string'},kind={'type':'string','enum':['sliced'],'default':'sliced'}),('model_path','model_sha256','output_path'),False),
    tool('open_simulator','在当前工作台的内置仿真器中回放本机已有 .gcode 或单盘 .gcode.3mf 切片任务包。只读取与显示，不连接打印机。',
        {'gcode_path':{'type':'string'},'session_id':SESSION},('gcode_path',),False),
]
BY_NAME={entry['name']:entry for entry in TOOLS}


class MCPServer:
    def __init__(self):
        self.engine=StudioEngine()
        self.initialized=False

    def call(self,name,args):
        if name not in BY_NAME:raise ValueError('未知工具：'+str(name))
        schema=BY_NAME[name]['inputSchema']
        checked_values(args,schema['properties'],'arguments')
        for key in schema.get('required',()):
            if key not in args:raise ValueError('缺少参数：'+key)
        args=copy.deepcopy(args)
        if name=='get_profiles':return profiles()
        if name=='inspect_stl':
            args['path']=args.pop('model_path')
            return self.engine.inspect(**args)
        if name=='list_workbenches':return {'workbenches':[state for _entry,state in sessions()]}
        if name in ('get_workbench_state','load_model','apply_parameters','set_preview','open_simulator'):
            session_id=args.pop('session_id',None)
            entry,state=live_session(session_id)
            if name=='get_workbench_state':return state
            return bridge_request(entry,name,args)
        if name=='validate_parameters':
            args['path']=args.pop('model_path')
            return self.engine.validate(**args)[0]
        if name=='export_gcode':
            args['path']=args.pop('model_path')
            return self.engine.export(**args)
        if name=='export_3mf':
            args['path']=args.pop('model_path')
            return self.engine.export_3mf(**args)
        if name=='render_preview':
            include_image=args.pop('include_image',True)
            result=render_preview(self.engine,args)
            if result.get('rendered') and include_image:
                picture=Path(result['path']).read_bytes()
                return result,[{'type':'image','data':base64.b64encode(picture).decode('ascii'),'mimeType':'image/png'}]
            return result
        raise ValueError('未实现的工具')

    def dispatch(self,request):
        if not isinstance(request,dict) or request.get('jsonrpc')!='2.0' or not isinstance(request.get('method'),str):
            return error(None,-32600,'Invalid Request')
        identifier=request.get('id')
        if 'id' in request and (isinstance(identifier,bool) or not isinstance(identifier,(str,int,float,type(None)))):
            return error(None,-32600,'Invalid request id')
        method=request['method']
        # Notifications have no response, including unknown notifications.
        if 'id' not in request:return None
        params=request.get('params',{})
        if not isinstance(params,dict):return error(identifier,-32602,'params must be an object')
        if method=='initialize':
            version=params.get('protocolVersion')
            if not isinstance(version,str):return error(identifier,-32602,'protocolVersion is required')
            self.initialized=True
            return response(identifier,{'protocolVersion':version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[-1],
                'capabilities':{'tools':{'listChanged':False}},
                'serverInfo':{'name':'vase-studio','version':__version__},
                'instructions':'先 get_profiles，再 inspect_stl / get_workbench_state。以真实模型和实际打印配置计算；'
                '区分 mm、比例和 cell。validate_parameters 通过后可 apply_parameters；render_preview 可检视路径。'
                '工作台实时填参需要 SHA-256 和 revision；导出不覆盖文件、不发送打印机。'
                '支持现有全局参数和高度错位渐变，不接受自定义脚本或任意逐层函数。'})
        if method=='ping':return response(identifier,{})
        if not self.initialized:return error(identifier,-32002,'请先 initialize')
        if method=='tools/list':return response(identifier,{'tools':TOOLS})
        if method=='tools/call':
            try:
                strict_object(params,('name','arguments','_meta'),'params')
                name=params.get('name')
                if not isinstance(name,str):raise ValueError('name 必须为字符串')
                result=self.call(name,params.get('arguments',{}))
                extra=[]
                if isinstance(result,tuple):result,extra=result
                content=[{'type':'text','text':json.dumps(result,ensure_ascii=False,allow_nan=False)}]+extra
                return response(identifier,{'content':content,'structuredContent':result,'isError':False})
            except Exception as exc:
                return response(identifier,{'content':[{'type':'text','text':str(exc)}],'isError':True})
        return error(identifier,-32601,'Method not found: '+method)


def response(identifier,result):return {'jsonrpc':'2.0','id':identifier,'result':result}
def error(identifier,code,message):return {'jsonrpc':'2.0','id':identifier,'error':{'code':code,'message':message}}


def main():
    if sys.stdin is None or sys.stdout is None:
        raise RuntimeError('请通过 程序文件/KoroWeave MCP.exe --mcp 启动控制台接口，不能使用窗口版程序。')
    source=getattr(sys.stdin,'buffer',sys.stdin)
    target=getattr(sys.stdout,'buffer',sys.stdout)
    server=MCPServer()
    while True:
        line=source.readline(MAX_REQUEST+1)
        if not line:break
        try:
            if len(line)>MAX_REQUEST:
                # Drain the offending line before accepting the next message.
                while line and not line.endswith(b'\n' if isinstance(line,bytes) else '\n'):
                    line=source.readline(MAX_REQUEST+1)
                result=error(None,-32700,'Request exceeds 1 MiB')
            else:
                def invalid_constant(value):raise ValueError('Non-finite JSON number: '+value)
                request=json.loads(line,parse_constant=invalid_constant)
                result=server.dispatch(request)
        except (ValueError,UnicodeError) as exc:
            result=error(None,-32700,'Parse error: '+str(exc))
        except Exception as exc:
            print('KoroWeave MCP: '+str(exc),file=sys.stderr,flush=True)
            result=error(None,-32603,'Internal error')
        if result is not None:
            output=json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(',',':'))+'\n'
            try:target.write(output.encode('utf-8'))
            except TypeError:target.write(output)
            target.flush()
    return 0


if __name__=='__main__':
    sys.exit(main())
