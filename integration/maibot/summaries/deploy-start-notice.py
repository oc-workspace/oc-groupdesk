"""Checked single-module deployment for a managed bot; never restart WeChat."""
import argparse,ast,hashlib,json,re,shutil,sqlite3,subprocess,time,os
from datetime import datetime,timezone
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--bot',required=True);p.add_argument('--release',required=True);p.add_argument('--baseline',required=True);p.add_argument('--check',action='store_true');a=p.parse_args()
if not re.fullmatch('[a-f0-9]{32}',a.bot) or not re.fullmatch('[a-f0-9]{40}',a.release) or not re.fullmatch('[a-f0-9]{64}',a.baseline):raise ValueError('Invalid deployment identifiers')
os.umask(0o077)
root=Path('/opt/docker/oc-projects/groupdesk-bots')/a.bot/'runtime';persist=Path('/opt/persist/groupdesk-bots')/a.bot
source=Path(__file__).with_name('summary_runtime.py');target=root/'limits/summary_runtime.py';manifest=root/'SHA256SUMS'
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
ast.parse(source.read_text());candidate=sha(source)
if sha(target)==candidate:print(json.dumps({'already_installed':True,'sha256':candidate}));raise SystemExit()
if sha(target)!=a.baseline:raise RuntimeError('Runtime source changed after review')
print(json.dumps({'preflight':'ok','release':a.release,'baseline':a.baseline,'candidate':candidate}),flush=True)
if a.check:raise SystemExit()
def cmd(*args):return subprocess.check_output(args,text=True).strip()
wechat='gdbot-'+a.bot+'-wechat-1';maibot='gdbot-'+a.bot+'-maibot-1';bridge='gdbot-'+a.bot+'-wechat-bridge-1'
def started(name):return cmd('docker','inspect','-f','{{.State.StartedAt}}',name)
wechat_before=started(wechat);maibot_before=started(maibot);pid=cmd('docker','exec',wechat,'pgrep','-xo','wechat')
control=persist/'bridge/control.json';original=control.read_bytes();v=json.loads(original)
if not v.get('enabled') or not v.get('send_enabled'):raise RuntimeError('Owner paused robot; do not override')
paused=(json.dumps({**v,'enabled':False})+'\n').encode()
def write_control(data):
 temp=control.with_suffix('.notice-tmp');temp.write_bytes(data);temp.chmod(0o600);temp.replace(control)
def restore():
 if control.read_bytes()==paused:write_control(original);return True
 return False
backup=persist/'backups'/('summary-start-notice-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'));backup.mkdir(mode=0o700,parents=True)
shutil.copy2(target,backup/'summary_runtime.py');shutil.copy2(manifest,backup/'SHA256SUMS');(backup/'control.json').write_bytes(original);(backup/'control.json').chmod(0o600)
if control.read_bytes()!=original:raise RuntimeError('Owner controls changed before pause')
write_control(paused);stopped=False;changed=False
try:
 for _ in range(60):
  if control.read_bytes()!=paused:raise RuntimeError('Control changed during preparation')
  now=time.time()
  with sqlite3.connect('file:'+str(persist/'limits/limits.sqlite3')+'?mode=ro',uri=True) as db:
   active=db.execute('SELECT 1 FROM turns WHERE status="active" AND expires>?',(now,)).fetchone()
   busy=db.execute('SELECT 1 FROM attempts WHERE state="reserved" AND ts>?',(now-330,)).fetchone()
  if not active and not busy:break
  time.sleep(1)
 else:raise RuntimeError('Active task did not finish; deployment stopped')
 subprocess.run(['docker','stop','--time','15',bridge],check=True,stdout=subprocess.DEVNULL);stopped=True
 for relative in ['bridge/delivery.sqlite3','limits/limits.sqlite3']:
  with sqlite3.connect('file:'+str(persist/relative)+'?mode=ro',uri=True) as src,sqlite3.connect(backup/relative.replace('/','-')) as dest:src.backup(dest)
 changed=True
 with target.open('wb') as f:f.write(source.read_bytes())
 lines=manifest.read_text().splitlines();updated=False
 for i,line in enumerate(lines):
  _,_,name=line.partition('  ')
  if name.removeprefix('./')=='limits/summary_runtime.py':lines[i]=candidate+'  '+name;updated=True
 if not updated:lines.append(candidate+'  ./limits/summary_runtime.py')
 manifest.write_text('\n'.join(lines)+'\n')
 boot=time.time();subprocess.run(['docker','start',bridge],check=True,stdout=subprocess.DEVNULL)
 for _ in range(60):
  h=json.loads((persist/'bridge/health.json').read_text())
  if h.get('updated_at',0)>boot and time.time()-h['updated_at']<8 and h.get('connected'):break
  time.sleep(1)
 else:raise RuntimeError('Bridge did not recover')
 if started(wechat)!=wechat_before or started(maibot)!=maibot_before or cmd('docker','exec',wechat,'pgrep','-xo','wechat')!=pid:raise RuntimeError('Unexpected WeChat or model restart')
 if not restore():raise RuntimeError('Owner controls changed; not overwritten')
 record={'release':a.release,'installed_sha256':sha(target),'backup':str(backup),'wechat_started_at':wechat_before,'wechat_pid':pid,'maibot_started_at':maibot_before,'control_restored':True}
 (backup/'result.json').write_text(json.dumps(record,indent=2)+'\n');print(json.dumps(record),flush=True)
except BaseException:
 if changed:
  subprocess.run(['docker','stop','--time','10',bridge],check=False,stdout=subprocess.DEVNULL)
  with target.open('wb') as f:f.write((backup/'summary_runtime.py').read_bytes())
  manifest.write_bytes((backup/'SHA256SUMS').read_bytes())
 if stopped:subprocess.run(['docker','start',bridge],check=False,stdout=subprocess.DEVNULL)
 restore();raise
