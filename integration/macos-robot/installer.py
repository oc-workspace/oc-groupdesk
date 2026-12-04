"""App-owned native robot preparation. Private per-bot files; no shell commands or runtime downloads."""
import argparse,fcntl,hashlib,importlib.util,json,os,platform,re,secrets,signal,socket,subprocess,sys,time,uuid
from pathlib import Path
BUNDLE=Path(__file__).resolve().parents[2]
ROBOT_RUNTIME=BUNDLE/'runtime/robot'
for item in [ROBOT_RUNTIME/'site-packages',BUNDLE/'integration/chatlog-reader',BUNDLE/'integration/macos-robot/runtime/limits']:
    sys.path.insert(0,str(item))
os.umask(0o077)
class SetupError(RuntimeError):
    pass
def write(path,value):
    path=Path(path);tmp=path.with_name('.'+path.name+'.'+uuid.uuid4().hex)
    fd=os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w') as f:json.dump(value,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)
def read(path):return json.loads(Path(path).read_text())
def private_directory(path):
    path=Path(path)
    if path.is_symlink():raise SetupError('unsafe_directory')
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    st=path.stat()
    if st.st_uid!=os.getuid():raise SetupError('directory_owner_mismatch')
    path.chmod(0o700)
    return path
def target(instance,bot):
    bot=str(uuid.UUID(bot));instance=Path(instance).absolute()
    if instance.is_symlink() or instance.resolve()!=instance:raise SetupError('unsafe_site_directory')
    if not (instance/'instance.json').is_file():raise SetupError('site_instance_missing')
    robots=private_directory(instance/'robots');root=robots/bot
    if root.is_symlink():raise SetupError('unsafe_robot_directory')
    if root.exists():
        marker=root/'native-installation.json'
        if not marker.is_file() or read(marker).get('bot_id')!=bot or root.stat().st_uid!=os.getuid():raise SetupError('robot_identity_mismatch')
    return root
def free_port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def entry(root,mode,timeout=120,extra=(),env=None):
    command=[sys.executable,'-I','-B',str(BUNDLE/'integration/macos-robot/entry.py'),mode,'--directory',str(root),*map(str,extra)]
    result=subprocess.run(command,capture_output=True,text=True,timeout=timeout,env=env)
    if result.returncode:raise SetupError('component_'+mode+'_failed')
    return result
def device_consent(root,payload,reading=False):
    path=root/'device-consent.json'
    saved=read(path) if path.exists() else {}
    actor=payload.get('actor_id') or saved.get('actor_id')
    if not actor or not re.fullmatch(r'[a-f0-9-]{36}',actor):raise SetupError('device_confirmation_required')
    if saved.get('actor_id')==actor and saved.get('reading' if reading else 'prepared') is True:return
    label=''.join(c for c in str(payload.get('actor_label','当前站点账号'))[:80] if ord(c)>=32)
    purpose='读取你本人当前微信账号的聊天资料，并在本机加密保存读取密钥' if reading else '在本机准备独立的MaiBot、读取器和桥接组件，暂不读取聊天'
    message='GroupDesk账户：'+label+'\n机器人：'+str(payload.get('name') or read(root/'native.json').get('name','当前机器人'))+'\n\n请求'+purpose+'。\n仅当这是你本人授权的设备和微信账号时，才选择同意。'
    script='display dialog '+json.dumps(message,ensure_ascii=False)+' buttons {"取消", "同意"} default button "同意" cancel button "取消" with title "GroupDesk 本机确认"'
    result=subprocess.run(['/usr/bin/osascript','-e',script],capture_output=True,text=True,timeout=300)
    if result.returncode:raise SetupError('device_confirmation_cancelled')
    write(path,{'actor_id':actor,'prepared':True,'reading':reading or saved.get('actor_id')==actor and saved.get('reading') is True,'confirmed_at':time.time()})

def wechat_metadata():
    import plistlib
    for app in [Path('/Applications')/n for n in ['WeChat.app','Weixin.app']]+[Path.home()/'Applications'/n for n in ['WeChat.app','Weixin.app']]:
        path=app/'Contents/Info.plist'
        if path.is_file():
            info=plistlib.loads(path.read_bytes())
            return {'version':str(info.get('CFBundleShortVersionString','unknown'))[:48],'build':str(info.get('CFBundleVersion','unknown'))[:48]}
    return {'version':'unknown','build':'unknown'}

def prepare(root,payload):
    if platform.system()!='Darwin' or platform.machine()!='arm64':raise SetupError('unsupported_platform')
    required=[ROBOT_RUNTIME/'ROBOT-MANIFEST.json',BUNDLE/'runtime/python/bin/python3',ROBOT_RUNTIME/'bin/wechat-gui-sender']
    if any(not p.is_file() for p in required):raise SetupError('incomplete_robot_package')
    marker=root/'native-installation.json'
    if not root.exists():
        private_directory(root);write(marker,{'format':1,'bot_id':payload['bot_id'],'instance_id':payload['instance_id'],'status':'preparing','created_at':time.time()})
    old=read(marker)
    if old.get('status')=='prepared':
        if old['instance_id']!=payload['instance_id']:raise SetupError('runtime_identity_mismatch')
        return {'status':'prepared','maibot':True,'reader':True,'bridge':True,'online':False,'existing_configuration_retained':True}
    if old['instance_id']!=payload['instance_id']:raise SetupError('runtime_identity_mismatch')
    if read(ROBOT_RUNTIME/'ROBOT-MANIFEST.json').get('native_account_guard_contract')!=1:raise SetupError('incomplete_robot_package')
    device_consent(root,payload)
    for relative in ['maibot','reader/state','reader/secrets','reader/client','reader/keeper-private','bridge','limits','logs','run']:
        private_directory(root/relative)
    entry(root,'init')
    import tomlkit
    cfgpath=root/'maibot/config/bot_config.toml';cfg=tomlkit.parse(cfgpath.read_text())
    existing=root/'native.json'
    native=read(existing) if existing.exists() else {'bot_id':payload['bot_id'],'ports':{k:free_port() for k in ['ws','http','reader']},'groups':[],'account':None}
    cfg['telemetry']['enable']=False;cfg['webui']['enabled']=False
    cfg['plugin_runtime']['enabled']=False;cfg['plugin_runtime']['render']['enabled']=False
    cfg['mcp']['enable']=False
    cfg['http']['host']=['127.0.0.1'];cfg['http']['port']=native['ports']['http']
    cfg['maim_message']['ws_server_host']='127.0.0.1';cfg['maim_message']['ws_server_port']=native['ports']['ws']
    cfg['maim_message']['enable_api_server']=False
    cfg['bot']['platform']='wechat_linux';cfg['bot']['qq_account']=payload['bot_id'];cfg['bot']['nickname']=payload['name'];cfg['bot']['alias_names']=[]
    cfg['personality']['personality']='遵循当前群在GroupDesk配置的人设、称呼、语言和参与规则。'
    cfg['personality']['behavior_style']='只处理已授权群消息，不编造身份、经历或已执行的操作。'
    cfg['personality']['reply_style']='按本群规则回复，短消息不超过180字；避免多行拆分。'
    cfg['personality']['multiple_reply_style']=[];cfg['personality']['multiple_probability']=0
    cfg['expression']['expression_self_reflect']=False;cfg['expression']['learning_list']=[]
    cfgpath.write_text(tomlkit.dumps(cfg));cfgpath.chmod(0o600)
    modelpath=root/'maibot/config/model_config.toml';models=tomlkit.parse(modelpath.read_text())
    models['models']=[{'model_type':'llm','model_identifier':'groupdesk-selected','name':'groupdesk-selected','api_provider':'GroupDesk','visual':False,'price_in':0,'price_out':0}]
    models['api_providers']=[{'name':'GroupDesk','base_url':'http://127.0.0.1:1','api_key':'disabled-until-authorized-group-route','client_type':'openai','max_retry':0,'timeout':310,'retry_interval':1}]
    for name,task in models['model_task_config'].items():
        task['model_list']=['groupdesk-selected'] if name in {'planner','replyer','utils','fast_model'} else []
        task['max_tokens']=1024
    modelpath.write_text(tomlkit.dumps(models));modelpath.chmod(0o600)
    from chatlog_reader.vault import initialize
    initialize(root/'reader/secrets',root/'reader/client')
    native.update(name=payload['name'],wechat_id=payload['wechat_id'],sender=str(ROBOT_RUNTIME/'bin/wechat-gui-sender'))
    write(existing,native)
    if 'connection' in payload:
        connection=payload['connection']
        if connection['bot_id']!=native['bot_id'] or connection['runtime_instance_id']!=payload['instance_id']:raise SetupError('connection_identity_mismatch')
        path=root/'connection.json'
        if path.exists() and read(path)['runtime_instance_id']!=payload['instance_id']:raise SetupError('connection_identity_mismatch')
        write(path,connection)
    write(marker,{**old,'status':'prepared','updated_at':time.time()})
    return {'status':'prepared','maibot':True,'reader':True,'bridge':True,'wechat':wechat_metadata(),'wechat_login_required':True,'reading_authorized':False,'online':False}
def encrypted_cache(root,account):
    from chatlog_reader.vault import unwrap,wrap,private_write
    from chatlog_keeper import wechat_db as w
    path=root/'reader/secrets/wechat-key.enc'
    def load(*_):
        return unwrap(path.read_bytes(),account,root/'reader/secrets/vault-private.pem') if path.exists() else None
    def save(key,*_):
        private_write(path,wrap(key,account,root/'reader/secrets/vault-public.pem'));return True
    w.load_cached_wechat_key=lambda:None
    w.load_cached_wechat_key_for_account=lambda requested:load() if requested==account else None
    w.save_cached_wechat_key=save
    w.save_cached_wechat_key_for_account=lambda key,requested,*args:save(key) if requested==account else False
    return w,load,save
def probe(root,payload):
    if payload.get('reading_authorized') is not True:raise SetupError('reading_authorization_required')
    device_consent(root,payload,reading=True)
    os.environ['CHATLOG_KEEPER_DATA_DIR']=str(root/'reader/keeper-private')
    from chatlog_keeper import wechat_db as w
    data=w.find_weixin_data_root()
    if not data:raise SetupError('wechat_data_unavailable')
    accounts=w.find_wxid_dirs(data);cfg=read(root/'native.json')
    previous=cfg.get('account');selected=payload.get('account') or previous
    if not selected:
        if len(accounts)!=1:
            return {'status':'select_account','accounts':[{'id':p.name,'label':p.name} for p in accounts]}
        selected=accounts[0].name
    if selected not in [p.name for p in accounts] or previous and selected!=previous:raise SetupError('account_selection_mismatch')
    from account_session import inspect
    if inspect({**cfg,'data_root':str(Path(data).resolve()),'account':selected}).get('state')!='original_account':raise SetupError('account_selection_mismatch')
    w,load,save=encrypted_cache(root,selected)
    dbs=w.find_msg_databases(Path(data)/selected)
    if not dbs:raise SetupError('wechat_messages_unavailable')
    if payload.get('active_capture') is True:
        from chatlog_keeper import active_key
        if payload.get('confirm_restart') is not True:raise SetupError('restart_confirmation_required')
        key=active_key.extract_wechat_key_active(db_path=dbs[0],timeout=420)
        if not key or not w._verify_key_v4(key,w._read_stable_page1(dbs[0])):raise SetupError('database_key_unavailable')
        save(key);key=None
    reader=w.WeChatDBReader(data_root=data,account_id=selected,allow_live_key_extract=True);reader.initialize()
    if not reader.enc_keys:
        return {'status':'needs_key_capture','requires_restart_confirmation':True,'original_wechat_unchanged':True}
    keys={bytes(v) for v in reader.enc_keys.values()}
    if len(keys)!=1 or len(reader.enc_keys)!=len(dbs):raise SetupError('incomplete_database_keys')
    save(next(iter(keys)));keys.clear()
    directory=reader.read_conversation_directory()
    if directory is None:raise SetupError('group_directory_unavailable')
    groups=[{'native_id':r['conversation_id'],'name':r.get('label') or r['conversation_id']} for r in directory if r.get('conversation_type')=='group' and r['conversation_id'].endswith('@chatroom')]
    pids=w._get_weixin_pids()
    if len(pids)!=1:raise SetupError('wechat_process_ambiguous')
    started=subprocess.check_output(['/bin/ps','-p',str(pids[0]),'-o','lstart='],text=True).strip()
    cfg.update(data_root=str(Path(data).resolve()),account=selected,wechat_pid=pids[0],wechat_started=started,account_fingerprint=hashlib.sha256(selected.encode()).hexdigest())
    write(root/'native.json',cfg);write(root/'group-directory.json',{'groups':groups,'generated_at':time.time()})
    return {'status':'choose_group','account_fingerprint':cfg['account_fingerprint'],'groups':groups,'online':False}
def configure(root,payload):
    cfg=read(root/'native.json');catalog=read(root/'group-directory.json')
    if not cfg.get('account') or time.time()-catalog['generated_at']>900:raise SetupError('please_refresh_groups')
    known={g['native_id']:g['name'] for g in catalog['groups']};groups=payload['groups']
    if not 1<=len(groups)<=10:raise SetupError('group_allowlist_required')
    if any(g['native_id'] not in known or g['name']!=known[g['native_id']] or type(g['chat_id']) is not int for g in groups):raise SetupError('group_selection_changed')
    stop(root)
    cfg['groups']=groups;write(root/'native.json',cfg)
    connection=read(root/'connection.json')
    connection.update(groups={str(g['chat_id']):'bowxt-'+cfg['bot_id'].replace('-','')+':'+str(g['chat_id']) for g in groups},account_fingerprint=cfg['account_fingerprint'])
    write(root/'connection.json',connection)
    write(root/'reader/reader.json',{'account':cfg['account'],'groups':groups,'require_unique_group_names':True})
    write(root/'bridge/groups.json',{g['name']:{'chat_id':g['chat_id'],'min_seq':0} for g in groups})
    write(root/'bridge/control.json',{'enabled':True,'send_enabled':True})
    env={'GROUPDESK_CONNECTION':str(root/'connection.json'),'GROUPDESK_SNAPSHOT':str(root/'limits/groupdesk-policy.json'),'GT_LIMITS_STATE':str(root/'limits'),
         'BRIDGE_STATE':str(root/'bridge'),'GROUPDESK_NATIVE_ROBOT':str(root),'GROUPDESK_BOT_ID':cfg['bot_id'],'GROUPDESK_BOT_NAME':cfg['name'],
         'GROUPDESK_POLICY_DEFAULTS':str(BUNDLE/'integration/macos-robot/policy-defaults.json'),
         'WECHAT_ALLOWED_GROUPS':json.dumps([g['name'] for g in groups],ensure_ascii=False),
         'MAIBOT_WS_URL':'ws://127.0.0.1:'+str(cfg['ports']['ws'])+'/ws',
         'CHATLOG_READER_URL':'http://127.0.0.1:'+str(cfg['ports']['reader']),
         'CHATLOG_READER_TOKEN_FILE':str(root/'reader/client/api-token')}
    write(root/'process-env.json',env)
    files=['native.json','connection.json','reader/reader.json','bridge/groups.json','process-env.json']
    write(root/'configuration.json',{'files':{name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in files},'configured_at':time.time()})
    return {'status':'configured','groups':groups,'account_fingerprint':cfg['account_fingerprint'],'online':False}
def start(root,payload):
    if payload.get('reading_authorized') is not True or payload.get('license_accepted') is not True:raise SetupError('authorization_required')
    if read(ROBOT_RUNTIME/'ROBOT-MANIFEST.json').get('native_account_guard_contract')!=1:raise SetupError('incomplete_robot_package')
    device_consent(root,payload,reading=True)
    cfg=read(root/'native.json')
    if not cfg.get('groups'):raise SetupError('group_allowlist_required')
    generation=root/'configuration.json'
    if not generation.exists() or any(hashlib.sha256((root/name).read_bytes()).hexdigest()!=value for name,value in read(generation)['files'].items()):raise SetupError('connection_configuration_pending')
    env=runtime_environment(root,accept=True)
    write(root/'run-intent.json',{'enabled':True})
    for mode in ['reader','bridge']:start_component(root,mode,env)
    deadline=time.monotonic()+50
    while time.monotonic()<deadline:
        from account_session import lease
        state=lease(root,cfg)
        if state.get('state')=='paused' and state.get('reason') not in {'checking_account'}:break
        try:
            with socket.create_connection(('127.0.0.1',cfg['ports']['ws']),timeout=.4):break
        except OSError:time.sleep(.5)
    return status(root)

def runtime_environment(root,accept=False):
    env={**os.environ,**read(root/'process-env.json'),'MAIBOT_INSTANCE_DIR':str(root/'maibot'),'CHATLOG_KEEPER_DATA_DIR':str(root/'reader/keeper-private')}
    resource=ROBOT_RUNTIME/'site-packages/src/_resources'
    agreement={name:hashlib.md5((resource/file).read_text().encode()).hexdigest() for name,file in [('EULA_AGREE','EULA.md'),('PRIVACY_AGREE','PRIVACY.md')]}
    if accept:write(root/'agreements.json',{'accepted_at':time.time(),'hashes':agreement})
    elif not (root/'agreements.json').is_file() or read(root/'agreements.json').get('hashes')!=agreement:raise SetupError('license_confirmation_required')
    env.update(agreement);env['PYTHONDONTWRITEBYTECODE']='1'
    env['NO_PROXY']=','.join(filter(None,[env.get('NO_PROXY',''),'127.0.0.1','localhost','::1']))
    for key in ['PYTHONPATH','PYTHONHOME']:env.pop(key,None)
    return env

def start_component(root,mode,env):
    lock=os.open(root/'run'/('.'+mode+'.lock'),os.O_CREAT|os.O_RDWR,0o600)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX)
        record=root/'run'/(mode+'.json')
        if record.exists() and owned_process(root,mode,read(record).get('pid')):return
        fd=os.open(root/'logs'/(mode+'.log'),os.O_CREAT|os.O_APPEND|os.O_WRONLY,0o600)
        try:p=subprocess.Popen([sys.executable,'-I','-B',str(BUNDLE/'integration/macos-robot/entry.py'),mode,'--directory',str(root)],env=env,cwd=root,stdin=subprocess.DEVNULL,stdout=fd,stderr=fd,start_new_session=True)
        finally:os.close(fd)
        write(record,{'pid':p.pid,'mode':mode,'started_at':time.time()})
    finally:os.close(lock)

def stop_component(root,mode):
    folder=root/'run'
    if not folder.is_dir():return
    lock=os.open(folder/('.'+mode+'.lock'),os.O_CREAT|os.O_RDWR,0o600)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX)
        path=folder/(mode+'.json')
        if not path.exists():return
        pid=read(path).get('pid')
        if owned_process(root,mode,pid):
            os.killpg(pid,signal.SIGTERM);deadline=time.monotonic()+20
            while owned_process(root,mode,pid) and time.monotonic()<deadline:time.sleep(.2)
            if owned_process(root,mode,pid):raise SetupError('component_stop_pending')
        path.unlink(missing_ok=True)
    finally:os.close(lock)

def resume_model(root):
    if read(root/'run-intent.json').get('enabled') is not True:return
    from account_session import confirmed
    if not confirmed(root,read(root/'native.json')):return
    start_component(root,'maibot',runtime_environment(root))

def owned_process(root,mode,pid):
    if not isinstance(pid,int) or pid<=1:return False
    p=subprocess.run(['/bin/ps','-ww','-p',str(pid),'-o','command='],capture_output=True,text=True)
    return p.returncode==0 and str(BUNDLE/'integration/macos-robot/entry.py') in p.stdout and p.stdout.rstrip().endswith(mode+' --directory '+str(root))
def stop(root):
    write(root/'run-intent.json',{'enabled':False})
    for mode in ['bridge','reader','maibot']:stop_component(root,mode)
    return {'status':'stopped','data_retained':True}
def status(root):
    result={'status':'not_prepared','online':False,'components':{},'wechat':wechat_metadata()}
    if not root.exists():return result
    result['status']=read(root/'native-installation.json')['status']
    try:
        from account_session import lease
        result['account_session']=lease(root,read(root/'native.json'))
    except Exception:result['account_session']={'state':'checking','reason':'monitor_waiting','ready':False}
    for mode in ['reader','maibot','bridge']:
        p=root/'run'/(mode+'.json');result['components'][mode]=p.exists() and owned_process(root,mode,read(p).get('pid'))
    health=root/'bridge/health.json'
    if health.exists():
        h=read(health);fresh=0<=time.time()-h.get('updated_at',0)<45
        result['connected']=fresh and h.get('connected') is True
        result['reader_connected']=fresh and h.get('reader',{}).get('connected') is True
        result['online']=bool(result['connected'] and result['reader_connected'] and result.get('account_session',{}).get('ready') and all(result['components'].values()))
    return result
def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','probe','configure','start','stop','status','login','permissions','review-send']);p.add_argument('--instance',required=True);p.add_argument('--bot',required=True);a=p.parse_args()
    root=target(a.instance,a.bot)
    if a.action=='status':print(json.dumps(status(root)));return
    payload=json.loads(sys.stdin.read(262145) or '{}')
    lock=root.parent/('.'+a.bot+'.setup.lock');fd=os.open(lock,os.O_CREAT|os.O_RDWR,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if a.action=='prepare':result=prepare(root,payload)
        elif not root.exists():raise SetupError('robot_not_prepared')
        elif a.action=='probe':result=probe(root,payload)
        elif a.action=='configure':result=configure(root,payload)
        elif a.action=='start':result=start(root,payload)
        elif a.action=='stop':result=stop(root)
        elif a.action=='review-send':
            if payload.get('reading_authorized') is not True:raise SetupError('reading_authorization_required')
            from account_session import inspect
            if inspect(read(root/'native.json')).get('state')!='original_account':raise SetupError('account_selection_mismatch')
            device_consent(root,payload,reading=True)
            folder=private_directory(root/'send-state');review_lock=os.open(folder/'send.lock',os.O_CREAT|os.O_RDWR,0o600)
            try:
                try:fcntl.flock(review_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:raise SetupError('send_in_progress')
                (root/'sender-attention.json').unlink(missing_ok=True)
            finally:os.close(review_lock)
            result={'status':'reviewed','old_delivery_records_retained':True}
        elif a.action=='login':
            subprocess.run(['/usr/bin/open','-b','com.tencent.xinWeChat'],check=True);result={'status':'please_login_on_device'}
        else:
            for name in ['wechat-gui-sender','wechat-ui-connect']:
                subprocess.run([str(ROBOT_RUNTIME/'bin'/name),'permissions'],capture_output=True,text=True,timeout=180,check=True)
            subprocess.run(['/usr/bin/open','x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'],check=True);result={'status':'permission_required'}
        print(json.dumps(result,ensure_ascii=False))
    finally:os.close(fd)
if __name__=='__main__':
    try:main()
    except Exception as e:
        code=str(e) if isinstance(e,SetupError) else 'component_operation_failed'
        print(json.dumps({'status':'blocked','error':code}));raise SystemExit(1)
