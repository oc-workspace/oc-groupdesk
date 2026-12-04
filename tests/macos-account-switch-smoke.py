#!/usr/bin/env python3
"""Synthetic account-switch lifecycle with real Reader HTTP and MaiBot processes. No real WeChat operations."""
import argparse,importlib.util,json,os,secrets,shutil,socket,subprocess,sys,time,uuid,hashlib,urllib.request,urllib.error
from pathlib import Path
os.umask(0o077)
p=argparse.ArgumentParser();p.add_argument('--app',required=True);p.add_argument('--lab',required=True);p.add_argument('--tests',required=True);p.add_argument('--output',required=True);a=p.parse_args()
app=Path(a.app).resolve();bundle=app/'Contents/Resources/bundle';lab=Path(a.lab).resolve();assert not lab.exists();lab.mkdir(mode=0o700)
assert Path(sys.executable).resolve().is_relative_to(bundle/'runtime/python')
def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
sys.path[:0]=[str(Path(a.tests).resolve()),str(bundle/'runtime/robot/site-packages'),str(bundle/'integration/chatlog-reader'),str(bundle/'integration/macos-robot/runtime/limits')]
from test_engine import EngineTests
fixture=EngineTests();fixture.setUp()
source=lab/'source';shutil.copytree(fixture.root/'source',source);fixture.tmp.cleanup()
driver=lab/'fixture-entry.py'
driver.write_text("""
import importlib.util,json,os,runpy,sqlite3,subprocess,sys
from pathlib import Path
entry=Path(sys.argv[1]);arguments=sys.argv[2:];root=Path(arguments[arguments.index('--directory')+1]);lab=Path(os.environ['GD_ACCOUNT_SWITCH_LAB'])
assert root.resolve().is_relative_to(lab)
bundle=entry.parents[2];sys.path[:0]=[str(bundle/'runtime/robot/site-packages'),str(bundle/'integration/chatlog-reader'),str(bundle/'integration/macos-robot/runtime/limits')]
import account_session
from native_reader import NativeEngine
from chatlog_reader.engine import Engine
def state():return json.loads((lab/'fixture-state.json').read_text())
def inspect(config,**_):
 value=state()
 if value['account']!='robot':return {'state':'other_account'}
 return {'state':'original_account','pid':value['pid'],'started':value['started']}
account_session.inspect=inspect
NativeEngine.desktop_status=lambda self:None if state().get('permission',True) else 'system_permission_required'
def key(self):
 if not state().get('key',True):raise RuntimeError('key_invalid')
 self.key=b'x'*32
Engine.load_key=key
def decrypt(self,path,output):
 assert Path(path).resolve().is_relative_to(source.resolve())
 assert state()['account']=='robot','attempted read during other-account login'
 with (lab/'database-access.jsonl').open('a') as log:log.write(json.dumps({'account':'robot','database':Path(path).name})+'\\n')
 db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True);db.row_factory=sqlite3.Row;return db
source=lab/'source'/'wxid_self_test'/'db_storage'
Engine.decrypt=decrypt
original=subprocess.Popen
def popen(command,*args,**kwargs):
 if isinstance(command,(list,tuple)) and len(command)>3 and str(entry) in list(map(str,command)):
  index=list(map(str,command)).index(str(entry));command=[*command[:index],__file__,str(entry),*command[index+1:]]
 return original(command,*args,**kwargs)
subprocess.Popen=popen
sys.argv=[str(entry),*arguments]
runpy.run_path(str(entry),run_name='__main__')
""")
site=lab/'site';site.mkdir();(site/'instance.json').write_text('{}')
m=load('switch_installer',bundle/'integration/macos-robot/installer.py')
original_run=subprocess.run;original_popen=subprocess.Popen
def run(command,*args,**kwargs):
 if command[0]=='/usr/bin/osascript':raise AssertionError('No native login, permission or reading prompt may occur in this test')
 return original_run(command,*args,**kwargs)
def popen(command,*args,**kwargs):
 entry=str(bundle/'integration/macos-robot/entry.py')
 if isinstance(command,(list,tuple)) and entry in list(map(str,command)):
  index=list(map(str,command)).index(entry);command=[*command[:index],str(driver),entry,*command[index+1:]]
 return original_popen(command,*args,**kwargs)
subprocess.Popen=popen;subprocess.run=run
os.environ['GD_ACCOUNT_SWITCH_LAB']=str(lab)
bot=str(uuid.uuid4());instance=str(uuid.uuid4());actor=str(uuid.uuid4());root=m.target(site,bot)
root.mkdir();m.write(root/'native-installation.json',{'format':1,'bot_id':bot,'instance_id':instance,'status':'preparing'})
m.write(root/'device-consent.json',{'actor_id':actor,'prepared':True,'reading':True,'synthetic':True})
def state(account,pid=81,started='first-start',key=True,permission=True):
 m.write(lab/'fixture-state.json',dict(account=account,pid=pid,started=started,key=key,permission=permission))
state('daily')
checks={};report={'status':'running','synthetic_only':True,'real_wechat_read_or_send':False,'metadata_and_cached_key_fixture':True,'checks':checks}
def wait(condition,description,timeout=70):
 deadline=time.monotonic()+timeout
 while time.monotonic()<deadline:
  if condition():return
  time.sleep(.3)
 raise AssertionError(description)
def session():
 try:return m.read(root/'account-session.json')
 except OSError:return {}
def model():
 file=root/'run/maibot.json'
 return file.is_file() and m.owned_process(root,'maibot',m.read(file)['pid'])
def request(route):
 req=urllib.request.Request('http://127.0.0.1:'+str(cfg['ports']['reader'])+route,headers={'Authorization':'Bearer '+(root/'reader/client/api-token').read_text().strip()})
 try:
  with urllib.request.urlopen(req,timeout=5) as r:return r.status,json.loads(r.read())
 except urllib.error.HTTPError as e:return e.code,json.loads(e.read())
try:
 original_run(['/usr/bin/codesign','--verify','--deep','--strict',str(app)],check=True)
 m.prepare(root,{'bot_id':bot,'instance_id':instance,'actor_id':actor,'name':'Synthetic switch bot','wechat_id':'synthetic_switch','connection':{'contract':1,'bot_id':bot,'wechat_id':'synthetic_switch','runtime_instance_id':instance,'url':'http://127.0.0.1:1','token':'synthetic-private-device-token-placeholder-only','groups':{}}})
 cfg=m.read(root/'native.json');groups=[{'chat_id':1,'name':'Synthetic A','native_id':'native-a@chatroom'},{'chat_id':2,'name':'Synthetic B','native_id':'native-b@chatroom'}]
 cfg.update(account='wxid_self_test',data_root=str(source),wechat_pid=81,wechat_started='first-start',account_fingerprint=hashlib.sha256(b'synthetic-account').hexdigest())
 m.write(root/'native.json',cfg);m.write(root/'group-directory.json',{'generated_at':time.time(),'groups':groups});m.configure(root,{'groups':groups})
 (root/'reader/secrets/wechat-key.enc').write_text('synthetic-not-a-real-key')
 names=['native.json','connection.json','reader/reader.json','bridge/groups.json','process-env.json','maibot/config/bot_config.toml','maibot/config/model_config.toml']
 initial={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names}
 m.start(root,{'reading_authorized':True,'license_accepted':True})
 wait(lambda:session().get('reason')=='other_account','daily account did not pause')
 assert not model() and not (lab/'database-access.jsonl').exists()
 for route in ['/v1/status','/v1/stream?chat=1&after=0&limit=10','/v1/history?chat=1&after=0&limit=10&start=1&end=2']:
  assert request(route)[0]==503
 checks['other_account_no_database_reads_no_model_and_http_blocked']=True
 state('robot')
 wait(lambda:session().get('ready') and model(),'original account did not resume')
 wait(lambda:request('/v1/status')[0]==200,'Reader did not become healthy')
 def websocket_ready():
  try:
   with socket.create_connection(('127.0.0.1',cfg['ports']['ws']),timeout=.3):return True
  except OSError:return False
 wait(websocket_ready,'model WebSocket not ready')
 first_pid=m.read(root/'run/maibot.json')['pid'];first_generation=session()['generation']
 before={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names}
 report['first_boot_normalized_files']=[name for name in names if initial[name]!=before[name]]
 assert request('/v1/stream?chat=1&after=0&limit=10')[0]==200
 checks['original_account_auto_starts_real_model_and_reader']=True
 state('daily');wait(lambda:session().get('reason')=='other_account' and not model(),'model not stopped on switch')
 access=(lab/'database-access.jsonl').read_bytes();time.sleep(3);assert (lab/'database-access.jsonl').read_bytes()==access
 checks['switch_stops_real_model_and_further_database_reads']=True
 state('robot',pid=93,started='second-start')
 wait(lambda:session().get('ready') and model(),'same account with new process failed to recover')
 assert session()['pid']==93 and session()['generation']!=first_generation and m.read(root/'run/maibot.json')['pid']!=first_pid
 assert before=={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names}
 checks['new_wechat_process_auto_recovers_and_preserves_configuration']=True
 state('daily');wait(lambda:not model() and session().get('reason')=='other_account','second pause')
 state('robot',pid=97,started='third-start',key=False)
 wait(lambda:session().get('reason')=='reading_setup_required','expired key did not request user action')
 assert not model();time.sleep(3);assert session().get('reason')=='reading_setup_required'
 checks['invalid_cached_key_requests_user_action_without_extraction']=True
 state('robot',pid=97,started='third-start')
 (root/'reader/secrets/wechat-key.enc').write_text('synthetic-repaired-key-blob')
 wait(lambda:session().get('ready') and model(),'reading repair did not resume')
 state('robot',pid=97,started='third-start',permission=False)
 wait(lambda:session().get('reason')=='system_permission_required' and not model(),'permission loss not surfaced')
 state('robot',pid=97,started='third-start')
 wait(lambda:session().get('ready') and model(),'permission restoration failed')
 checks['permission_loss_pauses_and_restoration_auto_recovers']=True
 m.write(root/'bridge/control.json',{'enabled':False,'send_enabled':False})
 state('daily');wait(lambda:not model(),'manual pause test disconnect')
 state('robot',pid=101,started='fourth-start');wait(lambda:session().get('ready') and model(),'manual paused account reconnect failed')
 assert m.read(root/'bridge/control.json')=={'enabled':False,'send_enabled':False}
 checks['saved_manual_pause_is_not_enabled_by_account_return']=True
 m.stop(root);state('robot',pid=103,started='fifth-start');time.sleep(3);assert not any(m.status(root)['components'].values())
 checks['explicit_component_stop_is_not_auto_restarted']=True
 original_run(['/usr/bin/codesign','--verify','--deep','--strict',str(app)],check=True);checks['signed_app_unchanged']=True
 report['status']='passed'
finally:
 m.stop(root)
 report['test_processes_stopped']=not any(m.status(root)['components'].values())
 Path(a.output).write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report))
