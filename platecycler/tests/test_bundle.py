"""Prepared network payload tests; no transport or physical printer is used."""
import hashlib
import importlib.util
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

spec=importlib.util.spec_from_file_location('bundle_plugin',pathlib.Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py')
plugin=importlib.util.module_from_spec(spec);spec.loader.exec_module(plugin)


def make_source(path, conflict=False, bad_number=False, unsafe=False):
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('Metadata/project_settings.config',json.dumps({'printer_model':'Bambu Lab A1','filament_type':['PLA','PETG']}))
        plates=[];statistics=[]
        for number,slot in ((9,1),(2,1 if conflict else 2)):
            code=f';Test plate {number}\nG1 X{number}\n'.encode()
            name=f'Metadata/plate_{number}.gcode'
            z.writestr(name,code);z.writestr(name+'.md5',hashlib.md5(code).hexdigest())
            z.writestr(f'Metadata/plate_{number}.png',f'test preview {number}'.encode())
            plates.append(f'<plate><metadata key="gcode_file" value="{name}"/><metadata key="thumbnail_file" value="Metadata/plate_{number}.png"/><model_instance/></plate>')
            amount='NaN' if bad_number else '1.5'
            statistics.append(f'<plate><metadata key="index" value="{number}"/><metadata key="prediction" value="60"/><metadata key="weight" value="2"/><filament id="{slot}" type="{"PLA" if number==9 else "PETG"}" color="#FF0000" used_m="{amount}" used_g="2"/></plate>')
        z.writestr('Metadata/model_settings.config','<config>'+''.join(plates)+'</config>')
        z.writestr('Metadata/slice_info.config','<config><header/> '+''.join(statistics)+'</config>')
        z.writestr('Metadata/custom_gcode_per_layer.xml','<obsolete/>')
        z.writestr('Metadata/_rels/model_settings.config.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Target="/Metadata/plate_9.gcode"/><Relationship Target="/Metadata/plate_2.gcode"/></Relationships>')
        z.writestr('[Content_Types].xml','<Types/>')
        z.writestr('3D/3dmodel.model','<model/>')
        if unsafe:z.writestr('../unexpected.txt',b'invalid path')


class BundleTests(unittest.TestCase):
    def setUp(self):
        patch=mock.patch.object(plugin,'SUPPORTED_SWAP_HASHES',{hashlib.sha256(b';SYNTHETIC_SWAP\n').hexdigest()})
        patch.start();self.addCleanup(patch.stop)
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name)
        self.source=self.root/'source.3mf';self.code=self.root/'combined.gcode';self.bundle=self.root/'queue.gcode.3mf'
        make_source(self.source)
        self.info=plugin.merge_sliced(self.source,self.code,b';SYNTHETIC_SWAP\n',loops=2,cooldown=10)

    def tearDown(self):self.tmp.cleanup()

    def build(self,**options):
        return plugin.build_print_bundle(self.source,self.code,self.bundle,self.info['gcode_sha256'],loops=2,**options)

    def test_bundle_contains_only_the_verified_combined_program(self):
        result=self.build()
        with zipfile.ZipFile(self.bundle) as z:
            self.assertEqual([n for n in z.namelist() if n.endswith('.gcode')],['Metadata/plate_1.gcode'])
            self.assertEqual(z.read('Metadata/plate_1.gcode'),self.code.read_bytes())
            self.assertEqual(z.read('Metadata/plate_1.gcode.md5').decode(),hashlib.md5(self.code.read_bytes()).hexdigest())
            self.assertIsNone(z.testzip())
        self.assertEqual(result['print_count'],4)

    def test_filament_usage_and_queue_statistics_are_combined(self):
        self.build()
        with zipfile.ZipFile(self.bundle) as z:
            root=ET.fromstring(z.read('Metadata/slice_info.config'))
        self.assertEqual(len(root.findall('plate')),1)
        plate=root.find('plate');meta={m.get('key'):m.get('value') for m in plate.findall('metadata')}
        self.assertEqual(meta['index'],'1');self.assertEqual(meta['prediction'],'2640')
        self.assertEqual(meta['weight'],'8')
        self.assertEqual({f.get('id'):f.get('used_m') for f in plate.findall('filament')},{'1':'3.0','2':'3.0'})

    def test_first_queued_preview_is_used_even_for_non_numeric_order(self):
        self.build()
        with zipfile.ZipFile(self.bundle) as z:
            self.assertEqual(z.read('Metadata/plate_1.png'),b'test preview 9')
            model=ET.fromstring(z.read('Metadata/model_settings.config'))
            self.assertEqual(len(model.findall('plate')),1)

    def test_stale_gcode_relationships_and_layer_scripts_are_removed(self):
        self.build()
        with zipfile.ZipFile(self.bundle) as z:
            self.assertNotIn('Metadata/custom_gcode_per_layer.xml',z.namelist())
            rel=ET.fromstring(z.read('Metadata/_rels/model_settings.config.rels'))
            self.assertEqual([r.get('Target') for r in rel],['/Metadata/plate_1.gcode'])

    def test_changed_gcode_cannot_be_packaged(self):
        self.code.write_bytes(b'changed program')
        with self.assertRaisesRegex(ValueError,'changed after preparation'):self.build()
        self.assertFalse(self.bundle.exists())

    def test_conflicting_project_slot_is_rejected(self):
        make_source(self.source,conflict=True)
        with self.assertRaisesRegex(ValueError,'changes material or color'):self.build()
        self.assertFalse(self.bundle.exists())

    def test_non_finite_filament_statistics_are_rejected(self):
        make_source(self.source,bad_number=True)
        with self.assertRaisesRegex(ValueError,'Invalid sliced filament'):self.build()
        self.assertFalse(self.bundle.exists())

    def test_unsafe_zip_paths_are_rejected(self):
        make_source(self.source,unsafe=True)
        with self.assertRaisesRegex(ValueError,'unsafe entry'):self.build()
        self.assertFalse(self.bundle.exists())

    def test_existing_bundle_is_not_overwritten(self):
        self.bundle.write_bytes(b'keep this')
        with self.assertRaises(FileExistsError):self.build()
        self.assertEqual(self.bundle.read_bytes(),b'keep this')

    def test_cancel_does_not_leave_a_partial_bundle(self):
        cancel=threading.Event();cancel.set()
        with self.assertRaises(InterruptedError):self.build(cancel=cancel)
        self.assertFalse(self.bundle.exists())
        self.assertFalse(list(self.root.glob('*.building')))

    def test_source_project_is_unchanged(self):
        before=self.source.read_bytes();self.build();self.assertEqual(self.source.read_bytes(),before)
