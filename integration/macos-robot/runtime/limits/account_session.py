"""Account metadata only. Never opens chat databases, memory, or another account's files."""
import hashlib,json,os,re,subprocess,time,uuid
from pathlib import Path

def atomic(path,value):
    path=Path(path);tmp=path.with_name('.'+path.name+'.'+uuid.uuid4().hex)
    fd=os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w') as f:json.dump(value,f);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)

def binding(config):
    return hashlib.sha256(json.dumps([config.get('bot_id'),config.get('data_root'),config.get('account'),
        config.get('account_fingerprint'),config.get('groups')],sort_keys=True).encode()).hexdigest()

def inspect(config,run=None):
    """Only process IDs, own UID, executable paths and open-file names are examined."""
    run=run or subprocess.run
    account=config.get('account');source=config.get('data_root')
    if not isinstance(account,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',account) or not source:
        return {'state':'not_bound'}
    try:
        root=Path(source)
        if not root.is_absolute() or root.is_symlink():return {'state':'account_unconfirmed'}
        p=run(['/bin/ps','-axo','pid=,uid=,comm='],capture_output=True,text=True,timeout=5)
        if p.returncode:return {'state':'account_unconfirmed'}
        candidates=[]
        for line in p.stdout.splitlines():
            fields=line.strip().split(None,2)
            if len(fields)!=3 or not fields[0].isdigit() or not fields[1].isdigit():continue
            if int(fields[1])!=os.getuid():continue
            executable=fields[2]
            if re.search(r'/(?:WeChat|Weixin)\.app/Contents/MacOS/(?:WeChat|Weixin)$',executable):
                candidates.append(int(fields[0]))
        if not candidates:return {'state':'login_required'}
        if len(candidates)!=1:return {'state':'multiple_wechat'}
        pid=candidates[0]
        started=run(['/bin/ps','-p',str(pid),'-o','lstart='],capture_output=True,text=True,timeout=5)
        handles=run(['/usr/sbin/lsof','-nP','-Fn','-p',str(pid)],capture_output=True,text=True,timeout=8)
        if started.returncode or not started.stdout.strip() or handles.returncode:return {'state':'account_unconfirmed'}
        accounts=set()
        for line in handles.stdout.splitlines():
            if not line.startswith('n/'):continue
            try:relative=Path(line[1:]).relative_to(root)
            except ValueError:continue
            if len(relative.parts)>2 and relative.parts[1]=='db_storage':accounts.add(relative.parts[0])
        if not accounts:return {'state':'login_required'}
        if accounts!={account}:return {'state':'other_account' if account not in accounts else 'multiple_accounts'}
        return {'state':'original_account','pid':pid,'started':started.stdout.strip()}
    except (OSError,ValueError,subprocess.SubprocessError):return {'state':'account_unconfirmed'}

def lease(root,config,now=None):
    now=time.time() if now is None else now
    try:
        value=json.loads((Path(root)/'account-session.json').read_text())
        if value.get('binding')!=binding(config) or not 0<=now-value.get('checked_at',0)<10:
            return {'state':'checking','reason':'monitor_waiting','ready':False}
        return value
    except (OSError,ValueError,TypeError):return {'state':'checking','reason':'monitor_waiting','ready':False}

def confirmed(root,config,*,fresh=True):
    value=lease(root,config)
    if not value.get('ready'):return False
    if not fresh:return True
    current=inspect(config)
    return current.get('state')=='original_account' and current.get('pid')==value.get('pid') and current.get('started')==value.get('started')
