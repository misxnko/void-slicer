"""Script action semantics with a fake Orca bridge; no printer or real host is used."""
import importlib.util
import pathlib
import sys
import types
import unittest
import tempfile
import threading
from unittest import mock


class Base:
    pass


class Actions(unittest.TestCase):
    def setUp(self):
        def result(status, message=''):
            return types.SimpleNamespace(status=status, message=message)
        self.api = types.SimpleNamespace(
            script=types.SimpleNamespace(ScriptPluginCapabilityBase=Base), base=Base, plugin=lambda cls:cls,
            PluginResult=types.SimpleNamespace(Success='success',RecoverableError='error'),
            ExecutionResult=types.SimpleNamespace(success=lambda message='':result('success',message),
                skipped=lambda message='':result('skipped',message), failure=lambda status,message:result(status,message)),
            request_permissions=mock.Mock(),register_capability=mock.Mock())
        path=pathlib.Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py'
        spec=importlib.util.spec_from_file_location('pc_action_test',path)
        self.plugin=importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules,{'orca':self.api}):
            spec.loader.exec_module(self.plugin)
        patch=mock.patch.object(self.plugin,'SUPPORTED_SWAP_HASHES',{__import__('hashlib').sha256(b';SYNTHETIC_SWAP\n').hexdigest()})
        patch.start();self.addCleanup(patch.stop)
        self.controller=self.plugin.PlateCycler()
        self.controller.execute=mock.Mock(return_value=self.api.ExecutionResult.success('panel opened'))
        self.controller.post=mock.Mock()
        self.controller.current_options=mock.Mock(return_value={'templates_ready':True,'slicer':'orca-slicer.exe','output':'batch.gcode'})
        self.controller.start=mock.Mock()

    def test_quick_action_has_requested_name(self):
        self.assertEqual(self.plugin.SliceForPlateCycler().get_name(),'Slice for PlateCycler')

    def test_quick_action_uses_shared_controller(self):
        result=self.plugin.SliceForPlateCycler().execute()
        self.assertEqual(result.status,'success')
        self.controller.current_options.assert_not_called()
        self.controller.start.assert_not_called()
        self.controller.run_quick_request()
        self.controller.start.assert_called_once_with(self.controller.current_options.return_value)
        self.assertIs(self.plugin._controller,self.controller)

    def test_running_job_is_not_started_again(self):
        self.controller.busy=True
        result=self.plugin.SliceForPlateCycler().execute()
        self.assertEqual(result.status,'skipped')
        self.controller.start.assert_not_called()

    def test_missing_setup_opens_panel_without_starting(self):
        self.controller.current_options.return_value['templates_ready']=False
        self.plugin.SliceForPlateCycler().execute()
        result=self.controller.run_quick_request()
        self.assertEqual(result.status,'skipped')
        self.assertIn('components',result.message)
        self.controller.execute.assert_called_once()
        self.controller.start.assert_not_called()

    def test_host_failure_is_preserved(self):
        self.controller.execute.return_value=self.api.ExecutionResult.failure('error','host unavailable')
        result=self.plugin.SliceForPlateCycler().execute()
        self.assertEqual(result.message,'host unavailable')
        self.controller.current_options.assert_not_called()

    def test_start_error_is_reported_in_panel(self):
        self.controller.start.side_effect=ValueError('wrong printer')
        self.plugin.SliceForPlateCycler().execute()
        result=self.controller.run_quick_request()
        self.assertEqual(result.status,'error')
        self.assertEqual(self.controller.status,'wrong printer')
        self.assertEqual(self.controller.post.call_args.args[0]['status'],'wrong printer')

    def test_script_worker_defers_project_access_until_ui_poll_and_starts_once(self):
        ui_thread=threading.get_ident()
        def options():
            self.assertEqual(threading.get_ident(),ui_thread)
            return {'templates_ready':True,'slicer':'orca-slicer.exe'}
        self.controller.current_options.side_effect=options
        self.controller.storage=lambda:pathlib.Path('.')
        script=threading.Thread(target=self.plugin.SliceForPlateCycler().execute)
        script.start();script.join(3)
        self.assertFalse(script.is_alive())
        self.controller.current_options.assert_not_called()
        self.controller.on_message({'command':'poll'})
        self.controller.on_message({'command':'poll'})
        self.controller.start.assert_called_once()

    def test_closing_panel_discards_queued_quick_request(self):
        self.controller.storage=lambda:pathlib.Path('.')
        self.controller.quick_slice()
        self.controller.on_close()
        self.controller.on_message({'command':'poll'})
        self.controller.start.assert_not_called()

    def test_both_script_capabilities_are_registered(self):
        self.plugin.PlateCyclerPackage().register_capabilities()
        self.assertEqual([c.args[0] for c in self.api.register_capability.call_args_list],
            [self.plugin.PlateCycler,self.plugin.SliceForPlateCycler,self.plugin.PrintWithPlateCycler,self.plugin.BuildPlateCyclerBatch])

    def test_native_registration_requests_no_legacy_setup_permissions(self):
        self.api.host=types.SimpleNamespace(ui=types.SimpleNamespace(native_platecycler_slice=mock.Mock()))
        self.plugin.PlateCyclerPackage().register_capabilities()
        self.api.request_permissions.assert_called_once_with(threading=True)
        self.assertEqual([c.args[0] for c in self.api.register_capability.call_args_list],
            [self.plugin.PlateCycler,self.plugin.SliceForPlateCycler,self.plugin.SliceCurrentPlateForPlateCycler,
             self.plugin.PrintWithPlateCycler,self.plugin.BuildPlateCyclerBatch])

    def test_current_plate_action_requests_native_single_plate_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            self.controller.storage=lambda:pathlib.Path(folder)
            native=types.SimpleNamespace(native_platecycler_slice=mock.Mock(),native_platecycler_close=mock.Mock())
            self.api.host=types.SimpleNamespace(ui=native)
            action=self.plugin.SliceCurrentPlateForPlateCycler()
            self.assertEqual(action.get_name(),'Slice current plate for PlateCycler')
            self.assertTrue(action.is_slice_menu_action())
            with mock.patch.object(self.plugin,'load_swap_templates'),mock.patch.object(self.plugin,'launch_slicer') as launch:
                result=action.execute()
            self.assertEqual(result.status,'success')
            self.assertEqual(native.native_platecycler_slice.call_args.kwargs,{'current_plate_only':True})
            launch.assert_not_called()
            self.controller.execute.assert_not_called()

    def test_current_plate_action_never_falls_back_to_slicing_all(self):
        result=self.plugin.SliceCurrentPlateForPlateCycler().execute()
        self.assertEqual(result.status,'error')
        self.controller.start.assert_not_called()
        self.controller.execute.assert_not_called()

    def test_native_slice_starts_without_opening_settings_or_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            self.controller.storage=lambda:pathlib.Path(folder)
            native=types.SimpleNamespace(native_platecycler_slice=mock.Mock(),native_platecycler_close=mock.Mock())
            self.api.host=types.SimpleNamespace(ui=native)
            with mock.patch.object(self.plugin,'load_swap_templates'),mock.patch.object(self.plugin,'launch_slicer') as launch:
                result=self.plugin.SliceForPlateCycler().execute()
            self.assertEqual(result.status,'success')
            native.native_platecycler_slice.assert_called_once()
            self.controller.execute.assert_not_called();self.controller.start.assert_not_called()
            launch.assert_not_called()

    def test_native_slice_rejects_missing_components_before_start(self):
        with tempfile.TemporaryDirectory() as folder:
            self.controller.storage=lambda:pathlib.Path(folder)
            native=types.SimpleNamespace(native_platecycler_slice=mock.Mock(),native_platecycler_close=mock.Mock())
            self.api.host=types.SimpleNamespace(ui=native)
            result=self.plugin.SliceForPlateCycler().execute()
            self.assertEqual(result.status,'error');native.native_platecycler_slice.assert_not_called()

    def test_native_print_opens_normal_dialog_without_slicing(self):
        native=types.SimpleNamespace(native_platecycler_print=mock.Mock())
        self.api.host=types.SimpleNamespace(ui=native)
        with mock.patch.object(self.plugin,'launch_slicer') as launch:
            result=self.plugin.PrintWithPlateCycler().execute()
        self.assertEqual(result.status,'success');native.native_platecycler_print.assert_called_once()
        launch.assert_not_called();self.controller.start.assert_not_called()

    def test_native_builder_publishes_combined_package_without_transport(self):
        from test_bundle import make_source
        import zipfile,hashlib
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder);source=root/'sliced.3mf';make_source(source)
            native=types.SimpleNamespace(native_platecycler_request=lambda:{'source':str(source),
                'printer_model':'Bambu Lab A1','combined':str(root/'combined.gcode'),
                'destination':str(root/'prepared.gcode.3mf'),'loops':2,'cooldown':10,'final_eject':True},
                native_platecycler_publish=mock.Mock())
            self.api.host=types.SimpleNamespace(ui=native,plugin=types.SimpleNamespace(storage=lambda:str(root)))
            with mock.patch.object(self.plugin,'prepared_swap',return_value=b';SYNTHETIC_SWAP\n'), \
                 mock.patch.object(self.plugin,'BambuLANTransport') as transport:
                result=self.plugin.BuildPlateCyclerBatch().execute()
            self.assertEqual(result.status,'success',result.message)
            native.native_platecycler_publish.assert_called_once_with(str(root/'prepared.gcode.3mf'))
            transport.assert_not_called()
            with zipfile.ZipFile(root/'prepared.gcode.3mf') as archive:
                data=archive.read('Metadata/plate_1.gcode')
                self.assertEqual(data.count(b';SYNTHETIC_SWAP'),4)
                self.assertEqual(archive.read('Metadata/plate_1.gcode.md5').decode().strip(),hashlib.md5(data).hexdigest())

    def test_native_builder_rejects_wrong_model_without_publish(self):
        from test_bundle import make_source
        with tempfile.TemporaryDirectory() as folder:
            source=pathlib.Path(folder)/'sliced.3mf';make_source(source)
            native=types.SimpleNamespace(native_platecycler_request=lambda:{'source':str(source),'printer_model':'Bambu Lab A1 mini'},native_platecycler_publish=mock.Mock())
            self.api.host=types.SimpleNamespace(ui=native)
            result=self.plugin.BuildPlateCyclerBatch().execute()
            self.assertEqual(result.status,'error');native.native_platecycler_publish.assert_not_called()

    def test_cancelled_native_builder_never_publishes(self):
        from test_bundle import make_source
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder);source=root/'sliced.3mf';make_source(source)
            native=types.SimpleNamespace(native_platecycler_request=lambda:{'source':str(source),
                'printer_model':'Bambu Lab A1','combined':str(root/'combined.gcode'),
                'destination':str(root/'prepared.gcode.3mf'),'loops':2,'cooldown':10,'final_eject':True},native_platecycler_publish=mock.Mock())
            self.api.host=types.SimpleNamespace(ui=native,plugin=types.SimpleNamespace(storage=lambda:str(root)))
            build=self.plugin.BuildPlateCyclerBatch();build.on_cancelled()
            with mock.patch.object(self.plugin,'prepared_swap',return_value=b';SYNTHETIC_SWAP\n'):
                result=build.execute()
            self.assertEqual(result.status,'error');native.native_platecycler_publish.assert_not_called()
            self.assertFalse((root/'prepared.gcode.3mf').exists())

    def test_unload_releases_the_shared_controller(self):
        self.controller.on_unload()
        self.assertIsNone(self.plugin._controller)
        self.assertTrue(self.controller.cancel.is_set())

    def test_unload_waits_for_owned_cli_and_cleanup_before_releasing_controller(self):
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder)
            partial=root/'combined.partial';partial.write_bytes(b'synthetic')
            process=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])
            job=types.SimpleNamespace(name=str(root),cleanup=mock.Mock())
            self.controller.busy=True
            self.controller.worker=threading.Thread(target=self.controller.generate,
                args=(job,process,root/'combined.gcode',b'swap',1,10,True,partial))
            self.controller.worker.start()
            try:
                self.assertIsNone(process.poll())
                self.controller.on_unload()
                self.assertFalse(self.controller.worker.is_alive())
                self.assertIsNotNone(process.poll())
                self.assertFalse(partial.exists())
                job.cleanup.assert_called_once()
                self.assertIsNone(self.plugin._controller)
            finally:
                self.controller.cancel.set()
                if process.poll() is None:process.terminate()
                process.wait(timeout=5)
                self.controller.worker.join(5)

    def test_host_cancellation_signals_the_owned_worker(self):
        self.controller.on_cancelled()
        self.assertTrue(self.controller.cancel.is_set())

    def test_mini_project_cannot_start_through_saved_a1_connection(self):
        from test_core import project
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder);slicer=root/'orca-slicer.exe';slicer.write_bytes(b'synthetic')
            self.controller.storage=lambda:root
            self.controller.runtime_connection=lambda:{'printer_model':'Bambu Lab A1'}
            self.api.host=types.SimpleNamespace(plater=lambda:types.SimpleNamespace(
                export_3mf_copy=lambda path:project(path,model='Bambu Lab A1 mini')))
            options={'direct_print':True,'loops':1,'cooldown':0,'slicer':str(slicer),'vendor':'unused.exe'}
            with mock.patch.object(self.plugin,'launch_slicer') as launch, mock.patch.object(self.plugin,'read_vendor_swap') as read:
                with self.assertRaisesRegex(ValueError,'does not match'):
                    self.plugin.PlateCycler.start(self.controller,options)
                launch.assert_not_called();read.assert_not_called()
            self.assertFalse(list(root.glob('sessions/*/job')))

    def test_saved_mini_connection_retains_its_model(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder);self.controller.storage=lambda:root
            self.controller.trusted_probe={'host':'192.168.1.80','serial':'SYNTHETICMINI',
                'mqtt_sha256':'a'*64,'ftp_sha256':'b'*64}
            with mock.patch.object(self.plugin,'protect_access_code',return_value='encrypted-placeholder'):
                self.controller.save_connection(dict(self.controller.trusted_probe,trusted=True,
                    access_code='TESTCODE',printer_model='Bambu Lab A1 mini'))
            self.assertEqual(self.plugin.read_lan_settings(root)['printer_model'],'Bambu Lab A1 mini')

    def test_save_requires_matching_trusted_certificate_probe(self):
        self.controller.trusted_probe={'host':'192.168.1.80','serial':'SYNTHETICA1',
            'mqtt_sha256':'a'*64,'ftp_sha256':'b'*64}
        message={'host':'192.168.1.81','serial':'SYNTHETICA1','trusted':True,'access_code':'TESTCODE'}
        with mock.patch.object(self.plugin,'protect_access_code') as encrypt:
            with self.assertRaisesRegex(ValueError,'changed'):
                self.controller.save_connection(message)
            encrypt.assert_not_called()

    def test_missing_lan_settings_returns_to_export_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            self.controller.storage=lambda:pathlib.Path(folder)
            self.api.host=types.SimpleNamespace(plater=lambda:types.SimpleNamespace(project_path=lambda:''))
            with mock.patch.object(self.plugin,'read_preferences',return_value={'direct_print':True}), \
                 mock.patch.object(self.plugin,'read_lan_settings',return_value=None), \
                 mock.patch.object(self.plugin,'default_output_folder',return_value=pathlib.Path(folder)):
                options=self.plugin.PlateCycler.current_options(self.controller)
            self.assertFalse(options['direct_print']);self.assertFalse(options['lan_ready'])

    def test_unscoped_panel_commands_are_rejected_before_side_effects(self):
        self.controller.storage=mock.Mock(side_effect=RuntimeError('missing plugin context'))
        self.controller.probe_connection=mock.Mock()
        self.controller.save_connection=mock.Mock()
        self.controller.recover_connection=mock.Mock()
        for command in ('init','run','probe_lan','save_lan','check_recovery','resolve_recovery','poll'):
            with self.subTest(command=command):
                self.controller.on_message({'command':command})
                self.assertTrue(self.controller.post.call_args.args[0]['host_context_missing'])
        self.controller.start.assert_not_called()
        self.controller.current_options.assert_not_called()
        self.controller.probe_connection.assert_not_called()
        self.controller.save_connection.assert_not_called()
        self.controller.recover_connection.assert_not_called()

    def test_unscoped_close_cancels_without_committing_or_cleaning_files(self):
        self.controller.storage=mock.Mock(side_effect=RuntimeError('missing plugin context'))
        self.controller.finish_pending=mock.Mock()
        self.controller.on_close()
        self.assertTrue(self.controller.cancel.is_set())
        self.controller.finish_pending.assert_not_called()

    def test_panel_initialization_does_not_create_an_export_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder)
            export=root/'unused-export'
            self.controller.storage=lambda:root
            self.api.host=types.SimpleNamespace(plater=lambda:types.SimpleNamespace(project_path=lambda:''))
            with mock.patch.object(self.plugin,'default_output_folder',return_value=export), \
                 mock.patch.object(self.plugin,'find_slicer',return_value='orca-slicer.exe'), \
                 mock.patch.object(self.plugin,'read_preferences',return_value={}), \
                 mock.patch.object(self.plugin,'read_lan_settings',return_value=None):
                options=self.plugin.PlateCycler.current_options(self.controller)
            self.assertEqual(pathlib.Path(options['output']).parent,export)
            self.assertFalse(export.exists())

    def test_saved_connection_never_persists_or_posts_plaintext_code(self):
        with tempfile.TemporaryDirectory() as folder:
            self.controller.storage=lambda:pathlib.Path(folder)
            self.controller.trusted_probe={'host':'192.168.1.80','serial':'SYNTHETICA1',
                'mqtt_sha256':'a'*64,'ftp_sha256':'b'*64}
            with mock.patch.object(self.plugin,'protect_access_code',return_value='encrypted-placeholder'):
                self.controller.save_connection(dict(self.controller.trusted_probe,trusted=True,
                    access_code='TESTCODE',firmware='01.08.01.00'))
            saved=(pathlib.Path(folder)/'printer-state.json').read_text()
            self.assertNotIn('TESTCODE',saved)
            self.assertNotIn('TESTCODE',str(self.controller.post.call_args))
            self.assertIn('encrypted-placeholder',saved)

    def test_direct_worker_delivers_then_finishes_without_export(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder);(root/'sliced.3mf').write_bytes(b'synthetic')
            partial=root/'combined.partial';partial.write_bytes(b'synthetic')
            job=types.SimpleNamespace(name=str(root),cleanup=mock.Mock())
            process=types.SimpleNamespace(returncode=0,poll=lambda:0)
            self.controller.storage_path=root
            self.controller.storage=mock.Mock(side_effect=AssertionError('worker used host storage API'))
            lan={'host':'192.168.1.80','serial':'SYNTHETICA1','access_code':'TESTCODE',
                 'mqtt_sha256':'a'*64,'ftp_sha256':'b'*64}
            info={'gcode_sha256':'c'*64,'plates':2,'bytes':9}
            with mock.patch.object(self.plugin,'merge_sliced',return_value=info), \
                 mock.patch.object(self.plugin,'build_print_bundle',return_value={'path':'synthetic'}) as bundle, \
                 mock.patch.object(self.plugin,'BambuLANTransport') as transport, \
                 mock.patch.object(self.plugin,'deliver_prepared_job',return_value={'state':'STARTED'}) as deliver, \
                 mock.patch.object(self.plugin,'commit_staged') as commit:
                self.controller.generate(job,process,root/'combined.gcode',b'swap',1,10,True,partial,lan,False,{})
                self.assertIsNotNone(self.controller.pending)
                self.controller.cancel.set() # Accepted start must not be reported as cancelled.
                self.controller.finish_pending()
                deliver.assert_called_once();bundle.assert_called_once();transport.assert_called_once()
                commit.assert_not_called()
                self.assertIn('accepted',self.controller.status)
                job.cleanup.assert_called_once()
                self.assertFalse(partial.exists())
