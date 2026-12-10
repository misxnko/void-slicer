"""Credential persistence tests use synthetic values only; never contact a printer."""
import importlib.util
import os
import pathlib
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('credential_plugin',pathlib.Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py')
plugin=importlib.util.module_from_spec(spec);spec.loader.exec_module(plugin)

class CredentialTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt','Windows DPAPI')
    def test_current_user_roundtrip_and_corruption_rejection(self):
        encrypted=plugin.protect_access_code('TESTCODE')
        self.assertNotIn('TESTCODE',encrypted)
        self.assertEqual(plugin.protect_access_code(encrypted,unprotect=True),'TESTCODE')
        with self.assertRaises((ValueError,RuntimeError)):
            plugin.protect_access_code(encrypted[:-12]+'AAAAAAAAAAAA',unprotect=True)

    def test_missing_or_malformed_configuration_does_not_break_setup(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder)
            self.assertIsNone(plugin.read_lan_settings(root))
            plugin.write_private_json(root/'printer-state.json',{'host':'8.8.8.8'})
            self.assertIsNone(plugin.read_lan_settings(root))

    def test_configuration_validates_address_and_pins(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder)
            settings={'host':'192.168.1.80','serial':'SYNTHETICA1','mqtt_sha256':'a'*64,
                      'ftp_sha256':'b'*64,'access_code_dpapi':'synthetic encrypted placeholder'}
            plugin.write_private_json(root/'printer-state.json',settings)
            self.assertEqual(plugin.read_lan_settings(root),dict(settings,printer_model='Bambu Lab A1'))
            settings['mqtt_sha256']='bad pin'
            plugin.write_private_json(root/'printer-state.json',settings)
            self.assertIsNone(plugin.read_lan_settings(root))
