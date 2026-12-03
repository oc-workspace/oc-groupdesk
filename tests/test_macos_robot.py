import importlib.util,json,os,sqlite3,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
def load(name,p):
 s=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
m=load('native_installer',ROOT/'integration/macos-robot/installer.py')
transport=load('native_transport',ROOT/'integration/macos-robot/runtime/limits/native_transport.py')
class NativeIsolation(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name).resolve();self.site=self.base/'site';self.site.mkdir();(self.site/'instance.json').write_text('{}');self.bot=str(uuid.uuid4())
 def tearDown(self):self.tmp.cleanup()
 def test_target_is_uuid_scoped_and_does_not_accept_an_unowned_directory(self):
  target=m.target(self.site,self.bot);self.assertEqual(target,self.site/'robots'/self.bot);target.mkdir();self.assertRaises(m.SetupError,m.target,self.site,self.bot)
 def test_another_robot_marker_is_rejected(self):
  target=m.target(self.site,self.bot);target.mkdir();m.write(target/'native-installation.json',{'bot_id':str(uuid.uuid4())});self.assertRaises(m.SetupError,m.target,self.site,self.bot)
 def test_site_or_robot_symlink_is_rejected(self):
  alias=self.base/'alias';alias.symlink_to(self.site,target_is_directory=True);self.assertRaises(m.SetupError,m.target,alias,self.bot)
  (self.site/'robots').mkdir();outside=self.base/'outside';outside.mkdir();(self.site/'robots'/self.bot).symlink_to(outside);self.assertRaises(m.SetupError,m.target,self.site,self.bot)
 def test_unknown_identifier_never_creates_a_directory(self):
  for bot in ['../../outside','not-a-uuid']:
   self.assertRaises(ValueError,m.target,self.site,bot)
  self.assertFalse((self.base/'outside').exists())
 def test_private_atomic_state_has_no_shared_permissions(self):
  path=self.site/'record.json';m.write(path,{'value':'synthetic'});self.assertEqual(path.stat().st_mode&0o777,0o600);self.assertEqual(m.read(path),{'value':'synthetic'})
 def test_authorization_is_checked_before_chat_reader_import_or_paths(self):
  self.assertRaisesRegex(m.SetupError,'reading_authorization_required',m.probe,self.site,{})
 def test_no_authorization_cannot_start_processes(self):
  with patch.object(m.subprocess,'Popen') as p:self.assertRaises(m.SetupError,m.start,self.site,{});p.assert_not_called()
 def test_unprepared_status_does_not_create_data(self):
  root=self.site/'missing';self.assertFalse(m.status(root)['online']);self.assertFalse(root.exists())
 def test_prepare_resume_retains_custom_configuration(self):
  runtime=self.base/'runtime';(runtime/'bin').mkdir(parents=True);(runtime/'ROBOT-MANIFEST.json').touch();(runtime/'bin/wechat-gui-sender').touch()
  bundle=self.base/'bundle';(bundle/'runtime/python/bin').mkdir(parents=True);(bundle/'runtime/python/bin/python3').touch()
  target=self.site/'robot';target.mkdir();instance=str(uuid.uuid4());m.write(target/'native-installation.json',{'bot_id':self.bot,'instance_id':instance,'status':'prepared'});custom=target/'custom';custom.write_text('keep')
  with patch.object(m,'ROBOT_RUNTIME',runtime),patch.object(m,'BUNDLE',bundle),patch.object(m.platform,'system',return_value='Darwin'),patch.object(m.platform,'machine',return_value='arm64'),patch.object(m,'entry') as entry:
   result=m.prepare(target,{'bot_id':self.bot,'instance_id':instance});self.assertTrue(result['existing_configuration_retained']);entry.assert_not_called()
  self.assertEqual(custom.read_text(),'keep')
 def test_prepare_refuses_a_different_runtime_binding(self):
  target=self.site/'robot';target.mkdir();m.write(target/'native-installation.json',{'bot_id':self.bot,'instance_id':str(uuid.uuid4()),'status':'prepared'})
  runtime=self.base/'runtime';(runtime/'bin').mkdir(parents=True);(runtime/'ROBOT-MANIFEST.json').touch();(runtime/'bin/wechat-gui-sender').touch();bundle=self.base/'bundle';(bundle/'runtime/python/bin').mkdir(parents=True);(bundle/'runtime/python/bin/python3').touch()
  with patch.object(m,'ROBOT_RUNTIME',runtime),patch.object(m,'BUNDLE',bundle),patch.object(m.platform,'system',return_value='Darwin'),patch.object(m.platform,'machine',return_value='arm64'):
   self.assertRaises(m.SetupError,m.prepare,target,{'bot_id':self.bot,'instance_id':str(uuid.uuid4())})
 def test_entry_protects_signed_resources_in_spawned_python_workers(self):
  import subprocess,sys
  script="""
import os,sys,types,subprocess,runpy
from pathlib import Path
entry,base=sys.argv[1:];base=Path(base);module=base/'worker_module.py';module.write_text('value=1')
def main(args):
 assert os.environ.get('PYTHONDONTWRITEBYTECODE')=='1'
 child="import importlib.util,sys; s=importlib.util.spec_from_file_location('worker_module',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)"
 subprocess.run([sys.executable,'-c',child,str(module)],check=True)
 assert not (base/'__pycache__').exists(),'child worker modified signed resources'
 return 0
for name in ['src','src.cli','src.cli.tool']:sys.modules[name]=types.ModuleType(name)
sys.modules['src.cli.tool'].main=main
sys.argv=[entry,'init','--directory',str(base/'robot')]
runpy.run_path(entry,run_name='__main__')
"""
  env=os.environ.copy();env.pop('PYTHONDONTWRITEBYTECODE',None)
  subprocess.run([sys.executable,'-I','-B','-c',script,str(ROOT/'integration/macos-robot/entry.py'),str(self.base)],env=env,check=True,capture_output=True)
 def sender(self):
  path=self.site/'sender';path.mkdir();m.write(path/'native.json',{'bot_id':self.bot,'groups':[{'name':'Synthetic group','chat_id':1}],'data_root':str(self.site/'wechat'),'account':'synthetic_account'})
  return transport.NativeSender(path)
 def test_duplicate_send_is_not_executed_twice(self):
  sender=self.sender()
  with patch.object(sender,'status') as status:
   one=sender.send_text(1,'synthetic text','same-id',mentions=('Member',));two=sender.send_text(1,'synthetic text','same-id',mentions=('Member',))
  self.assertEqual(one.seq,two.seq);self.assertEqual(one.delivery_status,'failed');status.assert_not_called()
 def test_reusing_id_for_different_content_is_rejected(self):
  sender=self.sender();sender.send_text(1,'first','same-id',mentions=('Member',));self.assertRaises(ValueError,sender.send_text,1,'second','same-id',mentions=('Member',))
 def test_group_and_length_are_checked_before_ui_actions(self):
  sender=self.sender()
  with patch.object(sender,'status') as status:
   self.assertRaises(ValueError,sender.send_text,2,'text','id')
   self.assertEqual(sender.send_text(1,'x'*201,'long-id').delivery_status,'failed')
   self.assertEqual(sender.send_text(1,'two\nlines','newline-id').delivery_status,'failed')
   status.assert_not_called()
 def test_missing_current_account_evidence_prevents_sending(self):
  sender=self.sender()
  with patch.object(transport.subprocess,'run') as run:self.assertFalse(sender.checked_account());run.assert_not_called()
 def test_stopping_a_stale_pid_does_not_signal_another_program(self):
  root=self.site/'robot';(root/'run').mkdir(parents=True);m.write(root/'run/bridge.json',{'pid':999999})
  with patch.object(m,'owned_process',return_value=False),patch.object(m.os,'killpg') as kill:
   m.stop(root);kill.assert_not_called()
 def test_new_actor_does_not_inherit_another_users_device_read_grant(self):
  root=self.site/'robot';root.mkdir();first=str(uuid.uuid4());second=str(uuid.uuid4());m.write(root/'device-consent.json',{'actor_id':first,'prepared':True,'reading':True})
  payload={'actor_id':second,'actor_label':'Synthetic owner','name':'Synthetic robot'}
  with patch.object(m.subprocess,'run',return_value=type('Result',(),{'returncode':0})()) as dialog:m.device_consent(root,payload)
  self.assertFalse(m.read(root/'device-consent.json')['reading']);self.assertEqual(m.read(root/'device-consent.json')['actor_id'],second);dialog.assert_called_once()
 def test_cancelled_physical_confirmation_does_not_authorize_reading(self):
  root=self.site/'robot';root.mkdir()
  with patch.object(m.subprocess,'run',return_value=type('Result',(),{'returncode':1})()):
   self.assertRaises(m.SetupError,m.device_consent,root,{'actor_id':str(uuid.uuid4()),'name':'Synthetic robot'},True)
  self.assertFalse((root/'device-consent.json').exists())

if __name__=='__main__':unittest.main()
