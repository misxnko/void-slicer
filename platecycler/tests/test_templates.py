"""Standalone template data validation. All programs here are synthetic."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec=importlib.util.spec_from_file_location('template_pc',Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py')
pc=importlib.util.module_from_spec(spec);spec.loader.exec_module(pc)

class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.a1=b'; SYNTHETIC A1\n';self.mini=b'; SYNTHETIC MINI\n'
        self.models={model:{'gcode':data.decode(),'sha256':hashlib.sha256(data).hexdigest()}
            for model,data in zip(pc.MODEL_HEIGHT_LIMITS,(self.a1,self.mini))}
        a=mock.patch.object(pc,'SUPPORTED_SWAP_HASHES',{self.models['Bambu Lab A1']['sha256']})
        b=mock.patch.object(pc,'MINI_SWAP_HASHES',{self.models['Bambu Lab A1 mini']['sha256']})
        a.start();b.start();self.addCleanup(a.stop);self.addCleanup(b.stop)
        self.write()
    def write(self):
        (self.root/'swap-templates.json').write_text(json.dumps({'format':1,'models':self.models}),encoding='utf-8')
    def test_both_models_load_without_opening_converter(self):
        with mock.patch.object(pc,'read_vendor_swap',side_effect=AssertionError('No EXE dependency')):
            self.assertEqual(pc.prepared_swap(self.root,'Bambu Lab A1'),self.a1)
            self.assertEqual(pc.prepared_swap(self.root,'Bambu Lab A1 mini'),self.mini)
    def test_modified_program_is_rejected(self):
        self.models['Bambu Lab A1']['gcode']='tampered';self.write()
        with self.assertRaisesRegex(ValueError,'integrity'):pc.load_swap_templates(self.root)
    def test_model_swapping_is_rejected_even_with_consistent_hash(self):
        self.models['Bambu Lab A1 mini']=self.models['Bambu Lab A1'];self.write()
        with self.assertRaisesRegex(ValueError,'integrity'):pc.load_swap_templates(self.root)
    def test_incomplete_pack_is_rejected(self):
        del self.models['Bambu Lab A1 mini'];self.write()
        with self.assertRaisesRegex(ValueError,'incomplete'):pc.load_swap_templates(self.root)
    def test_missing_pack_never_requests_an_executable(self):
        (self.root/'swap-templates.json').unlink()
        with self.assertRaisesRegex(ValueError,'components are missing'):pc.load_swap_templates(self.root)
