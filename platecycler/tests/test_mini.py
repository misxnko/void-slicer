"""Model isolation uses synthetic fixtures; no vendor swap program is bundled."""
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock
from test_core import project

spec=importlib.util.spec_from_file_location('mini_plugin',Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py')
pc=importlib.util.module_from_spec(spec);spec.loader.exec_module(pc)
MINI='Bambu Lab A1 mini'
SYNTHETIC=b'G0 Z175; SYNTHETIC\nG0 Y186.5;\nG0 X180;\n'

class MiniTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'mini.3mf';self.out=self.root/'mini.gcode'

    def merge(self,height='170.00',**kw):
        code=(f'; max_z_height: {height}\nG1 X1\n' if height else 'G1 X1\n').encode()
        project(self.source,model=MINI,codes=(code,))
        with mock.patch.object(pc,'MINI_SWAP_HASHES',{hashlib.sha256(SYNTHETIC).hexdigest()}):
            return pc.merge_sliced(self.source,self.out,SYNTHETIC,**kw)

    def test_mini_profile_selects_its_own_height_and_model(self):
        result=self.merge()
        self.assertEqual(result['printer_model'],MINI)
        self.assertTrue(self.out.read_bytes().endswith(SYNTHETIC))

    def test_mini_above_preview_limit_is_rejected_without_output(self):
        with self.assertRaisesRegex(ValueError,'170 mm'):self.merge('170.01')
        self.assertFalse(self.out.exists());self.assertFalse((self.root/'combined.partial').exists())

    def test_mini_missing_height_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'missing max_z_height'):self.merge('')
        self.assertFalse(self.out.exists())

    def test_a1_sequence_cannot_be_used_for_mini(self):
        project(self.source,model=MINI)
        with self.assertRaisesRegex(ValueError,'does not match'):
            pc.merge_sliced(self.source,self.out,b';synthetic A1 swap')
        self.assertFalse(self.out.exists())

    def test_mini_sequence_cannot_be_used_for_a1(self):
        project(self.source)
        with mock.patch.object(pc,'MINI_SWAP_HASHES',{hashlib.sha256(SYNTHETIC).hexdigest()}):
            with self.assertRaisesRegex(ValueError,'does not match'):
                pc.merge_sliced(self.source,self.out,SYNTHETIC)
        self.assertFalse(self.out.exists())

    def test_mini_static_extraction_requires_its_own_hash(self):
        asset=b'var synthetic=`'+SYNTHETIC+b'`;'
        name=b'browser/main-synthetic.js\0'
        toc=struct.pack('!IIIIBc',18+len(name),0,len(asset),len(asset),0,b'x')+name
        cookie=struct.pack('!8sIIII64s',b'MEI\014\013\012\013\016',len(asset)+len(toc)+88,len(asset),len(toc),312,b'python312.dll')
        exe=self.root/'converter.exe';exe.write_bytes(asset+toc+cookie)
        with self.assertRaisesRegex(ValueError,'not been validated'):pc.read_vendor_swap(exe,MINI)
        with mock.patch.object(pc,'MINI_SWAP_HASHES',{hashlib.sha256(SYNTHETIC).hexdigest()}):
            self.assertEqual(pc.read_vendor_swap(exe,MINI),SYNTHETIC)
        with self.assertRaisesRegex(ValueError,'uniquely identify'):pc.read_vendor_swap(exe)

    def test_mini_loop_count_and_optional_final_eject(self):
        self.merge(loops=3,cooldown=0,final_eject=False)
        self.assertEqual(self.out.read_bytes().count(SYNTHETIC),2)

