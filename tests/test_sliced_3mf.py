# -*- coding: utf-8 -*-
"""Sliced archive regressions: native links, exact toolpaths, and profile identity."""
from pathlib import Path
from xml.etree import ElementTree as ET
import hashlib,json,sys,tempfile,unittest,zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'));sys.path.insert(0,str(ROOT/'tests'))
from test_print_profiles import CircleModel
from vase_studio.three_mf import export_sliced_3mf,verify_sliced_3mf,read_gcode_bytes,CORE,GCODE_MEMBER
from vase_studio.profiles import default_settings,OFFICIAL_MATERIALS
from vase_studio.weave import WeaveParams
from vase_studio.gcode import generate


class SlicedArchiveTests(unittest.TestCase):
    def make_archive(self,folder,printer='A1mini',nozzle=.4,material='PLA-Translucent'):
        settings=default_settings(printer,nozzle,material,n_layers=7,continuous_wall=True)
        model=CircleModel(settings);params=WeaveParams(amp_mode='none')
        path=Path(folder)/'test.gcode.3mf'
        stats=export_sliced_3mf(model,params,settings,path)
        return path,stats,settings,model,params

    def test_all_eighteen_archives_preserve_program_and_native_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            for printer in ('A1mini','A1','P2S'):
                for nozzle in (.4,.8):
                    for material in OFFICIAL_MATERIALS:
                        with self.subTest(printer=printer,nozzle=nozzle,material=material):
                            path,stats,s,model,params=self.make_archive(folder,printer,nozzle,material)
                            plain=Path(folder)/'same-settings.gcode'
                            generate(model,params,plain,settings=s)
                            self.assertEqual(read_gcode_bytes(path),plain.read_bytes())
                            text=plain.read_text('ascii')
                            # Off-bed vendor purge/calibration is Custom; only
                            # model extrusion retains its Outer wall role.
                            executable=text.split('; EXECUTABLE_BLOCK_START\n',1)[1]
                            self.assertLess(executable.index('; FEATURE: Custom\n'),executable.index('G'))
                            end=text.split('; KERNEL_BODY_END\n',1)[1]
                            self.assertTrue(end.startswith('; FEATURE: Custom\n'))
                            self.assertTrue(stats['continuous_toolpath_preserved'])
                            self.assertFalse(stats['requires_reslicing'])
                            report=verify_sliced_3mf(path)
                            self.assertEqual(report['entries'],13)
                            self.assertEqual(report['filament_id'],{'PLA':'GFL99','PETG':'GFG99','PLA-Translucent':'GFA17'}[material])
                            with zipfile.ZipFile(path) as archive:
                                core=ET.fromstring(archive.read('3D/3dmodel.model'))
                                metadata={e.get('name'):e.text for e in core.findall('{'+CORE+'}metadata')}
                                self.assertEqual(metadata['Application'],'BambuStudio-02.09.01.70')
                                self.assertEqual(metadata['VaseStudio:Generator'],'Vase Studio-0.8.3')
                                self.assertEqual(len(core.find('{'+CORE+'}resources')),0)
                                self.assertEqual(archive.read(GCODE_MEMBER+'.md5').decode(),hashlib.md5(plain.read_bytes()).hexdigest().upper())

    def test_wrong_marker_missing_relation_wrong_ids_and_corruption_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            good,*_=self.make_archive(folder)
            with zipfile.ZipFile(good) as archive:original={n:archive.read(n) for n in archive.namelist()}
            changes=[('3D/3dmodel.model',lambda b:b.replace(b'BambuStudio-02.09.01.70',b'Vase Studio-0.8.3')),
                ('Metadata/_rels/model_settings.config.rels',lambda b:b.replace(b'/Metadata/plate_1.gcode',b'/Metadata/missing.gcode')),
                ('Metadata/slice_info.config',lambda b:b.replace(b'GFA17',b'GFL99')),
                ('Metadata/slice_info.config',lambda b:b.replace(b'nozzle_diameter="0.4"',b'nozzle_diameter="nan"')),
                (GCODE_MEMBER,lambda b:b+b'G1 E9\n')]
            for index,(name,change) in enumerate(changes):
                path=Path(folder)/(str(index)+'.gcode.3mf')
                with zipfile.ZipFile(path,'w') as archive:
                    for key,value in original.items():archive.writestr(key,change(value) if key==name else value)
                with self.subTest(changed=name),self.assertRaises(ValueError):verify_sliced_3mf(path)

    def test_unsupported_profile_or_wrong_extension_does_not_publish(self):
        with tempfile.TemporaryDirectory() as folder:
            for printer,nozzle,material,name in (('H2D',.4,'PLA','bad.gcode.3mf'),
                ('A1mini',.2,'PLA','bad.gcode.3mf'),('A1mini',.4,'PETG-CF','bad.gcode.3mf'),
                ('A1mini',.4,'PLA','wrong.3mf')):
                s=default_settings(printer,nozzle,material)
                out=Path(folder)/name
                with self.assertRaises(ValueError):export_sliced_3mf(CircleModel(s),WeaveParams(amp_mode='none'),s,out)
                self.assertFalse(out.exists())


if __name__=='__main__':unittest.main(verbosity=2)
