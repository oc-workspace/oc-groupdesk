import importlib.util,os,sys,tempfile,threading,time,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sp=importlib.util.spec_from_file_location('macos_watch',ROOT/'integration/chatlog-reader/chatlog_reader/macos_watch.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
@unittest.skipUnless(sys.platform=='darwin','macOS vnode notifications')
class MacVnodeTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.source=self.root/'source';self.secrets=self.root/'secrets'
  for path in [self.source/'message',self.source/'contact',self.secrets]:path.mkdir(parents=True)
  self.w=m.FileChanges(self.source,self.secrets)
 def tearDown(self):self.w.close();self.tmp.cleanup()
 def test_idle_does_not_trigger_a_database_scan(self):
  self.assertEqual(self.w.wait(.05),'retry');self.assertIsNone(self.w.snapshot()['periodic_scan_seconds']);self.assertEqual(self.w.snapshot()['syncs'],0)
 def test_wal_writes_wake_after_initial_creation_and_later_append(self):
  path=self.source/'message/message_0.db-wal';path.write_bytes(b'synthetic');self.assertEqual(self.w.wait(1),'event');self.w.refresh();self.w.drain()
  with path.open('ab') as f:f.write(b'transaction')
  self.assertEqual(self.w.wait(1),'event')
 def test_graceful_wake_unblocks_idle_listener(self):
  results=[];t=threading.Thread(target=lambda:results.append(self.w.wait()));t.start();time.sleep(.03);self.w.wake();t.join(1);self.assertFalse(t.is_alive());self.assertEqual(results,['wake'])
 def test_missing_required_directory_is_not_healthy(self):
  self.w._update(running=True);self.assertTrue(self.w.tracking());(self.source/'contact').rmdir();self.w.refresh();self.assertFalse(self.w.tracking())
if __name__=='__main__':unittest.main()
