import json
import os
import tempfile
import unittest

import helpers  # noqa: F401
import presets


class FlattenTests(unittest.TestCase):
    def test_child_overrides_parent_and_inherits_dropped(self):
        store = {
            "base": {"name": "base", "layer_height": "0.2", "wall_loops": "2", "list": ["a", "b"]},
            "mid": {"name": "mid", "inherits": "base", "wall_loops": "3"},
            "leaf": {"name": "leaf", "inherits": "mid", "list": ["z"]},
        }
        flat = presets.flatten("leaf", store)
        self.assertEqual(flat["layer_height"], "0.2")
        self.assertEqual(flat["wall_loops"], "3")
        self.assertEqual(flat["list"], ["z"])  # lists replace, never merge
        self.assertNotIn("inherits", flat)
        self.assertEqual(flat["name"], "leaf")
        self.assertEqual(flat["_chain"], ["leaf", "mid", "base"])

    def test_missing_parent(self):
        with self.assertRaises(presets.PresetError) as ctx:
            presets.flatten("leaf", {"leaf": {"name": "leaf", "inherits": "ghost"}})
        self.assertIn("ghost", str(ctx.exception))

    def test_cycle(self):
        store = {"a": {"name": "a", "inherits": "b"}, "b": {"name": "b", "inherits": "a"}}
        with self.assertRaises(presets.PresetError):
            presets.flatten("a", store)

    def test_self_cycle(self):
        with self.assertRaises(presets.PresetError):
            presets.flatten("a", {"a": {"name": "a", "inherits": "a"}})

    def test_parent_from_other_store(self):
        other = {"sys": {"name": "sys", "x": "1"}}
        flat = presets.flatten("u", {"u": {"name": "u", "inherits": "sys", "y": "2"}}, other.get)
        self.assertEqual((flat["x"], flat["y"]), ("1", "2"))


class ConditionTests(unittest.TestCase):
    machine = {"printer_model": "Snapmaker U1", "printer_variant": "0.4", "nozzle_diameter": ["0.4"]}

    def test_simple(self):
        self.assertTrue(presets.condition_ok('printer_model == "Snapmaker U1"', self.machine))
        self.assertFalse(presets.condition_ok('printer_model == "Other"', self.machine))
        self.assertTrue(presets.condition_ok('nozzle_diameter[0]==0.4 && printer_model != "X"', self.machine))
        self.assertFalse(presets.condition_ok('nozzle_diameter[0]==0.6', self.machine))

    def test_unknown_forms_count_as_compatible(self):
        self.assertTrue(presets.condition_ok('printer_notes=~/.*PLA.*/', self.machine))
        self.assertTrue(presets.condition_ok("", self.machine))


class OverrideTests(unittest.TestCase):
    def test_apply(self):
        out = presets.apply_overrides({"wall_loops": "2"}, {"enable_support": True, "sparse_infill_density": "20%",
                                                            "wall_loops": 4, "brim_type": "auto_brim", "layer_height": 0.16})
        self.assertEqual(out["enable_support"], "1")
        self.assertEqual(out["sparse_infill_density"], "20%")
        self.assertEqual(out["wall_loops"], "4")
        self.assertEqual(out["brim_type"], "auto_brim")
        self.assertEqual(out["layer_height"], "0.16")

    def test_rejects_bad_values(self):
        for bad in ({"sparse_infill_density": "300"}, {"wall_loops": 0}, {"brim_type": "rm -rf"}, {"layer_height": "abc"}, {"layer_height": 9}):
            with self.assertRaises(presets.PresetError):
                presets.apply_overrides({}, bad)


class IndexTests(unittest.TestCase):
    def test_index_from_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = os.path.join(tmp, "app")
            prof = os.path.join(tmp, "prof")
            v = os.path.join(app, "resources", "profiles", "Acme")
            for kind in ("machine", "process", "filament"):
                os.makedirs(os.path.join(v, kind))
            os.makedirs(os.path.join(prof, "user", "u1", "machine"))

            def put(path, obj):
                with open(path, "w", encoding="utf-8") as h:
                    json.dump(obj, h)
            put(os.path.join(v, "machine", "fdm_base.json"), {"type": "machine", "name": "fdm_base", "instantiation": "false",
                "printable_area": ["0x0", "200x0", "200x180", "0x180"], "printable_height": "150"})
            put(os.path.join(v, "machine", "Acme One 0.4.json"), {"type": "machine", "name": "Acme One 0.4", "inherits": "fdm_base",
                "instantiation": "true", "printer_model": "Acme One", "printer_variant": "0.4", "default_print_profile": "Std"})
            put(os.path.join(v, "process", "Std.json"), {"type": "process", "name": "Std", "instantiation": "true",
                "layer_height": "0.2", "compatible_printers": ["Acme One 0.4"]})
            put(os.path.join(v, "filament", "PLA.json"), {"type": "filament", "name": "PLA", "instantiation": "true", "filament_type": ["PLA"],
                "compatible_printers": ["Acme One 0.4"]})
            put(os.path.join(v, "filament", "Other.json"), {"type": "filament", "name": "Other", "instantiation": "true", "filament_type": ["PETG"],
                "compatible_printers": ["Someone Else"]})
            put(os.path.join(prof, "user", "u1", "machine", "Mine.json"), {"name": "Mine", "inherits": "Acme One 0.4", "from": "User"})
            put(os.path.join(prof, "user", "u1", "machine", "Orphan.json"), {"name": "Orphan", "inherits": "nope", "from": "User"})
            with open(os.path.join(prof, "OrcaSlicer.conf"), "w", encoding="utf-8") as h:
                h.write(json.dumps({"models": [{"model": "Acme One", "vendor": "Acme", "nozzle_diameter": "0.4"}]}))
                h.write("\n# MD5 checksum ABCDEF\n")
            ix = presets.PresetIndex(app, prof)
            names = [p["name"] for p in ix.printers()]
            self.assertEqual(names, ["Acme One 0.4", "Mine"])  # orphan user preset skipped
            printer = ix.printers()[0]
            self.assertEqual(printer["bed"], [200, 180, 150])
            opts = ix.options(printer["id"])
            self.assertEqual([f["name"] for f in opts["filaments"]], ["PLA"])
            self.assertTrue(opts["processes"][0]["default"])
            # the user preset inherits compatibility through its parent chain
            mine = ix.printers()[1]
            self.assertEqual([f["name"] for f in ix.options(mine["id"])["filaments"]], ["PLA"])
            m, p, f = ix.resolve_choice(printer["id"], opts["processes"][0]["id"], opts["filaments"][0]["id"])
            out = presets.write_preset(m, "machine", tmp, "m.json")
            with open(out, encoding="utf-8") as handle:
                written = json.load(handle)
            self.assertNotIn("inherits", written)
            self.assertEqual(written["type"], "machine")
            self.assertEqual(written["printer_settings_id"], "Acme One 0.4")
            self.assertEqual(written["from"], "system")
            self.assertEqual(written["printable_height"], "150")  # came from the parent


if __name__ == "__main__":
    unittest.main()
