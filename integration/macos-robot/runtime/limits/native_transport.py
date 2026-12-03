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
    def checked_account(self):
        # No process-memory access here. Only file names held by this WeChat process.
        expected=self.config.get('wechat_pid');identity=self.config.get('wechat_started')
        if not isinstance(expected,int) or expected<=1:return False
        p=subprocess.run(['/bin/ps','-p',str(expected),'-o','lstart='],capture_output=True,text=True,timeout=5)
        if p.returncode or p.stdout.strip()!=identity:return False
        p=subprocess.run(['/usr/sbin/lsof','-Fn','-p',str(expected)],capture_output=True,text=True,timeout=8)
        if p.returncode:return False
        selected=Path(self.config['data_root'])/self.config['account']
        accounts=set()
        for line in p.stdout.splitlines():
            if not line.startswith('n/'):continue
            path=Path(line[1:])
            try:relative=path.relative_to(Path(self.config['data_root']))
            except ValueError:continue
            if len(relative.parts)>2 and relative.parts[1]=='db_storage':accounts.add(relative.parts[0])
        return accounts=={selected.name}
    def prepare_target(self,name):
        helper=Path(self.config['sender']).with_name('wechat-ui-connect')
        p=subprocess.run([str(helper),'preflight',name],capture_output=True,text=True,timeout=20)
        try:value=json.loads(p.stdout.splitlines()[-1])
        except (ValueError,IndexError):raise ValueError('sender_layout_unavailable')
        top=value.get('composer_top')
        if p.returncode or value.get('target_verified') is not True or not isinstance(top,(int,float)) or not .45<=top<=.88:raise ValueError('sender_layout_unavailable')
        return top
    def status(self):
        if self.health_cache and time.monotonic()-self.health_cache[0]<2:return dict(self.health_cache[1])
        p=subprocess.run([self.config['sender'],'doctor'],capture_output=True,text=True,timeout=12)
        try:d=json.loads(p.stdout.splitlines()[-1])
        except (ValueError,IndexError):d={}
        ready=(p.returncode==0 and d.get('wechat_running') is True and d.get('screen_locked') is False
               and d.get('accessibility') is True and d.get('screen_recording') is True and self.checked_account())
        value={'wechat_connected':ready,'queue_depth':0,'source':'macos-native'}
        self.health_cache=(time.monotonic(),value)
        return dict(value)
    def ensure_chat(self,name,kind):
        matches=[g for g in self.config['groups'] if g['name']==name]
        if len(matches)!=1 or kind!=ChatType.GROUP:raise ValueError('chat_not_allowlisted')
        return SimpleNamespace(id=matches[0]['chat_id'],name=name,chat_type=ChatType.GROUP)
    def receipt(self,row):
        return SimpleNamespace(seq=row[0],client_id=row[1],chat_id=row[3],delivery_status=row[4],delivery_error=row[5],verified=False,direction='outgoing',message_type='text',content=self.contents.get(row[0],('',None))[0],timestamp=self.contents.get(row[0],('',datetime.now(timezone.utc).isoformat()))[1])
    def send_text(self,chat,text,client_id,mentions=(),**kw):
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
        elif not self.status()['wechat_connected']:error='account_or_permissions_not_verified'
        else:
            submitted=False
            try:
                top=self.prepare_target(groups[0]['name'])
                if not self.checked_account():raise ValueError('account_changed')
                fd,draft=tempfile.mkstemp(prefix='.send-draft-',dir=self.root)
                with os.fdopen(fd,'w') as f:f.write(text)
                args=[self.config['sender'],'send','--chat',groups[0]['name'],'--text-file',draft,'--id',hashlib.sha256(client_id.encode()).hexdigest(),
                      '--composer-top',str(top),'--state-dir',str(self.root/'send-state')]
                try:
                    submitted=True
                    p=subprocess.run(args,capture_output=True,text=True,timeout=55)
                finally:Path(draft).unlink(missing_ok=True)
                # Only explicit visible verification counts; a timeout remains uncertain and is never retried.
                result=json.loads(p.stdout.splitlines()[-1])
                status='unverified' if p.returncode==0 and result.get('type') in {'sent_ui_verified','already_sent'} else 'uncertain'
                error=None if status=='unverified' else 'visible_delivery_not_verified'
            except Exception:status,error=('uncertain','visible_delivery_not_verified') if submitted else ('failed','target_group_not_ready')
        with self.db() as db:db.execute('UPDATE sends SET status=?,error=? WHERE seq=?',(status,error,seq))
        receipt=self.get_message(seq)
        if status=='unverified':receipt.delivery_status='pending'
        return receipt
    def get_message(self,seq):
        with self.db() as db:row=db.execute('SELECT * FROM sends WHERE seq=?',(int(seq),)).fetchone()
        if not row:raise ValueError('unknown_send')
        return self.receipt(row)
    def wait_delivery(self,receipt,timeout=60):return self.get_message(receipt.seq)
