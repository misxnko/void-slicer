"""Dependency-free regression tests. Synthetic fixtures contain no vendor assets."""
import hashlib
import importlib.util
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock
import zipfile
import subprocess
import os

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'plugin' / 'PlateCycler_Orca.py'
spec = importlib.util.spec_from_file_location('platecycler', SOURCE)
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def project(path, codes=(b';PLATE_A\nG1 X1\n', b';PLATE_B\nG1 X2\n'), model='Bambu Lab A1', corrupt=False, missing=False):
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('Metadata/project_settings.config', json.dumps({'printer_model': model}))
        plates = []
        # Deliberately nonnumeric order: metadata order is the queue order.
        for index, code in zip((9, 2), codes):
            name = f'Metadata/plate_{index}.gcode'
            plates.append(f'<plate><metadata key="gcode_file" value="{name}"/><model_instance/></plate>')
            if not (missing and index == 2):
                archive.writestr(name, code)
                archive.writestr(name + '.md5', '0' * 32 if corrupt else hashlib.md5(code).hexdigest().upper())
        archive.writestr('Metadata/model_settings.config', '<config>' + ''.join(plates) + '</config>')


class CoreTests(unittest.TestCase):
    def setUp(self):
        # merge_sliced pins the swap program to the printer model's template hashes.
        patch = mock.patch.object(plugin, 'SUPPORTED_SWAP_HASHES', {hashlib.sha256(b';SYNTHETIC_TEST_SWAP\n').hexdigest()})
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.source = self.root / 'sliced.3mf'
        self.out = self.root / 'result.gcode'
        self.swap = b';SYNTHETIC_TEST_SWAP\n'
        project(self.source)

    def tearDown(self):
        self.tmp.cleanup()

    def merge(self, **kwargs):
        return plugin.merge_sliced(self.source, self.out, self.swap, **kwargs)

    def assertNoOutput(self):
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / 'combined.partial').exists())

    def test_metadata_order_and_exact_source_bytes(self):
        self.merge(cooldown=0)
        self.assertEqual(self.out.read_bytes(), b';PLATE_A\nG1 X1\n' + self.swap + b';PLATE_B\nG1 X2\n' + self.swap)

    def test_source_archive_unchanged(self):
        before = self.source.read_bytes()
        self.merge()
        self.assertEqual(self.source.read_bytes(), before)

    def test_whole_queue_loops(self):
        info = self.merge(loops=3, cooldown=10)
        data = self.out.read_bytes()
        self.assertEqual(info['plates'], 6)
        self.assertEqual(data.count(b';PLATE_A'), 3)
        self.assertEqual(data.count(b';PLATE_B'), 3)
        self.assertEqual(data.count(b';SYNTHETIC_TEST_SWAP'), 6)
        self.assertEqual(data.count(b'G4 P600000; 10 min \n'), 6)

    def test_can_leave_last_plate_installed(self):
        self.merge(cooldown=0, final_eject=False)
        data = self.out.read_bytes()
        self.assertEqual(data.count(self.swap), 1)
        self.assertTrue(data.endswith(b';PLATE_B\nG1 X2\n'))

    def test_one_plate_without_final_eject(self):
        project(self.source, codes=(b';ONLY\nG1 X1\n',))
        self.merge(cooldown=0, final_eject=False)
        self.assertEqual(self.out.read_bytes(), b';ONLY\nG1 X1\n')

    def test_overwrite_is_refused(self):
        self.out.write_bytes(b'existing output')
        with self.assertRaises(FileExistsError):
            self.merge()
        self.assertEqual(self.out.read_bytes(), b'existing output')

    def test_wrong_printer_is_refused(self):
        project(self.source, model='Bambu Lab P1S')
        with self.assertRaisesRegex(ValueError, 'Bambu Lab A1'):
            self.merge()
        self.assertNoOutput()

    def test_missing_populated_plate_is_refused(self):
        project(self.source, missing=True)
        with self.assertRaisesRegex(ValueError, 'missing sliced'):
            self.merge()
        self.assertNoOutput()

    def test_empty_plate_is_refused(self):
        project(self.source, codes=(b'',))
        with self.assertRaisesRegex(ValueError, 'empty'):
            self.merge()
        self.assertNoOutput()

    def test_binary_plate_is_refused(self):
        project(self.source, codes=(b'G1\0binary',))
        with self.assertRaisesRegex(ValueError, 'binary'):
            self.merge()
        self.assertNoOutput()

    def test_corrupted_checksum_is_refused(self):
        project(self.source, corrupt=True)
        with self.assertRaisesRegex(ValueError, 'integrity'):
            self.merge()
        self.assertNoOutput()

    def test_cancel_leaves_no_output(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(InterruptedError):
            self.merge(cancel=event)
        self.assertNoOutput()

    def test_bad_limits_are_refused(self):
        for options in ({'loops': 0}, {'loops': 100}, {'cooldown': -1}, {'cooldown': 61}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.merge(**options)
            self.assertNoOutput()

    def test_invalid_converter_is_refused(self):
        fake = self.root / 'PlateCycler.exe'
        fake.write_bytes(b'not a PyInstaller archive')
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            plugin.read_vendor_swap(fake)

    def test_copy_as_path_quotes_are_supported(self):
        self.assertEqual(plugin.user_path('  "C:\\Prints\\my file.gcode"  '), pathlib.Path('C:\\Prints\\my file.gcode'))

    def test_empty_path_is_refused(self):
        with self.assertRaises(ValueError):
            plugin.user_path('   ')

    def test_output_is_only_published_after_complete_write(self):
        with mock.patch.object(plugin.os, 'fsync', side_effect=OSError('simulated disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                self.merge()
        self.assertNoOutput()
        self.assertFalse(list(self.root.glob('.platecycler-*.partial')))

    def test_atomic_commit_preserves_a_competing_output(self):
        stage = self.root / 'complete.partial'
        stage.write_bytes(b'completed job')
        self.out.write_bytes(b'another process created this')
        with self.assertRaises(FileExistsError):
            plugin.commit_output(stage, self.out)
        self.assertEqual(self.out.read_bytes(), b'another process created this')
        self.assertFalse(list(self.root.glob('.platecycler-*.partial')))

    def test_cancel_before_atomic_publish(self):
        stage = self.root / 'complete.partial'
        stage.write_bytes(b'completed job')
        event = threading.Event()
        with mock.patch.object(plugin.os, 'fsync', side_effect=lambda _: event.set()):
            with self.assertRaises(InterruptedError):
                plugin.commit_output(stage, self.out, event)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob('.platecycler-*.partial')))

    def test_deferred_commit_keeps_final_filename_absent(self):
        partial = self.root / '.platecycler-reserved.partial'
        partial.touch()
        info = self.merge(cooldown=0, stage_path=partial, defer_commit=True)
        self.assertTrue(partial.exists())
        self.assertFalse(self.out.exists())
        plugin.commit_staged(partial, self.out)
        self.assertFalse(partial.exists())
        self.assertEqual(self.out.stat().st_size, info['bytes'])

    def test_failed_deferred_job_removes_reserved_file(self):
        partial = self.root / '.platecycler-reserved.partial'
        partial.touch()
        project(self.source, corrupt=True)
        with self.assertRaises(ValueError):
            self.merge(stage_path=partial, defer_commit=True)
        self.assertFalse(partial.exists())
        self.assertNoOutput()

    def test_damaged_preferences_are_ignored(self):
        path = self.root / 'preferences.json'
        for value in ('{invalid json', '[]', 'null', '"wrong type"'):
            path.write_text(value)
            self.assertEqual(plugin.read_preferences(path), {})

    def test_preferences_are_filtered_and_bounded(self):
        path = self.root / 'preferences.json'
        path.write_text(json.dumps({'vendor':'converter.exe','loops':'2','cooldown':-1,
                                    'final_eject':'false','command':'replace defaults','slicer':[]}))
        self.assertEqual(plugin.read_preferences(path), {'vendor':'converter.exe','loops':2})

    def test_tall_model_is_refused(self):
        project(self.source, codes=(b'; max_z_height: 245.01\nG1 X1\n',))
        with self.assertRaisesRegex(ValueError, '245 mm'):
            self.merge()
        self.assertNoOutput()

    def test_model_at_published_height_limit_is_accepted(self):
        project(self.source, codes=(b'; max_z_height: 245.00\nG1 X1\n',))
        self.merge()
        self.assertTrue(self.out.exists())

    def test_session_command_is_stable_across_jobs(self):
        first = plugin.SessionJob(self.root)
        one = plugin.slicer_command(pathlib.Path(first.name)/'current-project.3mf', 'orca-slicer.exe', first.name)
        first.cleanup()
        second = plugin.SessionJob(self.root)
        two = plugin.slicer_command(pathlib.Path(second.name)/'current-project.3mf', 'orca-slicer.exe', second.name)
        self.assertEqual(first.name, second.name)
        self.assertEqual(one, two)
        second.cleanup()

    def test_session_will_not_take_over_an_existing_job(self):
        first = plugin.SessionJob(self.root)
        sentinel = pathlib.Path(first.name)/'do-not-delete.txt'
        sentinel.write_text('active job')
        with self.assertRaisesRegex(RuntimeError, 'already has job files'):
            plugin.SessionJob(self.root)
        self.assertEqual(sentinel.read_text(), 'active job')
        first.cleanup()

    def test_different_plugin_sessions_have_different_workspaces(self):
        one = plugin.SessionJob(self.root)
        with mock.patch.object(plugin, 'SESSION_KEY', 'another-session'):
            two = plugin.SessionJob(self.root)
        self.assertNotEqual(one.name, two.name)
        one.cleanup();two.cleanup()

    def test_output_name_suggestion_never_overwrites(self):
        self.out.write_bytes(b'first')
        self.out.with_name('result_2.gcode').write_bytes(b'second')
        self.assertEqual(plugin.available_output_path(self.out).name, 'result_3.gcode')
        self.assertEqual(self.out.read_bytes(), b'first')

    def test_bad_output_folder_preference_falls_back(self):
        self.assertEqual(plugin.default_output_folder({'output_folder':'""'}), pathlib.Path.home()/'Documents'/'PlateCycler')
        self.assertEqual(plugin.default_output_folder({'output_folder':'relative-folder'}), pathlib.Path.home()/'Documents'/'PlateCycler')

    def test_known_local_install_layout_is_recognized(self):
        source=self.root/'orca_plugins'/'PlateCycler_Orca'/'PlateCycler_Orca.py'
        # Windows may expose TEMP through an 8.3 alias; the resolver returns
        # the canonical path, so compare the same filesystem spelling.
        self.assertEqual(plugin.local_registration_storage(source),(self.root/'orca_plugins'/'plugin_data'/'PlateCycler_Orca').resolve())

    def test_unknown_layout_does_not_guess_storage(self):
        self.assertIsNone(plugin.local_registration_storage(self.root/'custom'/'plugin.py'))

    def test_reserved_output_stage_is_stable_and_exclusive(self):
        first=plugin.reserve_output_stage(self.root)
        with self.assertRaises(FileExistsError):
            plugin.reserve_output_stage(self.root)
        first.unlink()
        second=plugin.reserve_output_stage(self.root)
        self.assertEqual(first,second)
        second.unlink()

    def test_missing_file_cleanup_does_not_emit_a_delete_request(self):
        missing=self.root/'already-renamed.partial'
        with mock.patch.object(pathlib.Path,'unlink',side_effect=AssertionError('unnecessary deletion')):
            plugin.remove_file_if_present(missing)

    def test_existing_partial_can_be_cleaned(self):
        partial=self.root/'abandoned.partial';partial.write_bytes(b'incomplete')
        plugin.remove_file_if_present(partial)
        self.assertFalse(partial.exists())

    def test_replaced_session_link_is_never_traversed_for_cleanup(self):
        job = plugin.SessionJob(self.root)
        session = pathlib.Path(job.name).parent
        backup = session.with_name(session.name+'-original')
        protected = self.root/'protected'
        protected.mkdir();(protected/'job').mkdir()
        sentinel = protected/'job'/'keep.txt';sentinel.write_text('protected')
        session.rename(backup)
        if os.name == 'nt':
            result = subprocess.run(['cmd','/c','mklink','/J',str(session),str(protected)],capture_output=True)
            if result.returncode:
                backup.rename(session)
                self.skipTest('Junction creation is unavailable in this environment')
        else:
            session.symlink_to(protected, target_is_directory=True)
        try:
            with self.assertRaisesRegex(OSError, 'link'):
                job.cleanup()
            self.assertEqual(sentinel.read_text(), 'protected')
        finally:
            if os.name == 'nt':
                os.rmdir(session)
            else:
                session.unlink()
            backup.rename(session)
            job.cleanup()


if __name__ == '__main__':
    unittest.main(verbosity=2)
