#!/usr/bin/env python3
"""Synthetic Mac native onboarding HTTP/UI/backup test. Never probes, launches or sends in real WeChat."""
import argparse,hashlib,importlib.util,json,os,secrets,socket,subprocess,sys,time,urllib.request,urllib.error,uuid
from pathlib import Path
os.umask(0o077)
p=argparse.ArgumentParser();p.add_argument('--app',required=True);p.add_argument('--lab',required=True);p.add_argument('--output',required=True);a=p.parse_args()
app=Path(a.app).resolve();bundle=app/'Contents/Resources/bundle';lab=Path(a.lab).resolve()
sys.path.insert(0,str(bundle/'integration/macos-robot/runtime/limits'))
assert not lab.exists() and Path(sys.executable).resolve().is_relative_to(bundle/'runtime/python')
lab.mkdir(mode=0o700);home=lab/'synthetic-home';home.mkdir();roots=[]
def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
s=load('gd_setup_fixture',bundle/'distribution/macos-setup.py');s.c.HOME=home;s.m.register_native_instance=lambda root:s.c.register_instance(root,bundle)
driver=lab/'native-fixture.py'
driver.write_text("""
import importlib.util,json,os,sys
from pathlib import Path
bundle=Path(os.environ['GD_SYNTHETIC_BUNDLE']);lab=Path(os.environ['GD_SYNTHETIC_LAB'])
assert sys.argv[1] in ['prepare','configure'],'No real WeChat operations allowed in this fixture'
assert Path(sys.argv[sys.argv.index('--instance')+1]).resolve().is_relative_to(lab)
spec=importlib.util.spec_from_file_location('native_fixture',bundle/'integration/macos-robot/installer.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
original=m.subprocess.run
def run(command,*args,**kwargs):
 if command[0]=='/usr/bin/osascript':
  return type('SyntheticConfirmation',(),{'returncode':0})()
 return original(command,*args,**kwargs)
m.subprocess.run=run
m.main()
""")
fixture=lab/'fixture.mjs'
fixture.write_text("""
import cp from 'node:child_process';
import {syncBuiltinESMExports} from 'node:module';
import path from 'node:path';
const original=cp.spawn;
cp.spawn=function(command,args,options){
 if(args?.[2]===path.join(process.env.GD_SYNTHETIC_BUNDLE,'integration/macos-robot/installer.py')){
  args=[...args];args[2]=process.env.GD_SYNTHETIC_DRIVER;
 }
 return original(command,args,options);
};
syncBuiltinESMExports();
""")
original_env=s.m.Instance.node_env
def node_env(i):
 e=original_env(i);e.update(NODE_OPTIONS='--import='+str(fixture),GD_SYNTHETIC_BUNDLE=str(bundle),GD_SYNTHETIC_LAB=str(lab),GD_SYNTHETIC_DRIVER=str(driver));return e
s.m.Instance.node_env=node_env
pw=lab/'password';pw.write_text(secrets.token_urlsafe(32));pw.chmod(0o600)
key=lab/'backup-password';key.write_text(secrets.token_urlsafe(40));key.chmod(0o600)
def port():
 with socket.socket() as sock:sock.bind(('127.0.0.1',0));return sock.getsockname()[1]
def args(root,n,extra=''):
 return argparse.Namespace(target=str(root),node_bin=None,postgres_bin=None,admin='admin',admin_password_file=str(pw),project='gd-robot-test',port=n,pg_port=0,origin=None,isolated=True,workers=False,output=str(extra),source=str(extra),passphrase_file=str(key),confirm_empty_target=True)
lease_stop=None
checks={};report={'status':'running','checks':checks,'synthetic_only':True,'physical_confirmation_mocked':True,'real_wechat_read_or_send':False}
def request(path,method='GET',body=None,user=None,bot=None,n=None):
 headers={}
 if body is not None:headers['Content-Type']='application/json'
 if user:headers.update(Cookie=user['cookie'],**{'X-CSRF-Token':user['csrf']})
 if bot:headers['X-GroupDesk-Bot']=bot
 req=urllib.request.Request(f'http://localhost:{n or number}/api'+path,method=method,headers=headers,data=json.dumps(body).encode() if body is not None else None)
 try:
  with urllib.request.urlopen(req,timeout=70) as r:return r.status,json.loads(r.read()),r.headers
 except urllib.error.HTTPError as e:return e.code,json.loads(e.read()),e.headers
def ok(path,method='GET',body=None,user=None,bot=None,n=None,status=200):
 code,data,headers=request(path,method,body,user,bot,n);assert code==status,(path,code,data);return data,headers
def flow(bot,user):
 return ok('/bots/'+bot+'/onboarding',user=user)[0]
def action(bot,name,user,**extra):
 return request('/bots/'+bot+'/native-setup','POST',dict(action=name,confirmed=True,**extra),user)
def wait(bot,user):
 end=time.monotonic()+100
 while time.monotonic()<end:
  state=ok('/bots/'+bot+'/native-setup',user=user)[0]
  if state.get('job',{}).get('status')!='working':return state
  time.sleep(.6)
 raise AssertionError('Native task timeout')
def q(value):return "'"+str(value).replace("'","''")+"'"
try:
 root=lab/'primary';roots.append(root);number=port();s.m.initialize(args(root,number));s.m.up(args(root,number));i=s.m.Instance(root)
 data,h=ok('/auth/login','POST',{'username':'admin','password':pw.read_text()})
 admin={'id':data['id'],'cookie':h.get('Set-Cookie').split(';')[0],'csrf':data['csrf']}
 otherid=str(uuid.uuid4());session=secrets.token_urlsafe(40);csrf=secrets.token_urlsafe(24)
 i.sql('groupdesk',"INSERT INTO admins(id,username,password_hash,role,github_id,github_login,permissions) VALUES("+q(otherid)+",'synthetic_other','!github-only','user','synthetic_other','synthetic_other','{\"bots.create\":true,\"bots.manage\":true,\"groups.manage\":true,\"models.manage\":true}')")
 i.sql('groupdesk',"INSERT INTO sessions VALUES("+q(hashlib.sha256(session.encode()).hexdigest())+","+q(otherid)+","+q(csrf)+",now()+interval '1 hour')")
 other={'id':otherid,'cookie':'groupdesk_session='+session,'csrf':csrf}
 sys.path.insert(0,str(bundle/'runtime/robot/site-packages'))
 from playwright.sync_api import sync_playwright
 with sync_playwright() as pp:
  browser=pp.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True,args=['--no-first-run','--disable-background-networking'])
  for identity,is_admin in [(admin,True),(other,False)]:
   context=browser.new_context(viewport={'width':1280,'height':900});name,value=identity['cookie'].split('=',1)
   context.add_cookies([{'name':name,'value':value,'url':f'http://localhost:{number}'}]);page=context.new_page();overview=[]
   page.on('request',lambda req:overview.append(req.url) if '/api/overview' in req.url else None)
   page.goto(f'http://localhost:{number}');page.get_by_role('heading',name='机器人管理',exact=True).wait_for()
   assert page.locator('#workspace-sidebar').is_visible()
   assert (chr(92)+'n') not in page.locator('main').inner_text()
   assert page.get_by_role('button',name='添加机器人',exact=True).is_enabled()
   page.get_by_role('button',name='开始接入机器人',exact=True).click()
   page.get_by_role('dialog',name='添加机器人',exact=True).wait_for()
   page.get_by_role('button',name='取消',exact=True).click()
   assert page.get_by_role('heading',name='用户管理',exact=True).count()==0
   page.get_by_role('button',name='模型与用量',exact=True).click();page.get_by_role('button',name='API Key 管理',exact=True).click()
   page.get_by_role('heading',name='API Key 管理',exact=True).wait_for()
   page.get_by_role('button',name='内容与人设',exact=True).click();page.get_by_role('button',name='资源共享',exact=True).click()
   page.get_by_role('heading',name='资源共享',exact=True).wait_for()
   if is_admin:
    page.get_by_role('button',name='管理与设置',exact=True).click();page.get_by_role('button',name='用户管理',exact=True).click()
    page.get_by_role('heading',name='用户管理',exact=True).wait_for()
   else:
    assert page.get_by_role('button',name='用户管理',exact=True).count()==0
   assert page.get_by_role('button',name='群管理',exact=True).count()==0
   page.get_by_role('button',name='机器人管理',exact=True).click();page.reload()
   page.get_by_role('heading',name='机器人管理',exact=True).wait_for()
   if is_admin:page.screenshot(path=str(lab/'empty-workspace-desktop.png'),full_page=True)
   page.set_viewport_size({'width':390,'height':844})
   page.get_by_role('button',name='打开全站菜单',exact=True).click()
   assert page.get_by_role('dialog',name='全站菜单',exact=True).is_visible()
   page.get_by_role('button',name='API Key 管理',exact=True).click()
   page.get_by_role('heading',name='API Key 管理',exact=True).wait_for()
   assert not page.get_by_role('dialog',name='全站菜单',exact=True).count()
   page.locator('#workspace-sidebar').wait_for(state='hidden')
   if is_admin:page.screenshot(path=str(lab/'empty-workspace-mobile.png'),full_page=True)
   assert not overview,overview
   context.close()
  browser.close()
 checks['empty_admin_and_user_workspace_desktop_mobile_navigation_without_scoped_requests']=True
 bot=ok('/bots','POST',{'name':'Synthetic native robot','wechat_id':'synthetic_native','notes':''},admin,status=201)[0]['id']
 otherbot=ok('/bots','POST',{'name':'Synthetic other robot','wechat_id':'synthetic_other_robot','notes':''},other,status=201)[0]['id']
 for b,u in [(bot,admin),(otherbot,other)]:
  f=flow(b,u);ok('/bots/'+b+'/onboarding/deployment','PUT',{'revision':f['revision'],'deployment_mode':'self_hosted','device_kind':'computer'},u)
 assert request('/bots/'+bot+'/native-setup',user=other)[0]==404
 assert action(otherbot,'prepare',admin,license_accepted=True)[0]==403
 assert action(bot,'prepare',admin)[0]==400
 assert action(bot,'probe',admin)[0]==409
 checks['owner_only_and_license_reading_gates']=True
 from concurrent.futures import ThreadPoolExecutor
 with ThreadPoolExecutor(max_workers=2) as executor:
  parallel=list(executor.map(lambda _:action(bot,'prepare',admin,license_accepted=True)[0],range(2)))
 assert sorted(parallel)==[202,409],parallel
 checks['concurrent_prepare_cannot_replace_runtime_binding']=True
 state=wait(bot,admin);assert state['job']['status']=='completed' and state['prepared'],state
 private=root/'robots'/bot
 assert (private/'maibot/config/bot_config.toml').is_file() and (private/'reader/secrets/vault-private.pem').stat().st_mode&0o777==0o600
 assert (private/'connection.json').stat().st_mode&0o777==0o600
 f=flow(bot,admin);assert f['environment_prepared'] and f['device_paired'] and not f['runtime_ready'] and not f['can_activate'] and not f['models_ready']
 checks['real_bundled_prepare_private_config_and_pairing_without_false_online']=True
 assert action(bot,'probe',admin)[0]==409
 for name in ['confirm-account','authorize-reader']:
  f=flow(bot,admin);ok('/bots/'+bot+'/onboarding/'+name,'POST',{'revision':f['revision'],'wechat_id':f['wechat_id'],'confirmed':True},admin)
 native=json.loads((private/'native.json').read_text());native.update(account='synthetic_account',data_root=str(lab/'synthetic-wechat'),wechat_pid=999999,wechat_started='synthetic',account_fingerprint=hashlib.sha256(b'synthetic-account').hexdigest())
 (private/'native.json').write_text(json.dumps(native))
 catalog={'generated_at':time.time(),'groups':[{'native_id':'synthetic-group@chatroom','name':'Synthetic native group'}]}
 (private/'group-directory.json').write_text(json.dumps(catalog))
 assert action(bot,'connect',admin,native_ids=['unknown@chatroom'])[0]==400
 assert action(bot,'connect',admin,native_ids=['synthetic-group@chatroom'])[0]==202
 state=wait(bot,admin);assert state['job']['status']=='completed' and state['job']['result']['status']=='configured',state
 assert (private/'configuration.json').is_file()
 groups=ok('/overview',user=admin,bot=bot)[0]['groups'];assert len(groups)==1 and groups[0]['name']=='Synthetic native group' and not groups[0]['enabled'],groups
 settings=json.loads((private/'connection.json').read_text());assert len(settings['groups'])==1
 assert not flow(bot,admin)['runtime_ready'] and not flow(bot,admin)['can_activate']
 checks['allowlisted_group_configuration_and_disabled_defaults']=True
 assert ok('/bots/'+bot+'/onboarding/installation-log',user=admin)[0]['summary']['report_count']>=2
 checks['installation_reports_persisted']=True
 connection=json.loads((private/'connection.json').read_text())
 def heartbeat(session_value):
  origin=f'http://localhost:{number}'
  headers={'Authorization':'Bearer '+connection['token'],'Content-Type':'application/json'}
  with urllib.request.urlopen(urllib.request.Request(origin+'/api/runtime/bot-state',headers=headers),timeout=10) as response:runtime=json.loads(response.read())
  payload={'contract':1,'bot_id':bot,'instance_id':connection['runtime_instance_id'],'account_fingerprint':native['account_fingerprint'],'revision':runtime['revision'],'cutover_generation':runtime['activation_generation'],'wechat_connected':session_value['state']=='ready','reader_connected':session_value['state']=='ready','maibot_connected':session_value['state']=='ready','sender_queue_depth':0,'active_turns':0,'send_inflight':False,'stopped':True,'local_ready':True,'account_session':session_value}
  req=urllib.request.Request(origin+'/api/runtime/bot-heartbeat',method='POST',headers=headers,data=json.dumps(payload).encode())
  try:
   with urllib.request.urlopen(req,timeout=10) as response:return response.status
  except urllib.error.HTTPError as e:return e.code
 assert heartbeat({'state':'paused','reason':'other_account'})==200
 assert heartbeat({'state':'paused','reason':'private-account-identifier'})==400
 assert flow(bot,admin)['state']=='paused'
 checks['heartbeat_reports_automatic_pause_without_changing_manual_state']=True
 import threading
 from account_session import atomic,binding
 lease={'contract':1,'binding':binding(json.loads((private/'native.json').read_text())),'state':'paused','reason':'other_account','ready':False,'generation':uuid.uuid4().hex}
 lease_stop=threading.Event()
 def refresh_lease():
  while not lease_stop.is_set():atomic(private/'account-session.json',{**lease,'checked_at':time.time()});lease_stop.wait(.5)
 lease_thread=threading.Thread(target=refresh_lease,daemon=True);lease_thread.start()
 sys.path.insert(0,str(bundle/'runtime/robot/site-packages'))
 from playwright.sync_api import sync_playwright
 with sync_playwright() as pp:
  browser=pp.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True,args=['--no-first-run','--disable-background-networking'])
  context=browser.new_context(viewport={'width':1280,'height':1000})
  name,value=admin['cookie'].split('=',1);context.add_cookies([{'name':name,'value':value,'url':f'http://localhost:{number}'}])
  page=context.new_page();page.goto(f'http://localhost:{number}');page.get_by_role('button',name='机器人管理',exact=True).click()
  page.locator('.bot-card').filter(has_text='Synthetic native robot').get_by_role('button',name='继续接入',exact=True).click()
  page.get_by_role('region',name='本机机器人自动安装').wait_for()
  page.get_by_role('region',name='本机机器人自动安装').get_by_text('已切换到其他微信账号',exact=False).wait_for()
  page.screenshot(path=str(lab/'native-account-paused.png'),full_page=True)
  assert heartbeat({'state':'ready','reason':'connected'})==200
  lease.update(state='ready',reason='connected',ready=True);atomic(private/'account-session.json',{**lease,'checked_at':time.time()})
  page.get_by_role('button',name='刷新本机状态',exact=True).click()
  page.get_by_text('后台仍是人工暂停或尚未启用',exact=False).wait_for()
  checks['ui_explains_switch_pause_and_preserves_manual_pause_on_return']=True
  page.get_by_role('button',name='启动组件并检查连接',exact=True).click()
  dialog=page.get_by_role('dialog',name='确认本机机器人操作');dialog.wait_for();assert dialog.get_by_role('button',name='确认并继续').is_disabled()
  page.screenshot(path=str(lab/'native-onboarding.png'),full_page=True)
  dialog.get_by_role('button',name='返回',exact=True).click()
  page.reload();page.get_by_role('region',name='本机机器人自动安装').wait_for()
  checks['ui_task_refresh_persistence_and_explicit_start_confirmation']=True
  browser.close()
 lease_stop.set();lease_thread.join()
 (root/'data/files/synthetic-material.txt').write_text('synthetic original')
 (private/'synthetic-retained-marker').write_text('synthetic robot backup')
 (root/'native-robot-recovery').mkdir();(root/'native-robot-recovery/synthetic-old-recovery').write_text('synthetic recovery')
 backup=lab/'synthetic-backup.gpg';s.m.backup(args(root,number,backup))
 verify=json.loads(Path(str(backup)+'.verification.json').read_text());assert verify['manifest_verified'] and verify['decryption_verified']
 restored=lab/'restored';roots.append(restored);n2=port();s.m.initialize(args(restored,n2));s.m.restore(args(restored,n2,backup))
 assert (restored/'native-robot-recovery/active'/bot/'synthetic-retained-marker').read_text()=='synthetic robot backup'
 assert (restored/'native-robot-recovery/previous/synthetic-old-recovery').is_file()
 assert not (restored/'robots').exists() and not (restored/'data/files/native-robot-recovery').exists()
 assert (restored/'data/files/synthetic-material.txt').read_text()=='synthetic original'
 validation=json.loads((restored/'restore-validation.json').read_text());assert validation['status']=='passed' and validation['restored_databases']==3
 checks['encrypted_three_database_backup_and_native_private_recovery']=True
 report['restore_validation']=validation
 outside=lab/'unrelated';outside.mkdir();(outside/'keep').write_text('keep')
 for target in roots:
  plan=s.c.preview(target);result=s.c.execute(target,None,'delete',plan['plan_hash'],'删除本机资料');assert not target.exists()
 assert backup.exists() and (outside/'keep').read_text()=='keep'
 checks['uninstall_removes_only_own_robot_data_and_keeps_external_backup']=True
 report['status']='passed'
finally:
 if lease_stop:lease_stop.set()
 for target in roots:
  if (target/'instance.json').is_file():
   try:s.m.down(args(target,0))
   except Exception:pass
 Path(a.output).write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report,ensure_ascii=False))
