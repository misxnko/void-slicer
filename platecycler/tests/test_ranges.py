"""Plate ranges use project order and keep original logical filament IDs."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

spec = importlib.util.spec_from_file_location('range_plugin', Path(__file__).resolve().parents[1] / 'plugin' / 'PlateCycler_Orca.py')
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def project(path):
    # Deliberately reverse file numbers: the UI selects project positions.
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('Metadata/project_settings.config', json.dumps({'printer_model': 'Bambu Lab A1', 'filament_type': ['PLA'] * 8}))
        models, stats = [], []
        for position, number in enumerate(range(8, 0, -1), 1):
            name = f'Metadata/plate_{number}.gcode'
            code = f'; original project plate {position}\nT{position - 1}\nG1 X{position}\n'.encode()
            z.writestr(name, code)
            z.writestr(name + '.md5', hashlib.md5(code).hexdigest())
            z.writestr(f'Metadata/plate_{number}.png', f'preview {position}'.encode())
            models.append(f'<plate><metadata key="gcode_file" value="{name}"/><metadata key="thumbnail_file" value="Metadata/plate_{number}.png"/><model_instance/></plate>')
            stats.append(f'<plate><metadata key="index" value="{number}"/><metadata key="prediction" value="60"/><metadata key="weight" value="2"/><filament id="{position}" type="PLA" color="#{position:06X}" used_m="1" used_g="2"/></plate>')
        z.writestr('Metadata/model_settings.config', '<config>' + ''.join(models) + '</config>')
        z.writestr('Metadata/slice_info.config', '<config>' + ''.join(stats) + '</config>')


class RangeTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(plugin, 'SUPPORTED_SWAP_HASHES', {hashlib.sha256(b'; SYNTHETIC SWAP\n').hexdigest()})
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source.3mf'
        project(self.source)

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self, first, last, loops=1):
        code = self.root / 'combined.gcode'
        bundle = self.root / 'batch.gcode.3mf'
        settings = dict(first_plate=first, last_plate=last, loops=loops, cooldown=2, final_eject=False)
        info = plugin.merge_sliced(self.source, code, b'; SYNTHETIC SWAP\n', **settings)
        result = plugin.build_print_bundle(self.source, code, bundle, info['gcode_sha256'], **settings)
        return code, bundle, result

    def test_first_four_exclude_other_plates_and_colors(self):
        code, bundle, result = self.prepare(1, 4)
        self.assertEqual(result['print_count'], 4)
        self.assertEqual(code.read_bytes().count(b'; SYNTHETIC SWAP'), 3)
        self.assertIn(b'original project plate 4\n', code.read_bytes())
        self.assertNotIn(b'original project plate 5\n', code.read_bytes())
        with zipfile.ZipFile(bundle) as z:
            plate = ET.fromstring(z.read('Metadata/slice_info.config')).find('plate')
            self.assertEqual([f.get('id') for f in plate.findall('filament')], ['1', '2', '3', '4'])
            meta = {m.get('key'): m.get('value') for m in plate.findall('metadata')}
            self.assertEqual(meta['weight'], '8')
            self.assertEqual(meta['prediction'], '600')

    def test_next_batch_keeps_logical_ids_five_to_eight(self):
        code, bundle, result = self.prepare(5, 8, loops=2)
        self.assertEqual(result['print_count'], 8)
        self.assertEqual(code.read_bytes().count(b'; SYNTHETIC SWAP'), 7)
        self.assertIn(b'T7\n', code.read_bytes())
        self.assertNotIn(b'T0\n', code.read_bytes())
        with zipfile.ZipFile(bundle) as z:
            plate = ET.fromstring(z.read('Metadata/slice_info.config')).find('plate')
            self.assertEqual([f.get('id') for f in plate.findall('filament')], ['5', '6', '7', '8'])
            self.assertEqual(z.read('Metadata/plate_1.png'), b'preview 5')

    def test_single_plate(self):
        code, _, result = self.prepare(6, 6)
        self.assertEqual(result['print_count'], 1)
        self.assertNotIn(b'; SYNTHETIC SWAP', code.read_bytes())

    def test_repeat_only_current_plate_when_other_plates_are_unsliced(self):
        with zipfile.ZipFile(self.source) as source:
            entries={n:source.read(n) for n in source.namelist()
                     if not n.endswith(('.gcode','.gcode.md5')) or n.startswith('Metadata/plate_3.gcode')}
        with zipfile.ZipFile(self.source,'w') as source:
            for name,data in entries.items():source.writestr(name,data)
        code, bundle, result = self.prepare(6, 6, loops=5)
        self.assertEqual(result['print_count'],5)
        self.assertEqual(code.read_bytes().count(b'original project plate 6\n'),5)
        self.assertEqual(code.read_bytes().count(b'; SYNTHETIC SWAP'),4)
        self.assertNotIn(b'original project plate 5\n',code.read_bytes())
        with zipfile.ZipFile(bundle) as z:
            plate=ET.fromstring(z.read('Metadata/slice_info.config')).find('plate')
            self.assertEqual([f.get('id') for f in plate.findall('filament')],['6'])
            self.assertEqual(z.read('Metadata/plate_1.png'),b'preview 6')

    def test_invalid_ranges_create_no_output(self):
        for first, last in ((0, 4), (4, 3), (1, 9), (-1, 2)):
            with self.subTest(first=first, last=last), self.assertRaises(ValueError):
                self.prepare(first, last)
            self.assertFalse((self.root / 'combined.gcode').exists())

    def test_all_eight_demand_a_smaller_batch(self):
        with self.assertRaisesRegex(ValueError, 'one to four'):
            self.prepare(1, 8)
        self.assertFalse((self.root / 'batch.gcode.3mf').exists())
