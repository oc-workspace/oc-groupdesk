import importlib.util,json,os,subprocess,sys,tempfile,time,unittest,uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch,Mock
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'integration/macos-robot/runtime/limits'),str(ROOT/'integration/chatlog-reader')]
import account_session as session
from native_reader import NativeEngine
from native_control import control
from chatlog_reader.engine import Engine

def result(stdout='',returncode=0):return SimpleNamespace(stdout=stdout,returncode=returncode)
class MetadataTests(unittest.TestCase):
 def setUp(self):
  self.cfg={'bot_id':str(uuid.uuid4()),'data_root':'/synthetic/source','account':'robot_account','groups':[{'chat_id':1,'name':'Synthetic','native_id':'g@chatroom'}]}
 def runner(self,accounts=('robot_account',),pid=81,uid=None):
  uid=os.getuid() if uid is None else uid
  def run(command,**kwargs):
   if command[1]=='-axo':return result(f'{pid} {uid} /Applications/WeChat.app/Contents/MacOS/WeChat\n')
   if command[0]=='/bin/ps':return result('synthetic process start')
   return result(''.join('n/synthetic/source/'+a+'/db_storage/message/message_0.db\n' for a in accounts))
  return run
 def test_original_account_is_recognized_without_db_or_memory_access(self):
  with patch('builtins.open',side_effect=AssertionError('opened file')):
   state=session.inspect(self.cfg,run=self.runner())
  self.assertEqual(state,{'state':'original_account','pid':81,'started':'synthetic process start'})
 def test_daily_account_is_rejected_without_opening_its_files(self):
  with patch('builtins.open',side_effect=AssertionError('opened other account')):
   state=session.inspect(self.cfg,run=self.runner(('daily_account',)))
  self.assertEqual(state,{'state':'other_account'});self.assertNotIn('daily_account',json.dumps(state))
 def test_multiple_accounts_and_other_os_users_are_not_selected(self):
  self.assertEqual(session.inspect(self.cfg,run=self.runner(('daily_account','robot_account')))['state'],'multiple_accounts')
  self.assertEqual(session.inspect(self.cfg,run=self.runner(uid=os.getuid()+1))['state'],'login_required')
 def test_unknown_or_unavailable_process_metadata_fails_closed(self):
  self.assertEqual(session.inspect(self.cfg,run=lambda *a,**k:result('',1))['state'],'account_unconfirmed')
  self.assertEqual(session.inspect(self.cfg,run=lambda *a,**k:(_ for _ in ()).throw(subprocess.TimeoutExpired('lsof',8)))['state'],'account_unconfirmed')
 def test_two_wechat_instances_are_not_guessed(self):
  run=lambda *a,**k:result(f'81 {os.getuid()} /Applications/WeChat.app/Contents/MacOS/WeChat\n82 {os.getuid()} /Applications/Weixin.app/Contents/MacOS/Weixin\n')
  self.assertEqual(session.inspect(self.cfg,run=run)['state'],'multiple_wechat')
 def test_stale_or_different_binding_lease_is_not_authorization(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);value={'binding':session.binding(self.cfg),'checked_at':100,'ready':True,'pid':81,'started':'S'}
   session.atomic(root/'account-session.json',value)
   self.assertFalse(session.lease(root,self.cfg,now=120)['ready'])
   self.assertFalse(session.lease(root,{**self.cfg,'account':'different'},now=101)['ready'])
   self.assertFalse(session.lease(root,self.cfg,now=90)['ready'])

class ReaderSwitchTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.robot=self.root/'robot';self.robot.mkdir();(self.robot/'reader/secrets').mkdir(parents=True)
  self.cfg={'bot_id':str(uuid.uuid4()),'data_root':str(self.root/'wechat'),'account':'robot_account','account_fingerprint':'a'*64,'groups':[{'chat_id':1,'name':'Synthetic group','native_id':'g@chatroom'}]}
  session.atomic(self.robot/'native.json',self.cfg);session.atomic(self.robot/'run-intent.json',{'enabled':True})
  self.engine=NativeEngine({'account':self.cfg['account'],'groups':self.cfg['groups']},directory=self.robot,source=self.cfg['data_root'],state=self.root/'state',secrets=self.robot/'reader/secrets')
  self.component=Mock();self.engine.component=self.component;self.engine.desktop_status=Mock(return_value=None);self.engine.model_status=Mock(return_value=True)
  self.current={'state':'original_account','pid':81,'started':'start-1'}
  self.inspector=patch.object(session,'inspect',side_effect=lambda cfg:dict(self.current));self.inspector.start();self.addCleanup(self.inspector.stop)
  self.engine.identity=(81,'start-1');self.engine.observed_since=-10
  self.before=(self.robot/'native.json').read_bytes()
 def success(self):
  self.engine.key=b'x'*32;self.engine.last_success=time.time();self.engine.last_error=None;self.engine.cached_counts={'1':1};self.engine.cached_watermarks={1:1}
 def ready(self):
  with patch.object(Engine,'sync',side_effect=self.success):self.engine.sync()
  self.assertTrue(session.lease(self.robot,self.cfg)['ready'])
 def test_other_account_prevents_every_sync_and_cached_archive_read(self):
  self.current={'state':'other_account'}
  with patch.object(Engine,'sync',side_effect=AssertionError('read while daily account')),patch.object(self.engine.store,'page',side_effect=AssertionError('served cached body')):
   self.engine.sync();self.assertFalse(self.engine.status()['ok'])
   for request in [lambda:self.engine.page(1,0,10),lambda:self.engine.tail(1),lambda:self.engine.summary_stats(1,1,2),lambda:self.engine.quote_target(1,'1')]:
    with self.assertRaises(RuntimeError):request()
  self.assertEqual((self.robot/'native.json').read_bytes(),self.before)
 def test_authenticated_history_and_stream_endpoints_are_blocked_while_other_account(self):
  import threading,urllib.request,urllib.error
  from http.server import ThreadingHTTPServer
  from chatlog_reader.server import Handler
  self.current={'state':'other_account'}
  server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True;server.engine=self.engine;server.token='synthetic-reader-token'
  thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
  try:
   with patch.object(Engine,'sync',side_effect=AssertionError('database read during daily login')),patch.object(self.engine.store,'page',side_effect=AssertionError('archive exposed')):
    for route in ['/v1/status','/v1/stream?chat=1&after=0&limit=10','/v1/stream?chat=1&after=tail&limit=1','/v1/history?chat=1&after=0&limit=10&start=1&end=2','/v1/history/stats?chat=1&start=1&end=2','/v1/reference?chat=1&server_id=1']:
     req=urllib.request.Request('http://127.0.0.1:'+str(server.server_port)+route,headers={'Authorization':'Bearer synthetic-reader-token'})
     with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(req,timeout=5)
     self.assertEqual(error.exception.code,503,route)
  finally:server.shutdown();server.server_close();thread.join()
 def test_switch_clears_key_stops_model_and_recovery_retains_configuration(self):
  self.ready();first=session.lease(self.robot,self.cfg)['generation'];self.component.reset_mock()
  self.current={'state':'other_account'};self.engine.monitor_tick(Mock())
  self.assertIsNone(self.engine.key);self.assertFalse(session.lease(self.robot,self.cfg)['ready']);self.component.assert_called_once_with(False)
  self.current={'state':'original_account','pid':81,'started':'start-1'};self.engine.identity=(81,'start-1');self.engine.observed_since=-10
  self.ready();second=session.lease(self.robot,self.cfg)['generation'];self.assertNotEqual(first,second)
  self.assertEqual((self.robot/'native.json').read_bytes(),self.before);self.assertIn(unittest.mock.call(True),self.component.call_args_list)
 def test_new_process_for_same_account_is_rebound_without_rewriting_config(self):
  self.ready();self.current={'state':'original_account','pid':93,'started':'start-2'}
  self.engine.monitor_tick(Mock());self.assertFalse(session.lease(self.robot,self.cfg)['ready'])
  self.engine.observed_since=-10;self.ready()
  self.assertEqual(session.lease(self.robot,self.cfg)['pid'],93);self.assertEqual((self.robot/'native.json').read_bytes(),self.before)
 def test_cached_key_failure_requests_user_action_and_does_not_scan_other_accounts(self):
  with patch.object(Engine,'load_key',side_effect=RuntimeError('key_invalid')),patch.object(Engine,'refresh_contacts',side_effect=AssertionError('read after invalid key')):
   self.engine.sync()
  value=session.lease(self.robot,self.cfg);self.assertEqual(value['reason'],'reading_setup_required');self.assertFalse(value['ready']);self.assertNotIn(unittest.mock.call(True),self.component.call_args_list)
 def test_idle_failed_key_does_not_trigger_repeated_database_scans(self):
  wake=Mock()
  self.engine.monitor_tick(wake);self.assertEqual(wake.call_count,1)
  self.engine.pause('reading_setup_required')
  for _ in range(6):self.engine.monitor_tick(wake)
  self.assertEqual(wake.call_count,1)
  (self.robot/'reader/secrets/wechat-key.enc').write_text('synthetic replacement');self.engine.monitor_tick(wake);self.assertEqual(wake.call_count,2)
 def test_explicit_component_stop_cannot_auto_resume(self):
  session.atomic(self.robot/'run-intent.json',{'enabled':False})
  with patch.object(Engine,'sync',side_effect=AssertionError('restart after user stop')):
   self.engine.sync()
  self.assertFalse(session.lease(self.robot,self.cfg)['ready']);self.assertNotIn(unittest.mock.call(True),self.component.call_args_list)
 def test_missing_system_permission_prompts_without_reading_or_requesting_it(self):
  self.engine.desktop_status.return_value='system_permission_required'
  with patch.object(Engine,'sync',side_effect=AssertionError('read before permission')):self.engine.sync()
  self.assertEqual(session.lease(self.robot,self.cfg)['reason'],'system_permission_required')
 def test_unlock_rechecks_and_recovers_without_changing_saved_controls(self):
  self.ready();self.engine.desktop_status.return_value='desktop_locked';self.engine.monitor_tick(Mock())
  self.assertFalse(session.lease(self.robot,self.cfg)['ready'])
  self.engine.desktop_status.return_value=None;self.engine.observed_since=-10;self.ready()
  self.assertEqual((self.robot/'native.json').read_bytes(),self.before)
 def test_uncertain_draft_blocks_recovery_until_explicit_user_review(self):
  session.atomic(self.robot/'sender-attention.json',{'reason':'draft_review_required','at':time.time()})
  with patch.object(Engine,'sync',side_effect=AssertionError('read before draft review')):self.engine.sync()
  self.assertEqual(session.lease(self.robot,self.cfg)['reason'],'draft_review_required')
  (self.robot/'sender-attention.json').unlink();self.engine.observed_since=-10;self.ready()
 def test_old_session_reply_is_rejected_before_any_ui_operation(self):
  import native_transport
  sender=native_transport.NativeSender(self.robot)
  with patch.object(sender,'account_session',return_value={'ready':True,'generation':'new-session'}),patch.object(sender,'status',side_effect=AssertionError('old callback reached UI')):
   receipt=sender.send_text(1,'old reply','old-reply-id',expected_generation='old-session')
  self.assertEqual(receipt.delivery_status,'failed')
 def test_failed_model_restart_is_not_reported_as_connected(self):
  self.engine.model_status.return_value=False
  with patch.object(Engine,'sync',side_effect=self.success):self.engine.sync()
  self.assertFalse(session.lease(self.robot,self.cfg)['ready']);self.assertEqual(session.lease(self.robot,self.cfg)['reason'],'component_restart_required')
 def test_mixed_reader_account_configuration_is_rejected(self):
  with self.assertRaisesRegex(ValueError,'native_reader_binding_mismatch'):
   NativeEngine({'account':'daily_account','groups':self.cfg['groups']},directory=self.robot,source=self.cfg['data_root'],state=self.root/'wrong-state',secrets=self.robot/'reader/secrets')
 def test_send_confirmation_detects_account_change_even_with_ready_lease(self):
  self.ready();self.assertTrue(session.confirmed(self.robot,self.cfg))
  self.current={'state':'other_account'};self.assertFalse(session.confirmed(self.robot,self.cfg))

class QueueGateTests(unittest.TestCase):
 def bridge(self):
  self.session={'ready':False,'generation':'g1'}
  return SimpleNamespace(agent=SimpleNamespace(account_session=lambda:dict(self.session),config={'groups':[{'chat_id':1}]},reset_live_cursors=Mock()),policy=SimpleNamespace(halt=Mock()))
 def test_account_pause_cancels_accepted_old_work_without_editing_saved_controls(self):
  b=self.bridge();saved={'enabled':True,'send_enabled':True}
  self.assertFalse(control(b,saved)['enabled']);b.policy.halt.assert_called_once();b.agent.reset_live_cursors.assert_not_called();self.assertTrue(saved['enabled'])
 def test_original_return_starts_at_tail_once_and_preserves_manual_pause(self):
  b=self.bridge();self.session={'ready':True,'generation':'g2'}
  manual={'enabled':False,'send_enabled':False};self.assertEqual(control(b,manual),manual);b.agent.reset_live_cursors.assert_not_called()
  active={'enabled':True,'send_enabled':True};self.assertEqual(control(b,active),active);b.agent.reset_live_cursors.assert_called_once_with([1])
  self.assertEqual(control(b,active),active);b.agent.reset_live_cursors.assert_called_once()
if __name__=='__main__':unittest.main()
