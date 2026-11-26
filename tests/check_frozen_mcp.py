"""Exercise the relocated console helper with all external Python paths removed."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import uuid
import zipfile
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]


def main():
    release=Path(sys.argv[1]).resolve()
    helper=release/'程序文件/KoroWeave MCP.exe'
    model=release/'程序文件/示例模型/敞口容器3.stl'
    output=ROOT/'dev-mcp-frozen-verification'/('run-'+uuid.uuid4().hex[:8])
    output.mkdir(parents=True)
    identity=hashlib.sha256(model.read_bytes()).hexdigest()
    # The course model has its own validated preset. Initial 1.9 mm/.57
    # defaults are deliberately not substituted into this geometric fixture.
    course={'n':14,'amp':1.9,'amp_mode':'relative','amp_ratio':.035,'band_rows':3,
        'band_shift':.5,'band_shift_top':None,'texture_frame':'follow','top_ramp_h':2.,'blend_turns':0.}
    printing={'printer':'P2S','nozzle':.4,'material':'PETG','layer_h':.2,'line_w':.42,'continuous_wall':True}
    job={'model_path':str(model),'model_sha256':identity,'unit':'cm','parameters':course,'printing':printing}
    requests=[{'jsonrpc':'2.0','id':'initialize','method':'initialize','params':{'protocolVersion':'2025-06-18'}},
        {'jsonrpc':'2.0','id':'tools','method':'tools/list'}]
    calls=[('profiles','get_profiles',{}),('inspect','inspect_stl',{'model_path':str(model),'unit':'cm'}),
        ('validate','validate_parameters',job),('render','render_preview',dict(job,output_path=str(output/'路径.png'),
            width=640,height=480,include_image=False,camera={'view':'perspective','progress':.75})),
        ('gcode','export_gcode',dict(job,output_path=str(output/'课程样例.gcode'))),
        ('removed_model','export_3mf',dict(job,output_path=str(output/'已撤下.3mf'),kind='model')),
        ('sliced','export_3mf',dict(job,output_path=str(output/'课程样例.gcode.3mf'))),
        ('invalid','validate_parameters',dict(job,parameters={'n':True})),('recovery','get_profiles',{})]
    for label,name,args in calls:
        requests.append({'jsonrpc':'2.0','id':label,'method':'tools/call',
            'params':{'name':name,'arguments':args}})
    environment=os.environ.copy()
    environment['PATH']=''
    environment['PYTHONNOUSERSITE']='1'
    for name in ('PYTHONHOME','PYTHONPATH','PYTHONSTARTUP','VIRTUAL_ENV','CONDA_PREFIX'):
        environment.pop(name,None)
    report={'passed':False,'helper':str(helper),'external_python_path_removed':True}
    try:
        completed=subprocess.run([str(helper),'--mcp'],
            input=''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in requests).encode('utf-8'),
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=environment,cwd=str(release.parent),timeout=360,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        assert completed.returncode==0,completed.stderr.decode('utf-8',errors='replace')
        replies=[json.loads(line) for line in completed.stdout.decode('utf-8').splitlines()]
        assert [r['id'] for r in replies]==[r['id'] for r in requests],replies
        answers={r['id']:r['result'] for r in replies}
        assert answers['initialize']['serverInfo']['version']=='0.8.3'
        names={tool['name'] for tool in answers['tools']['tools']}
        assert len(names)==12 and {'export_3mf','export_gcode','render_preview','open_simulator'}<=names
        export_tool=next(tool for tool in answers['tools']['tools'] if tool['name']=='export_3mf')
        kind_schema=export_tool['inputSchema']['properties']['kind']
        assert kind_schema['enum']==['sliced'] and kind_schema['default']=='sliced'
        results={label:answers[label] for label,_name,_args in calls}
        assert all(not r['isError'] for label,r in results.items() if label not in ('invalid','removed_model')),results
        assert results['invalid']['isError'] and not results['recovery']['isError'],'Invalid input did not recover'
        assert results['removed_model']['isError'] and not (output/'已撤下.3mf').exists()
        inspected=results['inspect']['structuredContent'];validated=results['validate']['structuredContent']
        rendered=results['render']['structuredContent'];exported=results['gcode']['structuredContent']
        sliced_job=results['sliced']['structuredContent']
        assert inspected['layer_count']==490
        assert inspected['default_parameters']['amp_mode']=='fixed' and inspected['default_parameters']['amp']==1.9
        assert inspected['default_parameters']['band_shift']==.57
        assert inspected['analysis_options']['line_width']==.42
        assert validated['valid'] and validated['all_turns_checked']
        assert rendered['rendered'] and rendered['stats']['dropped_turns']==0
        assert Image.open(rendered['path']).size==(640,480)
        assert exported['exported'] and not exported['sent_to_printer']
        body=Path(exported['path']).read_text(encoding='utf-8')
        assert body.count('; CHANGE_LAYER\n')==490
        assert '; line_width = 0.42\n' in body and '; filament_ids = GFG99\n' in body
        assert sliced_job['exported'] and sliced_job['kind']=='sliced' and not sliced_job['sent_to_printer']
        with zipfile.ZipFile(sliced_job['path']) as archive:
            info=json.loads(archive.read('Metadata/vase_studio.json'))
            assert info['kind']=='sliced' and info['edition']=='正式发布版'
            data=archive.read('Metadata/plate_1.gcode')
            assert data==Path(exported['path']).read_bytes()
            assert archive.read('Metadata/plate_1.gcode.md5').decode()==hashlib.md5(data).hexdigest().upper()
            assert b'BambuStudio-02.09.01.70' in archive.read('3D/3dmodel.model')
        assert hashlib.sha256(model.read_bytes()).hexdigest()==identity
        report.update(passed=True,version='0.8.3',layers=490,protocol_replies=len(replies),
            all_turns_checked=True,invalid_input_rejected_and_protocol_recovers=True,
            original_model_unchanged=True,render_stats=rendered['stats'],gcode_bytes=exported['bytes'],
            tools=len(names),course_safe_parameters_explicit=True,initial_friend_defaults_verified=True,
            course_line_width_mm=.42,course_amp_ratio=.035,
            only_sliced_3mf_exported=True,removed_model_rejected_without_output=True,
            sliced_3mf_bytes=Path(sliced_job['path']).stat().st_size,exact_gcode_preserved=True,
            run_directory=str(output))
    except Exception as error:
        report['error']=repr(error)
        raise
    finally:
        (ROOT/'dev-mcp-frozen-result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':main()
