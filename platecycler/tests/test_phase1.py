"""Phase 1 fixes: stale cleanup, line breaks, BOM-safe JSON, atomic preferences, per-model templates, finished-file commit."""
import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from test_core import project

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'plugin' / 'PlateCycler_Orca.py'
spec = importlib.util.spec_from_file_location('phase1_plugin', SOURCE)
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)
DAY = 24 * 3600


def age(path, seconds):
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


class SessionSweepPolicy(unittest.TestCase):
    CURRENT = '100-aaaaaaaaaaaa'

    def decide(self, name, alive, seconds):
        return pc.session_sweep_decision(name, alive, seconds, self.CURRENT)

    def test_policy_table(self):
        self.assertFalse(self.decide(self.CURRENT, False, 10 * DAY))   # current session never
        self.assertTrue(self.decide('200-bbbbbbbbbbbb', False, 60))      # dead pid, fresh
        self.assertFalse(self.decide('200-bbbbbbbbbbbb', True, 60))      # live pid, fresh
        self.assertFalse(self.decide('200-bbbbbbbbbbbb', True, DAY - 1)) # live pid, just under 24 h
        self.assertFalse(self.decide('200-bbbbbbbbbbbb', True, DAY + 1)) # may be a slicer left open for days
        self.assertTrue(self.decide('200-bbbbbbbbbbbb', True, 7 * DAY + 1))  # reused pid: age rule alone
        self.assertTrue(self.decide('200-bbbbbbbbbbbb', False, DAY + 1))

    def test_foreign_names_and_unknown_age_are_kept(self):
        for name in ('notes', '200-xyz', 'abc-bbbbbbbbbbbb', '200-bbbbbbbbbbbb.bak', '200-BBBBBBBBBBBB'):
            self.assertFalse(self.decide(name, False, 10 * DAY), name)
        self.assertFalse(self.decide('200-bbbbbbbbbbbb', False, None))

    def test_pid_liveness_without_third_party_packages(self):
        self.assertTrue(pc.pid_is_alive(os.getpid()))
        self.assertFalse(pc.pid_is_alive(0))
        child = subprocess.Popen([sys.executable, '-B', '-c', 'pass'])
        child.wait()
        self.assertFalse(pc.pid_is_alive(child.pid))


class SessionSweep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = pathlib.Path(self.tmp.name)
        self.sessions = self.storage / 'sessions'

    def make(self, name, seconds=0, nested_seconds=None):
        folder = self.sessions / name / 'job'
        folder.mkdir(parents=True)
        file = folder / 'sliced.3mf'
        file.write_bytes(b'x')
        old = nested_seconds if nested_seconds is not None else seconds
        age(file, old)
        age(folder, old)
        age(folder.parent, old)
        return folder.parent

    def test_sweep_removes_dead_and_old_but_keeps_current_and_live_fresh(self):
        current = self.make('100-aaaaaaaaaaaa', 10 * DAY)
        dead = self.make('200-bbbbbbbbbbbb', 60)
        live = self.make('300-cccccccccccc', 60)
        reused = self.make('300-dddddddddddd', 8 * DAY)
        other = self.sessions / 'readme'
        other.mkdir()
        removed = pc.sweep_stale_sessions(self.storage, current_key='100-aaaaaaaaaaaa',
                                          alive=lambda pid: pid == 300)
        self.assertEqual(sorted(removed), ['200-bbbbbbbbbbbb', '300-dddddddddddd'])
        self.assertTrue(current.exists() and live.exists() and other.exists())
        self.assertFalse(dead.exists() or reused.exists())

    def test_newest_file_decides_age(self):
        # Folder looks old, but a file inside was just written by a live job.
        folder = self.make('300-cccccccccccc', 5 * DAY)
        (folder / 'job' / 'fresh.txt').write_bytes(b'y')
        pc.sweep_stale_sessions(self.storage, current_key='1-aaaaaaaaaaaa', alive=lambda pid: True)
        self.assertTrue(folder.exists())

    def test_missing_sessions_folder_and_delete_errors_never_raise(self):
        self.assertEqual(pc.sweep_stale_sessions(self.storage / 'nope'), [])
        self.make('200-bbbbbbbbbbbb', 60)
        with mock.patch.object(pc.shutil, 'rmtree', side_effect=OSError('locked')):
            self.assertEqual(pc.sweep_stale_sessions(self.storage, current_key='1-aaaaaaaaaaaa',
                                                     alive=lambda pid: False), [])

    def test_sweep_runs_on_a_daemon_thread(self):
        self.make('200-bbbbbbbbbbbb', 60)
        with mock.patch.object(pc, 'pid_is_alive', return_value=False):
            thread = pc.start_session_sweep(self.storage)
            self.assertTrue(thread.daemon)
            thread.join(10)
        self.assertFalse((self.sessions / '200-bbbbbbbbbbbb').exists())


class StalePartials(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = pathlib.Path(self.tmp.name)

    def test_old_foreign_partials_are_removed_on_new_commit(self):
        old = self.folder / '.platecycler-111-aaaaaaaaaaaa.partial'
        fresh = self.folder / '.platecycler-222-bbbbbbbbbbbb.partial'
        own = self.folder / f'.platecycler-{pc.SESSION_KEY}.partial'
        unrelated = self.folder / 'keep.partial'
        for path in (old, fresh, own, unrelated):
            path.write_bytes(b'x')
        age(old, 2 * DAY)
        age(own, 2 * DAY)
        age(unrelated, 2 * DAY)
        stage = self.folder / 'stage.bin'
        stage.write_bytes(b'G1\n')
        pc.commit_output(stage, self.folder / 'out.gcode')
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists() and own.exists() and unrelated.exists())
        self.assertEqual((self.folder / 'out.gcode').read_bytes(), b'G1\n')

    def test_reserving_a_stage_also_sweeps(self):
        old = self.folder / '.platecycler-111-aaaaaaaaaaaa.partial'
        old.write_bytes(b'x')
        age(old, 2 * DAY)
        stage = pc.reserve_output_stage(self.folder)
        self.assertTrue(stage.exists())
        self.assertFalse(old.exists())


class SeparatorLineBreaks(unittest.TestCase):
    SWAP = b';SWAP\n'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.source = self.root / 'sliced.3mf'
        self.out = self.root / 'out.gcode'

    def merge(self, plates, swap=None, **kw):
        swap = self.SWAP if swap is None else swap
        project(self.source, codes=plates)
        with mock.patch.object(pc, 'SUPPORTED_SWAP_HASHES', {hashlib.sha256(swap).hexdigest()}):
            info = pc.merge_sliced(self.source, self.out, swap, **kw)
        return self.out.read_bytes(), info

    def test_plate_without_trailing_newline_does_not_merge_with_the_dwell(self):
        data, info = self.merge((b'G1 X1\nM84', b'G1 X2\n'), cooldown=10, final_eject=False)
        self.assertNotIn(b'M84G4', data)
        self.assertEqual(data, b'G1 X1\nM84\nG4 P600000; 10 min \n;SWAP\nG1 X2\n')
        self.assertEqual(info['gcode_sha256'], hashlib.sha256(data).hexdigest())

    def test_lf_and_crlf_endings_get_exactly_one_break(self):
        data, _ = self.merge((b'A\n', b'B\r\n'), cooldown=1, final_eject=True)
        self.assertEqual(data, b'A\nG4 P60000; 1 min \n;SWAP\nB\r\nG4 P60000; 1 min \n;SWAP\n')

    def test_missing_break_before_swap_without_dwell_and_at_the_end(self):
        data, _ = self.merge((b'A', b'B'), cooldown=0, final_eject=True)
        self.assertEqual(data, b'A\n;SWAP\nB\n;SWAP\n')

    def test_swap_template_without_final_newline_is_terminated(self):
        data, _ = self.merge((b'A\n', b'B\n'), swap=b';SWAP', cooldown=0, final_eject=True)
        self.assertEqual(data, b'A\n;SWAP\nB\n;SWAP\n')

    def test_cr_only_ending_is_completed(self):
        data, _ = self.merge((b'A\r', b'B\n'), cooldown=0, final_eject=False)
        self.assertEqual(data, b'A\r\n;SWAP\nB\n')


class BomTolerantJson(unittest.TestCase):
    BOM = b'\xef\xbb\xbf'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

    def test_swap_templates_with_bom_load(self):
        data = b'; SYNTH A1\n'
        mini = b'; SYNTH MINI\n'
        models = {'Bambu Lab A1': {'gcode': data.decode(), 'sha256': hashlib.sha256(data).hexdigest()},
                  'Bambu Lab A1 mini': {'gcode': mini.decode(), 'sha256': hashlib.sha256(mini).hexdigest()}}
        (self.root / 'swap-templates.json').write_bytes(self.BOM + json.dumps({'format': 1, 'models': models}).encode())
        with mock.patch.object(pc, 'SUPPORTED_SWAP_HASHES', {models['Bambu Lab A1']['sha256']}), \
             mock.patch.object(pc, 'MINI_SWAP_HASHES', {models['Bambu Lab A1 mini']['sha256']}):
            self.assertEqual(pc.load_swap_templates(self.root)['Bambu Lab A1'], data)

    def test_preferences_with_bom_are_read(self):
        path = self.root / 'preferences.json'
        path.write_bytes(self.BOM + json.dumps({'loops': 4, 'cooldown': 7}).encode())
        self.assertEqual(pc.read_preferences(path), {'loops': 4, 'cooldown': 7})

    def test_printer_state_with_bom_is_read(self):
        state = {'host': '192.168.1.80', 'serial': 'SYNTHETICA1', 'mqtt_sha256': 'a' * 64,
                 'ftp_sha256': 'b' * 64, 'access_code_dpapi': 'x'}
        (self.root / 'printer-state.json').write_bytes(self.BOM + json.dumps(state).encode())
        settings = pc.read_lan_settings(self.root)
        self.assertIsNotNone(settings)
        self.assertEqual(settings['serial'], 'SYNTHETICA1')


class AtomicPreferences(unittest.TestCase):
    def test_failed_replace_keeps_the_previous_file_and_removes_the_temp(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / 'preferences.json'
            pc.write_private_json(path, {'loops': 2})
            with mock.patch.object(pc.os, 'replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    pc.write_private_json(path, {'loops': 9})
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'loops': 2})
            self.assertEqual(sorted(p.name for p in pathlib.Path(folder).iterdir()), ['preferences.json'])

    def test_start_saves_preferences_through_the_atomic_writer(self):
        source = SOURCE.read_text(encoding='utf-8')
        self.assertIn("write_private_json(self.storage() / 'preferences.json', prefs)", source)
        self.assertNotIn("'preferences.json').write_text", source)


class PerModelTemplates(unittest.TestCase):
    A1 = b'; SYNTH A1\n'
    MINI = b'; SYNTH MINI\n'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.models = {'Bambu Lab A1': {'gcode': self.A1.decode(), 'sha256': hashlib.sha256(self.A1).hexdigest()},
                       'Bambu Lab A1 mini': {'gcode': self.MINI.decode(), 'sha256': hashlib.sha256(self.MINI).hexdigest()}}
        for patch in (mock.patch.object(pc, 'SUPPORTED_SWAP_HASHES', {hashlib.sha256(self.A1).hexdigest()}),
                      mock.patch.object(pc, 'MINI_SWAP_HASHES', {hashlib.sha256(self.MINI).hexdigest()})):
            patch.start()
            self.addCleanup(patch.stop)

    def write(self):
        (self.root / 'swap-templates.json').write_text(json.dumps({'format': 1, 'models': self.models}), encoding='utf-8')

    def test_missing_mini_template_blocks_only_the_mini(self):
        del self.models['Bambu Lab A1 mini']
        self.write()
        self.assertEqual(pc.prepared_swap(self.root, 'Bambu Lab A1'), self.A1)
        with self.assertRaisesRegex(ValueError, r'A1 mini.*swap-templates\.json'):
            pc.prepared_swap(self.root, 'Bambu Lab A1 mini')
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            pc.load_swap_templates(self.root)          # strict mode is unchanged
        self.assertEqual(list(pc.load_swap_templates(self.root, allow_partial=True)), ['Bambu Lab A1'])

    def test_tampered_a1_template_blocks_only_the_a1(self):
        self.models['Bambu Lab A1']['gcode'] = 'tampered'
        self.write()
        self.assertEqual(pc.prepared_swap(self.root, 'Bambu Lab A1 mini'), self.MINI)
        with self.assertRaisesRegex(ValueError, r'Bambu Lab A1 PlateCycler template.*integrity'):
            pc.prepared_swap(self.root, 'Bambu Lab A1')

    def test_no_valid_template_fails_even_when_partial_is_allowed(self):
        self.models = {}
        self.write()
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            pc.load_swap_templates(self.root, allow_partial=True)

    def test_wrong_model_template_is_rejected_by_the_merge_in_both_directions(self):
        with tempfile.TemporaryDirectory() as folder:
            source = pathlib.Path(folder) / 's.3mf'
            for model, wrong in (('Bambu Lab A1', self.MINI), ('Bambu Lab A1 mini', self.A1)):
                project(source, codes=(b'; max_z_height: 10\nG1 X1\n',), model=model)
                with self.assertRaisesRegex(ValueError, 'does not match the project printer model'):
                    pc.merge_sliced(source, pathlib.Path(folder) / 'o.gcode', wrong)

    def test_unpinned_swap_is_rejected_for_the_a1_too(self):
        with tempfile.TemporaryDirectory() as folder:
            source = pathlib.Path(folder) / 's.3mf'
            project(source, codes=(b'G1 X1\n',))
            with self.assertRaisesRegex(ValueError, 'does not match'):
                pc.merge_sliced(source, pathlib.Path(folder) / 'o.gcode', b';ARBITRARY\n')


class FinishedFileSurvivesClose(unittest.TestCase):
    def setUp(self):
        class Base:
            pass

        def result(status, message=''):
            return types.SimpleNamespace(status=status, message=message)
        api = types.SimpleNamespace(
            script=types.SimpleNamespace(ScriptPluginCapabilityBase=Base), base=Base, plugin=lambda cls: cls,
            PluginResult=types.SimpleNamespace(Success='success', RecoverableError='error'),
            ExecutionResult=types.SimpleNamespace(success=lambda m='': result('success', m),
                                                  failure=lambda s, m: result(s, m)),
            request_permissions=mock.Mock(), register_capability=mock.Mock())
        sp = importlib.util.spec_from_file_location('phase1_actions', SOURCE)
        self.plugin = importlib.util.module_from_spec(sp)
        with mock.patch.dict(sys.modules, {'orca': api}):
            sp.loader.exec_module(self.plugin)
        self.controller = self.plugin.PlateCycler()
        self.controller.post = mock.Mock()

    def test_closing_panel_after_combining_still_commits_the_finished_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            partial = root / '.platecycler-x.partial'
            partial.write_bytes(b'G1 X1\n')
            destination = root / 'result.gcode'
            job = types.SimpleNamespace(name=str(root), cleanup=mock.Mock())
            self.controller.busy = True
            self.controller.pending = (job, partial, destination, {'plates': 1, 'bytes': 6})
            self.controller.storage = lambda: root
            self.controller.on_close()
            self.assertTrue(self.controller.cancel.is_set())
            self.assertEqual(destination.read_bytes(), b'G1 X1\n')
            self.assertTrue(self.controller.status.startswith('Ready'), self.controller.status)
            self.assertFalse(partial.exists())
            job.cleanup.assert_called_once()
            self.assertFalse(self.controller.busy)

    def test_unfinished_work_is_still_cancelled_on_close(self):
        self.controller.storage = lambda: pathlib.Path('.')
        self.controller.pending = None
        self.controller.on_close()
        self.assertTrue(self.controller.cancel.is_set())


if __name__ == '__main__':
    unittest.main()
