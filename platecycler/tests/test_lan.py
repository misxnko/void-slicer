"""Real sockets/TLS and paho client against an in-process, loopback-only fake A1."""
import importlib.util
import pathlib
import tempfile
import unittest
import ssl
import json
import sys
import threading
from lan_simulator import SimulatedA1,SERIAL

spec=importlib.util.spec_from_file_location('lan_plugin',pathlib.Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py')
plugin=importlib.util.module_from_spec(spec);spec.loader.exec_module(plugin)
try:
    import paho.mqtt.client
    HAVE_PAHO=True
except ImportError:HAVE_PAHO=False


@unittest.skipUnless(HAVE_PAHO,'paho-mqtt 2.1.0 is needed for LAN simulator tests')
class LANTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name)
        path=self.root/'prepared.gcode.3mf';path.write_bytes(b'local simulator payload'*10000)
        self.bundle=dict(plugin.file_digests(path),path=str(path),gcode_md5='a'*32,
            filaments=[{'id':'1','type':'PLA','color':'#FF0000'}])
        self.ledger=plugin.DeliveryLedger(self.root/'ledger');self.job_id='2'*32
    def tearDown(self):self.tmp.cleanup()
    def run_job(self,sim):
        return plugin.deliver_prepared_job(self.bundle,sim.adapter(plugin),self.ledger,'simulated-A1',job_id=self.job_id)

    def test_real_tls_ftps_upload_readback_and_one_mqtt_start(self):
        with SimulatedA1() as sim:
            result=self.run_job(sim)
            self.assertTrue(result['start_confirmed']);self.assertEqual(len(sim.starts),1)
            self.assertEqual(sim.files[result['remote_name']],pathlib.Path(self.bundle['path']).read_bytes())
            self.assertGreaterEqual(sim.status_requests,2)
            self.assertTrue(sim.data_sessions);self.assertTrue(all(sim.data_sessions),'FTPS data channels did not resume the control TLS session')

    def test_changed_mqtt_certificate_stops_before_credentials(self):
        with SimulatedA1() as sim:
            adapter=sim.adapter(plugin);adapter.mqtt_pin='0'*64
            with self.assertRaises(ssl.SSLError):adapter.connect()
            adapter.close();self.assertEqual(sim.mqtt_logins,[])

    def test_changed_ftps_certificate_stops_before_ftp_credentials(self):
        with SimulatedA1() as sim:
            adapter=sim.adapter(plugin);adapter.ftp_pin='0'*64
            with self.assertRaises(ssl.SSLError):plugin.deliver_prepared_job(self.bundle,adapter,self.ledger,'simulated-A1',job_id=self.job_id)
            self.assertEqual(sim.ftp_logins,[]);self.assertEqual(sim.starts,[])

    def test_readback_corruption_is_not_printed_and_own_upload_is_removed(self):
        with SimulatedA1('corrupt_upload') as sim:
            with self.assertRaisesRegex(ValueError,'integrity'):self.run_job(sim)
            self.assertEqual(sim.starts,[]);self.assertEqual(sim.files,{})

    def test_dropped_start_reply_is_not_reconnected_or_resent(self):
        with SimulatedA1('drop_start') as sim:
            with self.assertRaises(plugin.StartUncertain):self.run_job(sim)
            self.assertEqual(len(sim.starts),1)
            self.assertEqual(json.loads(self.ledger.path(self.job_id).read_text())['state'],'UNKNOWN')
            self.assertEqual(len(sim.files),1,'A possibly printing file must not be deleted')

    def test_matching_live_job_status_can_confirm_start(self):
        with SimulatedA1('status_only') as sim:
            result=self.run_job(sim)
            self.assertTrue(result['start_confirmed']);self.assertEqual(len(sim.starts),1)

    def test_explicit_authorization_rejection_is_not_retried(self):
        with SimulatedA1('reject_start') as sim:
            with self.assertRaises(plugin.StartRejected):self.run_job(sim)
            self.assertEqual(len(sim.starts),1)

    def test_busy_printer_receives_no_file_or_start(self):
        with SimulatedA1('busy') as sim:
            with self.assertRaisesRegex(RuntimeError,'busy'):self.run_job(sim)
            self.assertEqual(sim.files,{});self.assertEqual(sim.starts,[])

    def test_certificate_probe_sends_no_credentials_or_commands(self):
        with SimulatedA1() as sim:
            pins=plugin.probe_printer_certificates('127.0.0.1',SERIAL,mqtt_port=sim.mqtt.server_address[1],ftp_port=sim.ftp.server_address[1],allow_loopback=True)
            self.assertEqual(pins,{'mqtt_sha256':sim.pin,'ftp_sha256':sim.pin})
            self.assertEqual(sim.mqtt_logins,[]);self.assertEqual(sim.ftp_logins,[]);self.assertEqual(sim.starts,[])

    def test_recovery_uses_fresh_tls_status_without_upload_or_start(self):
        self.ledger.reserve(self.job_id,self.bundle['sha256'],'simulated-A1')
        self.ledger.update(self.job_id,state='UNKNOWN',start_attempted=True)
        with SimulatedA1() as sim:
            report=plugin.review_delivery_recovery(sim.adapter(plugin),self.ledger,'simulated-A1')
            resolved=plugin.review_delivery_recovery(sim.adapter(plugin),self.ledger,'simulated-A1',
                expected=report['records'],operator_confirmed=True)
            self.assertTrue(resolved['resolved'])
            self.assertEqual(sim.starts,[]);self.assertEqual(sim.files,{})
            self.assertEqual(sim.ftp_logins,[]);self.assertGreaterEqual(sim.status_requests,2)

    def test_client_needs_no_local_bind_or_listener_permission(self):
        client_thread=threading.get_ident();active=[False];binds=[]
        def audit(event,args):
            if active[0] and threading.get_ident()==client_thread and event=='socket.bind':
                binds.append(str(args))
        sys.addaudithook(audit)
        with SimulatedA1() as sim:
            active[0]=True
            try:self.run_job(sim)
            finally:active[0]=False
            self.assertEqual(binds,[])
