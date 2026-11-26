"""Material identity, actual motion, and native configuration syntax regressions."""
from pathlib import Path
import json
import math
import os
import re
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
sys.path.insert(0,str(ROOT/'tests'))
from test_print_profiles import CircleModel, errors
from vase_studio.profiles import default_settings, FIL_AREA, vol_flow_limit
from vase_studio.bambu_gcode import configuration, _serialize
from vase_studio.gcode import generate
from vase_studio.machine_start import render_machine, _resolve, filament_profile_name
from vase_studio.weave import WeaveParams
from vase_studio.three_mf import _project, export_sliced_3mf
from vase_studio.agent_api import StudioEngine


class TranslucentTests(unittest.TestCase):
    def test_all_six_combinations_material_and_real_program(self):
        with tempfile.TemporaryDirectory() as folder:
            for printer in ('A1mini','A1','P2S'):
                for nozzle in (.4,.8):
                    with self.subTest(printer=printer,nozzle=nozzle):
                        s=default_settings(printer,nozzle,'PLA-Translucent',continuous_wall=True,n_layers=7)
                        self.assertEqual(errors(s),[])
                        self.assertEqual(s.density,1.22)
                        self.assertEqual(s.effective_flow_ratio,.98)
                        self.assertEqual(vol_flow_limit(nozzle,s.material,printer),12.)
                        self.assertEqual(set(s.t_noz.values()),{220.})
                        self.assertEqual(s.t_bed['first'],60 if printer=='P2S' else 65)
                        self.assertEqual(s.t_bed['other'],55 if printer=='P2S' else 65)
                        self.assertEqual(s.fan_at(3),100 if printer=='P2S' else 80)
                        official=_resolve('filament',filament_profile_name(printer,nozzle,s.material))
                        self.assertEqual(official['filament_id'],'GFA17')
                        self.assertEqual(float(official['filament_flow_ratio'][0]),.98)
                        config,native=configuration(s,0)
                        self.assertTrue(native)
                        for key,value in {'filament_type':'PLA','filament_ids':'GFA17',
                            'filament_vendor':'"Bambu Lab"','filament_density':'1.22',
                            'filament_flow_ratio':'0.98','nozzle_temperature':'220',
                            'nozzle_temperature_initial_layer':'220'}.items():
                            self.assertEqual(config[key],value)
                        machine=render_machine(s,(60,60,100,100),5)
                        self.assertIn('set_filament_type:PLA',machine['start'])
                        self.assertNotIn('set_filament_type:PLA-Translucent',machine['start'])
                        model=CircleModel(s)
                        path=Path(folder)/(printer+str(nozzle)+'.gcode')
                        stats=generate(model,WeaveParams(amp_mode='none'),path,settings=s)
                        data=path.read_bytes()
                        text=data.decode('ascii')
                        self.assertTrue(stats['continuity']['passed'])
                        self.assertIn('; filament_ids = GFA17\n',text)
                        self.assertNotIn('PLA-Translucent',text)
                        self.assertIn('; nozzle_temperature = 220\n',text)
                        self.assertIn('M109 S220',text)
                        project=_project(s)
                        self.assertEqual(project['filament_ids'],['GFA17'])
                        self.assertEqual(project['filament_type'],['PLA'])
                        self.assertEqual(project['filament_settings_id'],[filament_profile_name(printer,nozzle,s.material)])

    def test_sliced_3mf_archive_carries_same_material_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            s=default_settings('A1mini',.4,'PLA-Translucent',continuous_wall=True,n_layers=7)
            path=Path(folder)/'translucent.gcode.3mf'
            stats=export_sliced_3mf(CircleModel(s),WeaveParams(amp_mode='none'),s,path)
            self.assertEqual(stats['kind'],'sliced')
            with zipfile.ZipFile(path) as archive:
                project=json.loads(archive.read('Metadata/project_settings.config'))
                self.assertEqual(project['filament_ids'],['GFA17'])
                self.assertEqual(project['filament_type'],['PLA'])
                self.assertEqual(project['filament_vendor'],['Bambu Lab'])
                self.assertTrue(any(name.endswith('.gcode') for name in archive.namelist()))

    def test_multiplier_applies_exactly_once_to_actual_extrusion(self):
        s=default_settings('A1mini',.4,'PLA-Translucent',flow_multiplier=1.1)
        # Independent section decomposition of the .42 x .20 mm bead.
        area=.22*.20+math.pi*.10**2
        self.assertAlmostEqual(s.e_per_mm,area*.98*1.1/FIL_AREA)
        self.assertEqual(configuration(s,0)[0]['filament_flow_ratio'],'1.078')

    def test_native_scalar_integer_and_point_syntax(self):
        self.assertEqual(_serialize('0.7x0.5','coPoint'),'0.7,0.5')
        self.assertEqual(_serialize(['0x0','180x0'],'coPoints'),'0x0,180x0')
        self.assertEqual(_serialize([80.0],'coInts'),'80')
        self.assertEqual(_serialize(['Bambu PLA Translucent @BBL A1M'],'coStrings'),
            '"Bambu PLA Translucent @BBL A1M"')
        self.assertEqual(_serialize('0.4200','coFloatOrPercent'),'0.42')
        self.assertEqual(_serialize('130.00%','coFloatOrPercent'),'130%')
        with self.assertRaises(ValueError):_serialize('1.5','coInts')
        with self.assertRaises(ValueError):_serialize('nan','coFloat')

    def test_official_cube_material_identity_when_reference_available(self):
        # Optional private fixture: never included in the public source package.
        fixture = os.environ.get('VASE_TEST_CUBE_GCODE')
        if not fixture or not Path(fixture).is_file():
            self.skipTest('Set VASE_TEST_CUBE_GCODE to run the optional cube reference check')
        path = Path(fixture)
        values=dict(re.findall(r'^; (\w+) = (.*)$',path.read_text('utf-8'),re.M))
        actual=configuration(default_settings('A1mini',.4,'PLA-Translucent'),0)[0]
        for key in ('filament_ids','filament_type','filament_vendor','filament_density',
                    'filament_diameter','filament_flow_ratio','nozzle_temperature'):
            self.assertEqual(actual[key],values[key],key)


if __name__=='__main__':unittest.main(verbosity=2)
