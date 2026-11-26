"""Regression checks for the real local-agent surface and stdio protocol."""
from pathlib import Path
import hashlib
import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'source'
sys.path.insert(0,str(SOURCE))
from vase_studio.agent_api import StudioEngine,checked_values,PARAMETER_PROPERTIES,PRINT_PROPERTIES,profiles
from vase_studio.mcp_server import MCPServer


def write_tube(path):
    points=[(15*math.cos(i*math.tau/48),15*math.sin(i*math.tau/48)) for i in range(48)]
    faces=[]
    for i,p in enumerate(points):
        q=points[(i+1)%len(points)]
        a=(p[0],p[1],0);b=(q[0],q[1],0);c=(q[0],q[1],6);d=(p[0],p[1],6)
        faces.extend(((a,b,c),(a,c,d)))
    with path.open('wb') as stream:
        stream.write(b'local agent regression fixture'.ljust(80,b' '));stream.write(struct.pack('<I',len(faces)))
        for face in faces:stream.write(struct.pack('<12fH',0,0,0,*[x for point in face for x in point],0))


class AgentChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder=tempfile.TemporaryDirectory(prefix='vase-agent-test-')
        cls.path=Path(cls.folder.name)/'tube.stl';write_tube(cls.path)
        cls.sha=hashlib.sha256(cls.path.read_bytes()).hexdigest()
        cls.engine=StudioEngine()

    @classmethod
    def tearDownClass(cls):cls.folder.cleanup()

    def test_01_schema_rejects_coercion_unknown_and_nonfinite(self):
        for value in ({'n':14.7},{'n':True},{'amp':float('nan')},{'amp_ratio':float('inf')},
                      {'n':201},{'wave':'custom'},{'exec':'bad'},[],False):
            with self.subTest(value=value),self.assertRaises(ValueError):
                checked_values(value,PARAMETER_PROPERTIES,'parameters')
        with self.assertRaises(ValueError):checked_values({'t_noz':{'first':210.5}},PRINT_PROPERTIES,'printing')
        with self.assertRaises(ValueError):checked_values({'flow_multiplier':.0009},PRINT_PROPERTIES,'printing')

    def test_02_real_model_identity_and_sections(self):
        data=self.engine.inspect(path=str(self.path),unit='mm',sample_count=4,include_layer_table=True)
        self.assertEqual(data['model']['sha256'],self.sha)
        self.assertTrue(data['printable_in_current_mode'],data['checks'])
        self.assertEqual(len(data['sections']),4)
        self.assertEqual(len(data['layer_table']),data['layer_count'])
        self.assertIn('outline_mm',data['sections'][0])
        self.assertEqual(data['analysis_options']['line_width'],.42)
        with self.assertRaises(ValueError):
            self.engine.validate(str(self.path),model_sha256='0'*64)
        with self.assertRaises(ValueError):self.engine.validate(str(self.path),parameters=[])

    def test_03_full_path_validate_export_and_no_overwrite(self):
        result,model,p,s=self.engine.validate(str(self.path),model_sha256=self.sha,
            parameters={'n':14,'amp_mode':'relative','amp_ratio':.03,'band_shift':.5})
        self.assertTrue(result['valid'],result['issues'])
        self.assertTrue(result['all_turns_checked'])
        output=Path(self.folder.name)/'export.gcode'
        data=self.engine.export(str(self.path),str(output),self.sha)
        self.assertTrue(data['exported']);self.assertFalse(data['sent_to_printer'])
        self.assertIn('G1 ',output.read_text(encoding='utf-8'))
        saved=output.read_bytes()
        with self.assertRaises(ValueError):self.engine.export(str(self.path),str(output),self.sha)
        self.assertEqual(saved,output.read_bytes())
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),self.sha)
        invalid=Path(self.folder.name)/'invalid.gcode'
        blocked=self.engine.export(str(self.path),str(invalid),self.sha,printing={'t_noz':{'first':30}})
        self.assertFalse(blocked['exported']);self.assertFalse(invalid.exists())
        wide=Path(self.folder.name)/'legacy-one-mm.gcode'
        blocked=self.engine.export(str(self.path),str(wide),self.sha,printing={'line_w':1.})
        self.assertFalse(blocked['exported']);self.assertFalse(wide.exists())

    def test_04_profiles_explain_layers_and_all_eighteen_defaults(self):
        data=profiles()
        self.assertEqual(len(data['combination_defaults']),18)
        self.assertTrue(all(s['line_w']==(.42 if s['nozzle']==.4 else .82) for s in data['combination_defaults']))
        self.assertEqual(len(data['parameter_groups']['basic']),5)
        self.assertEqual(set(data['parameter_groups']['advanced']),{'amp_mode','top_ramp_h','texture_frame','flat_h','ramp_h'})
        self.assertIn('band_shift_top',data['parameter_groups']['fine'])
        self.assertIn('cell',data['units']['band_shift'])

    def test_05_stdio_protocol_survives_errors_and_notifications(self):
        messages=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'test','version':'1'}}},
            {'jsonrpc':'2.0','method':'notifications/initialized'},
            {'jsonrpc':'2.0','id':2,'method':'tools/list'},
            {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'get_profiles','arguments':{}}},
            {'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'validate_parameters','arguments':{'model_path':str(self.path),'model_sha256':self.sha,'parameters':{'n':14.7}}}},
            {'jsonrpc':'2.0','id':5,'method':'unknown'},
            {'jsonrpc':'2.0','id':6,'method':'ping'}]
        lines=[json.dumps(item,ensure_ascii=False) for item in messages]
        lines.insert(-1,'{"jsonrpc":"2.0","id":99,"method":"ping","params":{"bad":NaN}}')
        process=subprocess.run([sys.executable,str(SOURCE/'run.py'),'--mcp'],input=('\n'.join(lines)+'\n').encode('utf-8'),
            capture_output=True,timeout=45,cwd=str(SOURCE))
        self.assertEqual(process.returncode,0,process.stderr.decode('utf-8','replace'))
        answers=[json.loads(line) for line in process.stdout.decode('utf-8').splitlines()]
        self.assertEqual(len(answers),7)
        from vase_studio import __version__
        self.assertEqual(answers[0]['result']['serverInfo']['version'],__version__)
        names={tool['name'] for tool in answers[1]['result']['tools']}
        self.assertEqual(len(names),12)
        self.assertTrue({'load_model','set_preview','render_preview','export_3mf','open_simulator'}<=names)
        self.assertFalse(answers[2]['result']['isError'])
        self.assertTrue(answers[3]['result']['isError'])
        self.assertEqual(answers[4]['error']['code'],-32601)
        self.assertEqual(answers[5]['error']['code'],-32700)
        self.assertEqual(answers[6]['result'],{})

    def test_06_render_wrapper_excludes_transport_only_option(self):
        from unittest.mock import patch
        picture=Path(self.folder.name)/'mock.png';picture.write_bytes(b'PNG-test')
        server=MCPServer()
        args={'model_path':str(self.path),'model_sha256':self.sha,'output_path':str(picture),'include_image':True}
        with patch('vase_studio.mcp_server.render_preview',return_value={'rendered':True,'path':str(picture)}) as render:
            result,content=server.call('render_preview',args)
            self.assertNotIn('include_image',render.call_args[0][1])
            self.assertEqual(content[0]['mimeType'],'image/png')
            self.assertTrue(result['rendered'])

    def test_07_sliced_default_preserves_exact_gcode_and_rejects_overwrite(self):
        from vase_studio.three_mf import read_gcode_bytes,verify_sliced_3mf
        plain=Path(self.folder.name)/'comparison.gcode'
        archive=Path(self.folder.name)/'export.gcode.3mf'
        self.engine.export(str(self.path),str(plain),self.sha)
        saved=plain.read_bytes()
        result=MCPServer().call('export_3mf',{'model_path':str(self.path),
            'model_sha256':self.sha,'output_path':str(archive)})
        self.assertTrue(result['exported'],result)
        self.assertEqual(result['kind'],'sliced')
        self.assertFalse(result['sent_to_printer'])
        self.assertFalse(result['stats']['requires_reslicing'])
        self.assertTrue(result['stats']['continuous_toolpath_preserved'])
        self.assertEqual(Path(result['stats']['path']).resolve(), archive.resolve())
        self.assertEqual(read_gcode_bytes(archive),saved)
        verify_sliced_3mf(archive,saved)
        before=archive.read_bytes()
        with self.assertRaises(ValueError):self.engine.export_3mf(str(self.path),str(archive),self.sha)
        self.assertEqual(before,archive.read_bytes())
        invalid=Path(self.folder.name)/'invalid.gcode.3mf'
        blocked=self.engine.export_3mf(str(self.path),str(invalid),self.sha,printing={'t_noz':{'first':30}})
        self.assertFalse(blocked['exported']);self.assertFalse(invalid.exists())

    def test_08_model_export_removed_and_sliced_suffix_explicit(self):
        from vase_studio.mcp_server import BY_NAME
        schema=BY_NAME['export_3mf']['inputSchema']['properties']['kind']
        self.assertEqual(schema['default'],'sliced');self.assertEqual(schema['enum'],['sliced'])
        server=MCPServer()
        for kind in ('model','other'):
            output=Path(self.folder.name)/(kind+'.3mf')
            with self.assertRaises(ValueError):
                server.call('export_3mf',{'model_path':str(self.path),'model_sha256':self.sha,
                    'output_path':str(output),'kind':kind})
            self.assertFalse(output.exists())
        output=Path(self.folder.name)/'wrong.3mf'
        with self.assertRaisesRegex(ValueError,'gcode.3mf'):
            self.engine.export_3mf(str(self.path),str(output),self.sha)
        self.assertFalse(output.exists())
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),self.sha)


if __name__=='__main__':unittest.main(verbosity=2)
