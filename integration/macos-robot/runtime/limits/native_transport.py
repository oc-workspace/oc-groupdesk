"""Native Mac sender: loopback-only source, account file-handle check and durable send IDs."""
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
import hashlib,json,os,sqlite3,subprocess,time,tempfile
from datetime import datetime,timezone
class ChatType(str,Enum):
    GROUP='group'
class SafetyPolicy:
    max_text_length=200
class NativeSender:
    def __init__(self,directory):
        self.root=Path(directory);self.config=json.loads((self.root/'native.json').read_text())
        self.path=self.root/'sender.sqlite3';self.consumer='maibot-native-'+self.config['bot_id'];self.contents={};self.health_cache=None
        with self.db() as db:db.execute('CREATE TABLE IF NOT EXISTS sends(seq INTEGER PRIMARY KEY AUTOINCREMENT,client TEXT UNIQUE,digest TEXT,chat INTEGER,status TEXT,error TEXT)')
    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path)
        try:
            with db:yield db
        finally:db.close()
    def account_session(self):
        from account_session import lease
        return lease(self.root,self.config)
    def checked_account(self):
        if (self.root/'sender-attention.json').exists():return False
        from account_session import confirmed
        return confirmed(self.root,self.config)
    @contextmanager
    def account_guard(self,expected_generation=None):
        value=self.account_session()
        if not value.get('ready') or expected_generation is not None and value.get('generation')!=expected_generation or not self.checked_account():raise ValueError('account_changed')
        fd,path=tempfile.mkstemp(prefix='.account-guard-',dir=self.root)
        with os.fdopen(fd,'w') as f:json.dump({**{key:value[key] for key in ['pid','started','generation','binding']},'data_root':self.config['data_root'],'account':self.config['account']},f)
        try:yield path
        finally:Path(path).unlink(missing_ok=True)
    def attention(self,reason):
        from account_session import atomic
        atomic(self.root/'sender-attention.json',{'reason':reason,'at':time.time()})
    def attempted(self,client_id):
        helper_id=hashlib.sha256(client_id.encode()).hexdigest()
        return (self.root/'send-state'/(hashlib.sha256(helper_id.encode()).hexdigest()+'.json')).is_file()
    def prepare_target(self,name,expected_generation=None):
        helper=Path(self.config['sender']).with_name('wechat-ui-connect')
        with self.account_guard(expected_generation) as guard:
            p=subprocess.run([str(helper),'preflight',name,'--account-guard',guard],capture_output=True,text=True,timeout=20)
        try:value=json.loads(p.stdout.splitlines()[-1])
        except (ValueError,IndexError):raise ValueError('sender_layout_unavailable')
        if value.get('error')=='composer_not_empty_or_not_accessible':self.attention('draft_review_required')
        top=value.get('composer_top')
        if p.returncode or value.get('target_verified') is not True or not isinstance(top,(int,float)) or not .45<=top<=.88:raise ValueError('sender_layout_unavailable')
        return top
    def status(self):
        if self.health_cache and time.monotonic()-self.health_cache[0]<1 and self.account_session().get('ready'):return dict(self.health_cache[1])
        p=subprocess.run([self.config['sender'],'doctor'],capture_output=True,text=True,timeout=12)
        try:d=json.loads(p.stdout.splitlines()[-1])
        except (ValueError,IndexError):d={}
        ready=(p.returncode==0 and d.get('wechat_running') is True and d.get('screen_locked') is False
               and d.get('accessibility') is True and d.get('screen_recording') is True and self.checked_account())
        value={'wechat_connected':ready,'queue_depth':0,'source':'macos-native','running':d.get('wechat_running') is True,'account_session':self.account_session()}
        self.health_cache=(time.monotonic(),value)
        return dict(value)
    def ensure_chat(self,name,kind):
        matches=[g for g in self.config['groups'] if g['name']==name]
        if len(matches)!=1 or kind!=ChatType.GROUP:raise ValueError('chat_not_allowlisted')
        return SimpleNamespace(id=matches[0]['chat_id'],name=name,chat_type=ChatType.GROUP)
    def receipt(self,row):
        return SimpleNamespace(seq=row[0],client_id=row[1],chat_id=row[3],delivery_status=row[4],delivery_error=row[5],verified=False,direction='outgoing',message_type='text',content=self.contents.get(row[0],('',None))[0],timestamp=self.contents.get(row[0],('',datetime.now(timezone.utc).isoformat()))[1])
    def send_text(self,chat,text,client_id,mentions=(),expected_generation=None,**kw):
        expected_generation=expected_generation or self.account_session().get('generation')
        chat=int(getattr(chat,'id',chat));groups=[g for g in self.config['groups'] if g['chat_id']==chat]
        if len(groups)!=1 or not isinstance(text,str):raise ValueError('send_outside_supported_range')
        digest=hashlib.sha256(json.dumps([chat,text,list(mentions)],ensure_ascii=False).encode()).hexdigest()
        with self.db() as db:
            old=db.execute('SELECT * FROM sends WHERE client=?',(client_id,)).fetchone()
            if old:
                if old[2]!=digest:raise ValueError('send_id_content_changed')
                return self.receipt(old)
            db.execute('INSERT INTO sends(client,digest,chat,status) VALUES(?,?,?,?)',(client_id,digest,chat,'uncertain'))
            seq=db.execute('SELECT last_insert_rowid()').fetchone()[0]
        self.contents[seq]=(text,datetime.now(timezone.utc).isoformat())
        status,error='failed',None
        if not 1<=len(text)<=200 or '\n' in text:error='text_outside_supported_range'
        elif mentions:
            error=f'no unique visible exact @ candidate for member {mentions[0]!r}'
        elif expected_generation!=self.account_session().get('generation'):error='account_changed'
        elif not self.status()['wechat_connected']:error='account_or_permissions_not_verified'
        else:
            submitted=False
            try:
                top=self.prepare_target(groups[0]['name'],expected_generation)
                if not self.checked_account():raise ValueError('account_changed')
                fd,draft=tempfile.mkstemp(prefix='.send-draft-',dir=self.root)
                with os.fdopen(fd,'w') as f:f.write(text)
                args=[self.config['sender'],'send','--chat',groups[0]['name'],'--text-file',draft,'--id',hashlib.sha256(client_id.encode()).hexdigest(),
                      '--composer-top',str(top),'--state-dir',str(self.root/'send-state')]
                try:
                    submitted=True
                    with self.account_guard() as guard:
                        p=subprocess.run([*args,'--account-guard',guard],capture_output=True,text=True,timeout=55)
                finally:Path(draft).unlink(missing_ok=True)
                # Only explicit visible verification counts; a timeout remains uncertain and is never retried.
                result=json.loads(p.stdout.splitlines()[-1])
                status='unverified' if p.returncode==0 and result.get('type') in {'sent_ui_verified','already_sent'} else 'uncertain'
                error=None if status=='unverified' else 'visible_delivery_not_verified'
            except Exception:status,error=('uncertain','visible_delivery_not_verified') if submitted else ('failed','target_group_not_ready')
        if status=='uncertain':
            if self.attempted(client_id):self.attention('send_review_required')
            else:status='failed'
        with self.db() as db:db.execute('UPDATE sends SET status=?,error=? WHERE seq=?',(status,error,seq))
        receipt=self.get_message(seq)
        if status=='unverified':receipt.delivery_status='pending'
        return receipt
    def get_message(self,seq):
        with self.db() as db:row=db.execute('SELECT * FROM sends WHERE seq=?',(int(seq),)).fetchone()
        if not row:raise ValueError('unknown_send')
        return self.receipt(row)
    def wait_delivery(self,receipt,timeout=60):return self.get_message(receipt.seq)
