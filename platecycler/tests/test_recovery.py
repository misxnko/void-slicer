"""Recovery never uploads, removes remote files, or starts a job."""
import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

SOURCE=pathlib.Path(__file__).resolve().parents[1]/'plugin'/'PlateCycler_Orca.py'
spec=importlib.util.spec_from_file_location('recovery_plugin',SOURCE)
plugin=importlib.util.module_from_spec(spec);spec.loader.exec_module(plugin)

class ReadOnlyPrinter:
    def __init__(self,status=None):
        self.status=status or {'gcode_state':'IDLE','sdcard':True}
        self.connects=self.reads=0;self.closed=False
    def connect(self,cancel):self.connects+=1
    def read_status(self,cancel):self.reads+=1;return self.status
    def close(self):self.closed=True
    def upload_verified(self,*args):raise AssertionError('recovery uploaded a file')
    def start_once(self,*args):raise AssertionError('recovery started a print')
    def cleanup_upload(self,*args):raise AssertionError('recovery deleted a remote file')

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name)
        self.ledger=plugin.DeliveryLedger(self.root);self.target='SYNTHETICA1';self.job='1'*32
        self.ledger.reserve(self.job,'a'*64,self.target)
        self.ledger.update(self.job,state='UNKNOWN',start_attempted=True,remote_name='platecycler_'+self.job+'.gcode.3mf')
    def tearDown(self):self.tmp.cleanup()
    def review(self,printer=None,**kwargs):
        return plugin.review_delivery_recovery(printer or ReadOnlyPrinter(),self.ledger,self.target,**kwargs)
    def state(self):return json.loads(self.ledger.path(self.job).read_text())

    def test_review_reads_status_but_does_not_modify_unknown_record(self):
        printer=ReadOnlyPrinter({'gcode_state':'RUNNING','sdcard':True})
        before=self.ledger.path(self.job).read_bytes();report=self.review(printer)
        self.assertEqual(report['printer_state'],'RUNNING');self.assertFalse(report['resolved'])
        self.assertEqual(len(report['records']),1);self.assertEqual(self.ledger.path(self.job).read_bytes(),before)
        self.assertEqual(printer.reads,1);self.assertTrue(printer.closed)

    def test_confirmation_and_fresh_ready_status_are_required(self):
        records=self.review()['records'];printer=ReadOnlyPrinter()
        with self.assertRaisesRegex(ValueError,'physical'):
            self.review(printer,expected=records,operator_confirmed=False)
        self.assertEqual(printer.connects,0);self.assertEqual(self.state()['state'],'UNKNOWN')
        busy=ReadOnlyPrinter({'gcode_state':'RUNNING','sdcard':True})
        with self.assertRaisesRegex(RuntimeError,'busy'):
            self.review(busy,expected=records,operator_confirmed=True)
        self.assertEqual(self.state()['state'],'UNKNOWN')

    def test_resolution_preserves_history_and_allows_a_new_identity(self):
        records=self.review()['records']
        report=self.review(expected=records,operator_confirmed=True)
        self.assertTrue(report['resolved']);self.assertEqual(self.state()['state'],'RESOLVED')
        self.assertEqual(self.state()['previous_state'],'UNKNOWN')
        self.assertTrue(self.state()['start_attempted'])
        self.ledger.reserve('2'*32,'b'*64,self.target)
        with self.assertRaises(FileExistsError):self.ledger.reserve(self.job,'a'*64,self.target)

    def test_changed_records_cannot_be_resolved_from_stale_review(self):
        records=self.review()['records']
        self.ledger.update(self.job,state='STARTING')
        printer=ReadOnlyPrinter()
        with self.assertRaisesRegex(ValueError,'changed'):
            self.review(printer,expected=records,operator_confirmed=True)
        self.assertEqual(printer.connects,0);self.assertEqual(self.state()['state'],'STARTING')

    def test_cancelled_resolution_keeps_blocking_record(self):
        records=self.review()['records'];cancel=threading.Event();cancel.set()
        with self.assertRaises(InterruptedError):
            self.review(expected=records,operator_confirmed=True,cancel=cancel)
        self.assertEqual(self.state()['state'],'UNKNOWN')

    def test_active_target_owner_blocks_recovery(self):
        handle=self.ledger.acquire_target(self.target)
        try:
            with self.assertRaisesRegex(RuntimeError,'Another delivery'):self.review()
        finally:handle.close()

    def test_kernel_lock_releases_when_owning_process_exits_abruptly(self):
        script='''import importlib.util,sys,os
spec=importlib.util.spec_from_file_location('lock_child',sys.argv[1])
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
handle=m.DeliveryLedger(sys.argv[2]).acquire_target('SYNTHETICA1')
print('LOCKED',flush=True)
sys.stdin.readline()
os._exit(0)
'''
        child=subprocess.Popen([sys.executable,'-c',script,str(SOURCE),str(self.root)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(),'LOCKED')
            with self.assertRaisesRegex(RuntimeError,'Another delivery'):
                self.ledger.acquire_target(self.target)
            child.communicate('\n',timeout=5)
            self.assertEqual(child.returncode,0)
            handle=self.ledger.acquire_target(self.target);handle.close()
            self.assertEqual(self.state()['state'],'UNKNOWN','Crash must not clear the uncertain start')
        finally:
            if child.poll() is None:child.kill();child.communicate(timeout=5)

    def test_failed_record_write_does_not_report_resolution(self):
        records=self.review()['records']
        with mock.patch.object(self.ledger,'update',side_effect=OSError('synthetic full disk')):
            with self.assertRaises(OSError):self.review(expected=records,operator_confirmed=True)
        self.assertEqual(self.state()['state'],'UNKNOWN')
