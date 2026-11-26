"""Archive integrity, supported profile metadata and closed experimental bead mesh."""
from pathlib import Path
import hashlib
import io
import json
import sys
import tempfile
import unittest
import warnings
import zipfile
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
from vase_studio.three_mf import read_gcode_bytes,_entries,GCODE_MEMBER
from vase_studio.profiles import default_settings,PRINTERS
from vase_studio.defaults import initial_parameters
from vase_studio import __edition__


class ThreeMfTests(unittest.TestCase):
    def archive(self,folder,items):
        path=Path(folder)/'job.3mf'
        with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as archive:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore',UserWarning)
                for name,data in items:archive.writestr(name,data)
        return path

    def test_checksum_exact_bytes_and_expanded_size(self):
        data=b'G90\nM83\nG1 X1.000 Y2.000 Z0.200 E0.123\n'
        with tempfile.TemporaryDirectory() as folder:
            path=self.archive(folder,[(GCODE_MEMBER,data),(GCODE_MEMBER+'.md5',hashlib.md5(data).hexdigest().upper())])
            self.assertEqual(read_gcode_bytes(path),data)
            with self.assertRaisesRegex(ValueError,'大小|超过'):read_gcode_bytes(path,max_bytes=len(data)-1)
            path=self.archive(folder,[(GCODE_MEMBER,data),(GCODE_MEMBER+'.md5','0'*32)])
            with self.assertRaisesRegex(ValueError,'MD5'):read_gcode_bytes(path)

    def test_model_multiple_plates_duplicate_and_corrupt_zip_are_explicit(self):
        with tempfile.TemporaryDirectory() as folder:
            for items,pattern in [([('3D/3dmodel.model',b'<model/>')],'模型'),
                ([(GCODE_MEMBER,b''),('Metadata/plate_2.gcode',b'')],'单板'),
                ([(GCODE_MEMBER,b''),(GCODE_MEMBER,b'')],'重复')]:
                with self.assertRaisesRegex(ValueError,pattern):read_gcode_bytes(self.archive(folder,items))
            path=Path(folder)/'bad.3mf';path.write_bytes(b'not a ZIP')
            with self.assertRaisesRegex(ValueError,'无法读取'):read_gcode_bytes(path)

    def test_all_twelve_profile_metadata_match_actual_selection(self):
        model=SimpleNamespace(name='Sample',path='sample.stl',source_sha256='a'*64)
        stats={'seconds':45.2,'weight_g':3.4,'filament_mm':1200}
        for printer in ('A1mini','A1','P2S'):
            for nozzle in (.4,.8):
                for material,filament in [('PLA','GFL99'),('PETG','GFG99')]:
                    settings=default_settings(printer=printer,nozzle=nozzle,material=material,continuous_wall=True)
                    picture=io.BytesIO();__import__('PIL.Image',fromlist=['Image']).new('RGB',(16,16)).save(picture,format='PNG')
                    files=_entries(model,initial_parameters(),settings,stats,picture.getvalue())
                    self.assertIn('Metadata/slice_info.config',files)
                    self.assertFalse(any(name.lower().endswith('.gcode') for name in files))
                    root=ET.fromstring(files['Metadata/model_settings.config'])
                    self.assertIsNone(root.find('./object'))
                    self.assertIsNone(root.find('./plate/model_instance'))
                    metadata=json.loads(files['Metadata/vase_studio.json'])
                    self.assertEqual(metadata['kind'],'sliced')
                    self.assertEqual(metadata['edition'],__edition__)
                    self.assertEqual(metadata['source_sha256'],model.source_sha256)
                    project=json.loads(files['Metadata/project_settings.config'])
                    self.assertEqual(project['printer_variant'],str(nozzle))
                    self.assertEqual(project['filament_type'],[material])
                    self.assertEqual(project['filament_ids'],[filament])
                    self.assertEqual(project['printer_model'],PRINTERS[printer]['model'])



if __name__=='__main__':unittest.main(verbosity=2)
