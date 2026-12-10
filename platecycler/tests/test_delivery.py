"""Delivery transaction tests use a fake printer; no network calls are made."""
import importlib.util
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

spec=importlib.util.spec_from_file_location('delivery_plugin',pathlib.Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py')
plugin=importlib.util.module_from_spec(spec);spec.loader.exec_module(plugin)


class FakePrinter:
    def __init__(self,bundle,statuses=None,receipt=None,start_error=None,cancel_on_upload=None):
        self.bundle=bundle
        self.statuses=statuses or [{'gcode_state':'IDLE','sdcard':True}]*2
        self.receipt=receipt or {'bytes':bundle['bytes'],'sha256':bundle['sha256']}
        self.start_error=start_error;self.cancel_on_upload=cancel_on_upload
        self.connects=self.uploads=self.starts=self.reads=0;self.closed=False
        self.request=None
    def connect(self,cancel):self.connects+=1
    def read_status(self,cancel):
        status=self.statuses[min(self.reads,len(self.statuses)-1)];self.reads+=1;return status
    def upload_verified(self,path,name,cancel):
        self.uploads+=1
        if self.cancel_on_upload:self.cancel_on_upload.set()
        return self.receipt
    def start_once(self,request,cancel):
        self.starts+=1;self.request=request
        if self.start_error:raise self.start_error
        return {'confirmed':True}
    def close(self):self.closed=True


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name)
        path=self.root/'prepared.gcode.3mf';path.write_bytes(b'synthetic prepared package')
        self.bundle=dict(plugin.file_digests(path),path=str(path),gcode_md5='a'*32,
            filaments=[{'id':'1','type':'PLA','color':'#FF0000'}])
        self.ledger=plugin.DeliveryLedger(self.root/'delivery')
        self.job_id='1'*32
    def tearDown(self):self.tmp.cleanup()
    def record(self):return json.loads(self.ledger.path(self.job_id).read_text())
    def deliver(self,printer,**options):
        return plugin.deliver_prepared_job(self.bundle,printer,self.ledger,'simulated-A1',job_id=self.job_id,**options)

    def test_verified_job_starts_once_and_records_its_identity(self):
        printer=FakePrinter(self.bundle);result=self.deliver(printer)
        self.assertEqual(result['state'],'STARTED');self.assertEqual(printer.starts,1)
        self.assertEqual(printer.reads,2);self.assertTrue(printer.closed)
        self.assertEqual(self.record()['state'],'STARTED');self.assertTrue(self.record()['start_attempted'])
        self.assertEqual(printer.request['print']['md5'],self.bundle['gcode_md5'])
        self.assertEqual(printer.request['print']['param'],'Metadata/plate_1.gcode')

    def test_busy_printer_is_not_uploaded_or_started(self):
        printer=FakePrinter(self.bundle,statuses=[{'gcode_state':'RUNNING','sdcard':True}])
        with self.assertRaisesRegex(RuntimeError,'busy'):self.deliver(printer)
        self.assertEqual((printer.uploads,printer.starts),(0,0));self.assertEqual(self.record()['state'],'FAILED')

    def test_missing_sd_card_prevents_upload(self):
        printer=FakePrinter(self.bundle,statuses=[{'gcode_state':'IDLE','sdcard':False}])
        with self.assertRaisesRegex(RuntimeError,'SD card'):self.deliver(printer)
        self.assertEqual(printer.uploads,0);self.assertEqual(printer.starts,0)

    def test_readiness_is_rechecked_after_upload(self):
        printer=FakePrinter(self.bundle,statuses=[{'gcode_state':'IDLE','sdcard':True},{'gcode_state':'PREPARE','sdcard':True}])
        with self.assertRaisesRegex(RuntimeError,'busy'):self.deliver(printer)
        self.assertEqual(printer.uploads,1);self.assertEqual(printer.starts,0)

    def test_corrupted_remote_receipt_never_starts(self):
        printer=FakePrinter(self.bundle,receipt={'bytes':self.bundle['bytes'],'sha256':'0'*64})
        with self.assertRaisesRegex(ValueError,'integrity'):self.deliver(printer)
        self.assertEqual(printer.starts,0)

    def test_changed_package_is_not_connected_or_sent(self):
        pathlib.Path(self.bundle['path']).write_bytes(b'changed')
        printer=FakePrinter(self.bundle)
        with self.assertRaisesRegex(ValueError,'changed'):self.deliver(printer)
        self.assertEqual(printer.connects,0);self.assertEqual(printer.starts,0)

    def test_cancel_after_upload_never_starts(self):
        cancel=threading.Event();printer=FakePrinter(self.bundle,cancel_on_upload=cancel)
        with self.assertRaises(InterruptedError):self.deliver(printer,cancel=cancel)
        self.assertEqual(printer.starts,0);self.assertEqual(self.record()['state'],'CANCELLED')

    def test_lost_acknowledgement_is_unknown_and_never_retried(self):
        printer=FakePrinter(self.bundle,start_error=TimeoutError('lost reply'))
        with self.assertRaises(plugin.StartUncertain):self.deliver(printer)
        self.assertEqual(self.record()['state'],'UNKNOWN');self.assertEqual(printer.starts,1)
        again=FakePrinter(self.bundle)
        with self.assertRaises(FileExistsError):self.deliver(again)
        self.assertEqual((again.connects,again.starts),(0,0));self.assertEqual(self.record()['state'],'UNKNOWN')

    def test_explicit_rejection_is_recorded_without_retry(self):
        printer=FakePrinter(self.bundle,start_error=plugin.StartRejected('authorization rejected'))
        with self.assertRaises(plugin.StartRejected):self.deliver(printer)
        self.assertEqual(self.record()['state'],'REJECTED');self.assertEqual(printer.starts,1)

    def test_new_job_identity_cannot_bypass_an_unconfirmed_start(self):
        self.ledger.reserve(self.job_id,self.bundle['sha256'],'simulated-A1')
        self.ledger.update(self.job_id,state='UNKNOWN',start_attempted=True)
        printer=FakePrinter(self.bundle)
        with self.assertRaises(plugin.StartUncertain):
            plugin.deliver_prepared_job(self.bundle,printer,self.ledger,'simulated-A1',job_id='2'*32)
        self.assertEqual((printer.connects,printer.starts),(0,0))

    def test_concurrent_delivery_for_same_target_never_connects(self):
        lock=self.ledger.acquire_target('simulated-A1')
        try:
            printer=FakePrinter(self.bundle)
            with self.assertRaisesRegex(RuntimeError,'Another delivery'):
                self.deliver(printer)
            self.assertEqual((printer.connects,printer.starts),(0,0))
        finally:lock.close()

    def test_failure_to_record_start_intent_prevents_command(self):
        original=self.ledger.update
        def update(job_id,**fields):
            if fields.get('state')=='STARTING':raise OSError('simulated disk full')
            return original(job_id,**fields)
        printer=FakePrinter(self.bundle)
        with mock.patch.object(self.ledger,'update',side_effect=update):
            with self.assertRaisesRegex(OSError,'disk full'):self.deliver(printer)
        self.assertEqual(printer.starts,0)

    def test_multi_material_external_spool_is_rejected_before_upload(self):
        self.bundle['filaments'].append({'id':'2','type':'PLA','color':'#00FF00'})
        printer=FakePrinter(self.bundle)
        with self.assertRaisesRegex(ValueError,'requires an explicit AMS'):self.deliver(printer)
        self.assertEqual(printer.uploads,0)

    def test_explicit_ams_mapping_is_checked_against_current_slots(self):
        status={'gcode_state':'IDLE','sdcard':True,'ams':{'ams':[{'id':'0','tray':[{'id':'2','tray_type':'PLA','tray_color':'FF0000FF'}]}]}}
        printer=FakePrinter(self.bundle,statuses=[status,status])
        self.deliver(printer,use_ams=True,mapping={'1':2})
        self.assertEqual(printer.request['print']['ams_mapping'],[2])

    def test_wrong_ams_material_is_not_sent(self):
        status={'gcode_state':'IDLE','sdcard':True,'ams':{'ams':[{'id':'0','tray':[{'id':'2','tray_type':'PETG','tray_color':'FF0000FF'}]}]}}
        printer=FakePrinter(self.bundle,statuses=[status,status])
        with self.assertRaisesRegex(ValueError,'expected material'):self.deliver(printer,use_ams=True,mapping={'1':2})
        self.assertEqual(printer.uploads,0)

    def test_ams_change_during_upload_prevents_start(self):
        good={'gcode_state':'IDLE','sdcard':True,'ams':{'ams':[{'id':'0','tray':[{'id':'2','tray_type':'PLA','tray_color':'FF0000FF'}]}]}}
        bad={'gcode_state':'IDLE','sdcard':True,'ams':{'ams':[{'id':'0','tray':[{'id':'2','tray_type':'PLA','tray_color':'00FF00FF'}]}]}}
        printer=FakePrinter(self.bundle,statuses=[good,bad])
        with self.assertRaisesRegex(ValueError,'expected color'):self.deliver(printer,use_ams=True,mapping={'1':2})
        self.assertEqual(printer.starts,0)

    def test_invalid_job_identity_is_rejected(self):
        with self.assertRaises(ValueError):self.ledger.path('../escape')
