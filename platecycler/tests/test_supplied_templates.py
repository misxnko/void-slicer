"""Exercise the supplied template pack through batch generation for both models."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from test_ranges import plugin, project

class SuppliedTemplates(unittest.TestCase):
    def test_supplied_sequences_are_preserved_in_five_print_batches(self):
        storage=Path(__file__).resolve().parents[1]/'templates'
        templates=plugin.load_swap_templates(storage)
        provenance=json.loads((storage/'provenance.json').read_text(encoding='utf-8'))
        for model,swap in templates.items():
            with self.subTest(model=model), tempfile.TemporaryDirectory() as folder:
                recorded=next(p for p in provenance['models'] if p['model']==model)
                self.assertEqual(hashlib.sha256(swap).hexdigest(),recorded['embedded_sha256'])
                root=Path(folder);source=root/'sliced.3mf';project(source)
                with zipfile.ZipFile(source) as z:entries={n:z.read(n) for n in z.namelist()}
                settings=json.loads(entries['Metadata/project_settings.config']);settings['printer_model']=model
                entries['Metadata/project_settings.config']=json.dumps(settings).encode()
                for name in list(entries):
                    if name.endswith('.gcode'):
                        entries[name]=b'; max_z_height: 1.0\n'+entries[name]
                        entries[name+'.md5']=hashlib.md5(entries[name]).hexdigest().encode()
                with zipfile.ZipFile(source,'w') as z:
                    for name,data in entries.items():z.writestr(name,data)
                code=root/'combined.gcode';destination=root/'batch.gcode.3mf'
                options=dict(first_plate=3,last_plate=3,loops=5,cooldown=10,final_eject=True)
                info=plugin.merge_sliced(source,code,swap,**options)
                result=plugin.build_print_bundle(source,code,destination,info['gcode_sha256'],**options)
                self.assertEqual(result['print_count'],5)
                self.assertEqual(code.read_bytes().count(swap),5)
                with zipfile.ZipFile(destination) as z:
                    embedded=z.read('Metadata/plate_1.gcode')
                    self.assertEqual(embedded,code.read_bytes())
                    self.assertEqual(hashlib.md5(embedded).hexdigest(),z.read('Metadata/plate_1.gcode.md5').decode().strip())
