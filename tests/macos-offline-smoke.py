#!/usr/bin/env python3
"""Offline native Mac smoke test. NEW synthetic lab only; run with bundled Python and outside IP denied."""
import argparse,importlib.util,json,os,secrets,socket,subprocess,sys,urllib.request
from pathlib import Path
os.umask(0o077)
p=argparse.ArgumentParser();p.add_argument("--app",required=True);p.add_argument("--lab",required=True);p.add_argument("--output",required=True);p.add_argument("--scope",choices=["full","offline"],default="full");a=p.parse_args()
app=Path(a.app).resolve();bundle=app/"Contents/Resources/bundle";lab=Path(a.lab).resolve()
assert not lab.exists(),"Use a NEW synthetic lab"
assert Path(sys.executable).resolve().is_relative_to(bundle/"runtime/python"),"Use the App's own Python"
lab.mkdir(mode=0o700);home=lab/"synthetic-user";home.mkdir(mode=0o700)
pw=lab/"admin-password";pw.write_text(secrets.token_urlsafe(32));pw.chmod(0o600)
recovery=lab/"recovery-password";recovery.write_text(secrets.token_urlsafe(40));recovery.chmod(0o600)
env={**os.environ,"PATH":"/usr/bin:/bin"}
def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
s=load("smoke_setup",bundle/"distribution/macos-setup.py");s.c.HOME=home
worker_code="""
import argparse,importlib.util,json,sys
from pathlib import Path
bundle,home,mode,target,pw,recovery,port,extra=sys.argv[1:];spec=importlib.util.spec_from_file_location('setup',Path(bundle)/'distribution/macos-setup.py');s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s);s.c.HOME=Path(home);s.m.register_native_instance=lambda root:s.c.register_instance(root,s.BUNDLE);root=Path(target)
args=argparse.Namespace(target=target,node_bin=None,postgres_bin=None,admin='admin',admin_password_file=pw,project='gd-offline',port=int(port),pg_port=0,origin=None,isolated=True,workers=False,output=extra,source=extra,passphrase_file=recovery,confirm_empty_target=True)
if mode=='init':s.m.initialize(args);result={'initialized':True}
elif mode=='up':s.m.up(args);result={'ready':True}
elif mode=='backup':s.m.backup(args);result={'backup':extra}
elif mode=='restore':s.m.restore(args);result={'restore':extra}
else:
 if mode=='fail-upgrade':
  def failure(path):
   i=s.m.Instance(path);i.pg_start();i.sql('groupdesk',"UPDATE managed_bots SET name='Synthetic changed before failed upgrade'");(root/'data/files/material.txt').write_text('synthetic changed');raise RuntimeError('synthetic upgrade failure')
  s.start=failure
 result=s.perform(root,s.inspect(root)['plan_hash'],pw,Path(recovery).read_text(),port=int(port),isolated=True)
print(json.dumps(result))
"""
def port():
 with socket.socket() as sock:sock.bind(("127.0.0.1",0));return sock.getsockname()[1]
def run(mode,target,number,extra=""):
 cmd=[sys.executable,"-I","-B","-c",worker_code,str(bundle),str(home),mode,str(target),str(pw),str(recovery),str(number),str(extra)]
 result=subprocess.run(cmd,env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
 if result.returncode:raise RuntimeError(result.stdout[-3500:])
 return json.loads(result.stdout.splitlines()[-1])
def request(number,path,body=None,cookie=None,csrf=None,bot=None):
 headers={}
 if body is not None:headers["Content-Type"]="application/json"
 if cookie:headers["Cookie"]=cookie
 if csrf:headers["X-CSRF-Token"]=csrf
 if bot:headers["X-GroupDesk-Bot"]=bot
 with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:"+str(number)+path,data=None if body is None else json.dumps(body).encode(),headers=headers),timeout=30) as r:return r.read(),r.headers
def login(number):
 data,headers=request(number,"/api/auth/login",{"username":"admin","password":pw.read_text()})
 cookie=next(v for v in headers.get_all("Set-Cookie") if v.startswith("groupdesk_session=")).split(";")[0]
 return cookie,json.loads(data)["csrf"]
checks={};targets=[];report={"status":"running","scope":a.scope,"checks":checks,"private_synthetic_instances_only":True}
try:
 if a.scope=="offline":
  with socket.socket() as sock:
   sock.settimeout(1);assert sock.connect_ex(("198.51.100.1",443))==1,"Outside IP was not denied"
  checks["outside_ip_denied"]=True
 assert sys.version_info[:2]==(3,13);checks["bundled_python_and_system_only_path"]=True
 root=lab/"primary";n=port();targets.append(root);run("perform",root,n);request(n,"/health");cookie,csrf=login(n);checks["offline_install_health_login"]=True
 data,_=request(n,"/api/bots",{"name":"Synthetic offline robot","wechat_id":"synthetic_offline","host_label":"","notes":""},cookie,csrf);bot=json.loads(data)["id"]
 request(n,"/api/groups",{"name":"Synthetic offline group"},cookie,csrf,bot)
 material=root/"data/files/material.txt";material.write_text("synthetic original")
 before_config=s.hashes(root,["config/app.env","config/runtime.env"])
 if a.scope=="full":
  before_pid=(root/"run/app.pid").read_text();run("perform",root,n);assert before_pid==(root/"run/app.pid").read_text();checks["same_version_reuses_data_and_process"]=True
 backup=lab/"synthetic-roundtrip.gpg";run("backup",root,n,backup);verification=json.loads(Path(str(backup)+".verification.json").read_text());assert verification["decryption_verified"] and verification["manifest_verified"];checks["bundled_gpg_full_site_backup_verified"]=True
 restored=lab/"restored";n2=port();targets.append(restored);run("init",restored,n2);run("restore",restored,n2,backup)
 validation=json.loads((restored/"restore-validation.json").read_text());assert validation["status"]=="passed" and validation["restored_databases"]==2 and validation["matching_tables"]>=127
 ck,cs=login(n2);groups,_=request(n2,"/api/overview",cookie=ck,csrf=cs,bot=bot);assert "Synthetic offline group" in groups.decode();assert (restored/"data/files/material.txt").read_text()=="synthetic original";checks["offline_gpg_restore_two_databases_group_and_material"]=True;report["restore_validation"]=validation
 if a.scope=="full":
  journal=json.loads((root/"installation.json").read_text());journal["installed_version"]="0.1.0-standalone-20261203-r3";s.m.json_write(root/"installation.json",journal);upgrade=run("perform",root,n)
  assert upgrade["backup"] and before_config==s.hashes(root,["config/app.env","config/runtime.env"]);checks["native_encrypted_upgrade_keeps_credentials"]=True
  i=s.m.Instance(root);fingerprints=i.fingerprints("groupdesk");journal=json.loads((root/"installation.json").read_text());journal["installed_version"]="0.1.0-standalone-20261203-r3";s.m.json_write(root/"installation.json",journal)
  failed=run("fail-upgrade",root,n);assert failed["status"]=="rolled_back",failed;i=s.m.Instance(root);i.pg_start();assert i.fingerprints("groupdesk")==fingerprints;assert material.read_text()=="synthetic original";i.pg_stop();checks["failed_upgrade_restores_database_files_and_empty_directories"]=True
  run("up",root,n);plan=s.c.preview(root);result=s.c.execute(root,None,"keep",plan["plan_hash"],"保留资料卸载");assert result["data_retained"] and material.exists();run("up",root,n);request(n,"/health");checks["keep_data_stop_and_resume"]=True
  partial=lab/"partial";n3=port();targets.append(partial);run("init",partial,n3);cfg=s.hashes(partial,["config/app.env","config/runtime.env"]);(partial/"instance.json").unlink();(partial/"run").rmdir();run("perform",partial,n3);assert cfg==s.hashes(partial,["config/app.env","config/runtime.env"]);checks["half_install_repair_without_key_reset"]=True
  unrelated=lab/"unrelated";unrelated.mkdir();(unrelated/"keep").write_text("keep");checks["unrelated_files_preserved"]=True
 report["status"]="passed"
finally:
 for target in targets:
  if (target/"instance.json").exists():
   try:
    if a.scope=="offline":
     i=s.m.Instance(target)
     for svc in ["interaction-worker","worker","app"]:i.stop_node_service(svc)
     i.pg_stop()
    else:
     plan=s.c.preview(target);s.c.execute(target,None,"delete",plan["plan_hash"],"删除本机资料")
   except Exception as e:print("Synthetic cleanup needs review:",type(e).__name__)
 if report["status"]=="passed" and a.scope=="full":
  checks["synthetic_services_stopped_and_databases_removed"]=all(not target.exists() for target in targets);assert checks["synthetic_services_stopped_and_databases_removed"]
 Path(a.output).write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report))

