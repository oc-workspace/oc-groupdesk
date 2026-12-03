"""One database source for live ingress and summaries; UI sends stay unchanged."""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from dataclasses import is_dataclass,replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request

OFFSET = 1_000_000_000_000
STRIDE = 10_000_000_000

class ReaderUnavailable(RuntimeError):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def send_digest(text, native_mention=False):
    if native_mention:
        # WeChat stores its rich @ token with a special space separator.
        text = ' '.join(text.split())
    return hashlib.sha256(text.strip().encode()).hexdigest()


class ReaderAgent:
    source_kind='wechat_database'
    def __init__(self, delegate, state, url, token_file, clock=time.time, sleeper=time.sleep):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'http' or parsed.hostname not in {'chatlog-reader','localhost','127.0.0.1'} or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            raise ValueError('Reader must use the dedicated local endpoint')
        self.delegate,self.consumer = delegate,delegate.consumer
        self.url,self.token_file,self.clock = url.rstrip('/'),Path(token_file),clock
        self.sleeper=sleeper
        self.path = str(Path(state) / 'delivery.sqlite3')
        self.namespaces={}
        self.source_status = {'source':'chatlog-keeper','connected':False,'checked_at':0}
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS reader_epochs(id INTEGER PRIMARY KEY AUTOINCREMENT,epoch TEXT NOT NULL UNIQUE)')
            db.execute('''CREATE TABLE IF NOT EXISTS reader_cursors(chat_id INTEGER PRIMARY KEY,epoch TEXT NOT NULL,
                after_seq INTEGER NOT NULL,cutover REAL NOT NULL,pending_seq INTEGER,retry_until REAL NOT NULL DEFAULT 0)''')
            db.execute('''CREATE TABLE IF NOT EXISTS reader_send_checks(
                queued_seq INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,client_id TEXT NOT NULL,
                epoch TEXT NOT NULL,after_seq INTEGER NOT NULL,started REAL NOT NULL,text_sha256 TEXT NOT NULL,
                ui_status TEXT,source_seq INTEGER,server_id TEXT,confirmed_at REAL,
                native_mention INTEGER NOT NULL DEFAULT 0,
                UNIQUE(epoch,chat_id,server_id))''')
            if 'native_mention' not in {r['name'] for r in db.execute('PRAGMA table_info(reader_send_checks)')}:
                db.execute('ALTER TABLE reader_send_checks ADD COLUMN native_mention INTEGER NOT NULL DEFAULT 0')
            db.execute('''CREATE TABLE IF NOT EXISTS summary_command_cursors(
                chat_id INTEGER PRIMARY KEY,epoch TEXT NOT NULL,after_seq INTEGER NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS reader_quote_checks(
                queued_seq INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,client_id TEXT NOT NULL,
                epoch TEXT NOT NULL,after_seq INTEGER NOT NULL,started REAL NOT NULL,
                text_sha256 TEXT NOT NULL,target_server_id TEXT NOT NULL,
                source_seq INTEGER,reply_server_id TEXT,confirmed_at REAL,
                UNIQUE(epoch,chat_id,reply_server_id))''')

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    def send_text(self, chat, text, **kwargs):
        # Keep the original guarded UI sender. A pre-send source watermark
        # only permits independent confirmation; it never authorizes a retry.
        anchor=None
        if type(chat) is int and isinstance(text,str) and kwargs.get('client_id'):
            try:
                tail=self.request('/v1/stream',{'chat':chat,'after':'tail','limit':1})
                if (type(tail['watermark']) is int and 0<=tail['watermark']<STRIDE
                    and re.fullmatch(r'[a-f0-9]{32}',tail['epoch'])
                    and math.isfinite(float(tail['cutover_at']))
                    and abs(self.clock()-float(tail['cutover_at']))<=5):anchor=tail
            except Exception:pass
        mentions=tuple(kwargs['mentions']) if kwargs.get('mentions') else ()
        if mentions:
            kwargs['mentions']=mentions
        queued=self.delegate.send_text(chat,text,**kwargs)
        if anchor and type(getattr(queued,'seq',None)) is int and getattr(queued,'delivery_status',None)=='pending':
            try:
                created=datetime.fromisoformat(queued.timestamp.replace('Z','+00:00'))
                if (created.tzinfo is not None and float(anchor['cutover_at'])-2<=created.timestamp()<=self.clock()+2
                    and getattr(queued,'chat_id',None)==chat and getattr(queued,'client_id',None)==kwargs['client_id']):
                    display_text=' '.join([*('@'+' '.join(name.split()) for name in mentions),text])
                    with self.db() as db:
                        db.execute('INSERT OR IGNORE INTO reader_send_checks(queued_seq,chat_id,client_id,epoch,after_seq,started,text_sha256,native_mention) VALUES(?,?,?,?,?,?,?,?)',
                            (queued.seq,chat,kwargs['client_id'],anchor['epoch'],anchor['watermark'],float(anchor['cutover_at']),send_digest(display_text,bool(mentions)),int(bool(mentions))))
            except (AttributeError,TypeError,ValueError,sqlite3.Error):pass
        return queued

    def _source_confirmation(self, anchor, submitted_at=None):
        # A summary can stay in the native queue across a login outage.
        start=math.ceil(anchor['started'])
        end=anchor['started']+180
        observed_start=anchor['started']
        observed_end=self.clock()+2
        if submitted_at is not None:
            start=max(start,submitted_at-180)
            end=submitted_at+180
            observed_start=max(observed_start,submitted_at-2)
            observed_end=min(observed_end,submitted_at+60)
        after=anchor['after_seq'];upper=None;matches=[]
        for _ in range(5):
            page=self.request('/v1/stream',{'chat':anchor['chat_id'],'after':after,'limit':200})
            if page['epoch']!=anchor['epoch']:return None
            if upper is None:
                upper=page['watermark']
                if type(upper) is not int or not anchor['after_seq']<=upper<STRIDE:return None
            previous=after
            for row in page['messages']:
                seq=row.get('seq')
                if type(seq) is not int or seq<=previous or row.get('chat_id')!=anchor['chat_id']:return None
                previous=seq
                if seq>upper:break
                at=float(row['source_at']);observed=float(row['observed_at'])
                if not math.isfinite(at) or not math.isfinite(observed):return None
                if (type(row.get('is_self')) is int and row['is_self']==1 and row.get('msg_type')==1
                    and re.fullmatch(r'[1-9]\d{0,20}',str(row.get('server_id') or ''))
                    and start<=at<=end
                    and observed_start<=observed<=observed_end
                    and abs(at-observed)<=180
                    and isinstance(row.get('content'),str)
                    and send_digest(row['content'],anchor['native_mention'])==anchor['text_sha256']):
                    matches.append(row)
            next_after=page.get('next_after')
            if next_after is None:break
            if type(next_after) is not int or not after<next_after<=previous:return None
            if next_after>=upper:break
            after=next_after
        else:return None
        return matches[0] if len(matches)==1 else None

    def wait_delivery(self, message, *, timeout=30.0):
        receipt=self.delegate.wait_delivery(message,timeout=timeout)
        if getattr(receipt,'delivery_status',None)!='unverified':return receipt
        with self.db() as db:
            found=db.execute('SELECT * FROM reader_send_checks WHERE queued_seq=?',(receipt.seq,)).fetchone()
        if not found:return receipt
        anchor=dict(found)
        if (receipt.seq!=message.seq or receipt.chat_id!=anchor['chat_id']
            or receipt.client_id!=anchor['client_id'] or receipt.direction!='outgoing'
            or receipt.message_type!='text' or not isinstance(receipt.content,str)
            or send_digest(receipt.content,anchor['native_mention'])!=anchor['text_sha256']):return receipt
        with self.db() as db:db.execute('UPDATE reader_send_checks SET ui_status=? WHERE queued_seq=?',(receipt.delivery_status,receipt.seq))
        confirmed=anchor['source_seq'] is not None
        if not confirmed:
            with self.db() as db:
                overlap=db.execute('SELECT 1 FROM reader_send_checks WHERE queued_seq<? AND chat_id=? AND epoch=? AND text_sha256=? AND started>=? AND source_seq IS NULL LIMIT 1',
                    (receipt.seq,anchor['chat_id'],anchor['epoch'],anchor['text_sha256'],anchor['started']-180)).fetchone()
            if overlap:return receipt
        # Bounded post-send checks read the event-fed archive, never reconcile
        # raw databases and never run while idle.
        if not confirmed:
            for delay in (0,.25,.5,1,2):
                if not 0<=self.clock()-anchor['started']<=180:break
                if delay:self.sleeper(delay)
                if not 0<=self.clock()-anchor['started']<=180:break
                try:row=self._source_confirmation(anchor)
                except Exception:break
                if row:
                    try:
                        with self.db() as db:
                            db.execute('UPDATE reader_send_checks SET ui_status=?,source_seq=?,server_id=?,confirmed_at=? WHERE queued_seq=?',
                                (receipt.delivery_status,row['seq'],str(row['server_id']),self.clock(),receipt.seq))
                        confirmed=True
                    except sqlite3.Error:pass
                    break
        if not confirmed:return receipt
        if is_dataclass(receipt):return replace(receipt,delivery_status='sent',verified=True,delivery_error=None)
        return SimpleNamespace(**{**vars(receipt),'delivery_status':'sent','verified':True,'delivery_error':None})

    def confirmed_send_reference(self, receipt):
        """Return a Reader-proven native ID for one already sent text message.

        The Bowxt queue sequence is only a lookup key. A native reference is
        available only after the event-fed archive independently identifies
        exactly one outgoing message in the same chat after the send anchor.
        """
        summary=str(getattr(receipt,'client_id','') or '').startswith('groupdesk-summary-')
        statuses=('sent','unverified') if summary else ('sent',)
        if getattr(receipt,'delivery_status',None) not in statuses:return None
        with self.db() as db:
            found=db.execute('SELECT * FROM reader_send_checks WHERE queued_seq=?',(getattr(receipt,'seq',None),)).fetchone()
        if not found:return None
        anchor=dict(found)
        if (receipt.chat_id!=anchor['chat_id'] or receipt.client_id!=anchor['client_id']
            or receipt.direction!='outgoing' or receipt.message_type!='text'
            or not isinstance(receipt.content,str)
            or send_digest(receipt.content,anchor['native_mention'])!=anchor['text_sha256']):return None
        if anchor['source_seq'] is None:
            submitted_at=None
            if summary:
                try:
                    submitted=datetime.fromisoformat(receipt.timestamp.replace('Z','+00:00'))
                    if submitted.tzinfo is None:return None
                    submitted_at=submitted.timestamp()
                except (AttributeError,TypeError,ValueError):return None
                if not anchor['started']-2<=submitted_at<=self.clock()+2:return None
            with self.db() as db:
                overlap=db.execute('SELECT 1 FROM reader_send_checks WHERE queued_seq<? AND chat_id=? AND epoch=? AND text_sha256=? AND started>=? AND source_seq IS NULL LIMIT 1',
                    (receipt.seq,anchor['chat_id'],anchor['epoch'],anchor['text_sha256'],anchor['started']-180)).fetchone()
            if overlap:return None
            for delay in ((0,) if summary else (0,.25,.5,1,2)):
                if not summary and not 0<=self.clock()-anchor['started']<=180:break
                if delay:self.sleeper(delay)
                try:row=self._source_confirmation(anchor,submitted_at) if summary else self._source_confirmation(anchor)
                except Exception:return None
                if row:
                    try:
                        with self.db() as db:
                            db.execute('UPDATE reader_send_checks SET source_seq=?,server_id=?,confirmed_at=? WHERE queued_seq=? AND source_seq IS NULL',
                                (row['seq'],str(row['server_id']),self.clock(),receipt.seq))
                    except sqlite3.Error:return None
                    break
            with self.db() as db:
                found=db.execute('SELECT * FROM reader_send_checks WHERE queued_seq=?',(receipt.seq,)).fetchone()
            anchor=dict(found) if found else {}
        if (type(anchor.get('source_seq')) is not int or anchor['source_seq']<=0
            or not re.fullmatch(r'[1-9]\d{0,20}',str(anchor.get('server_id') or ''))
            or anchor.get('confirmed_at') is None):return None
        return {'epoch':anchor['epoch'],'seq':anchor['source_seq'],'server_id':anchor['server_id'],
            'confirmed_at':datetime.fromtimestamp(anchor['confirmed_at'],timezone.utc).isoformat()}

    def summary_command_page(self, chat_id):
        """Read one bounded Reader page; the caller ACKs rows after processing."""
        with self.db() as db:
            cursor=db.execute('SELECT * FROM summary_command_cursors WHERE chat_id=?',(chat_id,)).fetchone()
        if cursor is None:
            tail=self.request('/v1/stream',{'chat':chat_id,'after':'tail','limit':1})
            with self.db() as db:
                db.execute('INSERT OR IGNORE INTO summary_command_cursors VALUES(?,?,?)',(chat_id,tail['epoch'],tail['watermark']))
            return None,[]
        page=self.request('/v1/stream',{'chat':chat_id,'after':cursor['after_seq'],'limit':100})
        if page['epoch']!=cursor['epoch']:
            tail=self.request('/v1/stream',{'chat':chat_id,'after':'tail','limit':1})
            with self.db() as db:
                db.execute('UPDATE summary_command_cursors SET epoch=?,after_seq=? WHERE chat_id=?',(tail['epoch'],tail['watermark'],chat_id))
            return None,[]
        previous=cursor['after_seq'];rows=[]
        for row in page['messages']:
            seq=row.get('seq')
            if type(seq) is not int or not previous<seq<=page['watermark'] or row.get('chat_id')!=chat_id:
                raise ReaderUnavailable('Invalid command stream order or group')
            rows.append(row);previous=seq
        return page['epoch'],rows

    def ack_summary_command(self, chat_id, epoch, seq):
        with self.db() as db:
            changed=db.execute('UPDATE summary_command_cursors SET after_seq=? WHERE chat_id=? AND epoch=? AND after_seq<?',
                (seq,chat_id,epoch,seq)).rowcount
        if changed!=1:raise ReaderUnavailable('Command cursor changed before ACK')

    def send_native_quote(self, chat_id, target_server_id, target_text, text, *, client_id):
        if (type(chat_id) is not int or not re.fullmatch(r'[1-9]\d{0,20}',str(target_server_id))
            or not isinstance(target_text,str) or not target_text.strip()
            or not isinstance(text,str) or not text.strip()):raise ValueError('Invalid native quote target')
        target=self.request('/v1/reference',{'chat':chat_id,'server_id':str(target_server_id)})
        if (not isinstance(target.get('target'),dict)
            or target['target'].get('content')!=target_text.strip()
            or target['target'].get('unique_text') is not True
            or target['target'].get('server_id')!=str(target_server_id)):
            raise ReaderUnavailable('Native quote target is missing or ambiguous')
        tail=self.request('/v1/stream',{'chat':chat_id,'after':'tail','limit':1})
        if (type(tail['watermark']) is not int or not re.fullmatch(r'[a-f0-9]{32}',tail['epoch'])
            or abs(self.clock()-float(tail['cutover_at']))>5):raise ReaderUnavailable('Reader quote anchor unavailable')
        sender=getattr(self.delegate,'send_native_quote',None)
        if not callable(sender):raise ReaderUnavailable('Native quote sender unavailable')
        queued=sender(chat_id,str(target_server_id),target_text,text,client_id=client_id)
        if (type(getattr(queued,'seq',None)) is int and queued.chat_id==chat_id
            and queued.client_id==client_id and queued.delivery_status=='pending'):
            with self.db() as db:
                db.execute('INSERT OR IGNORE INTO reader_quote_checks(queued_seq,chat_id,client_id,epoch,after_seq,started,text_sha256,target_server_id) VALUES(?,?,?,?,?,?,?,?)',
                    (queued.seq,chat_id,client_id,tail['epoch'],tail['watermark'],float(tail['cutover_at']),hashlib.sha256(text.strip().encode()).hexdigest(),str(target_server_id)))
        return queued

    def confirmed_native_quote(self, receipt, target_server_id):
        if getattr(receipt,'delivery_status',None) not in ('sent','unverified'):return None
        with self.db() as db:
            found=db.execute('SELECT * FROM reader_quote_checks WHERE queued_seq=?',(getattr(receipt,'seq',None),)).fetchone()
        if not found:return None
        anchor=dict(found)
        if (receipt.chat_id!=anchor['chat_id'] or receipt.client_id!=anchor['client_id']
            or receipt.direction!='outgoing' or receipt.message_type!='text'
            or anchor['target_server_id']!=str(target_server_id)
            or not isinstance(receipt.content,str)
            or hashlib.sha256(receipt.content.strip().encode()).hexdigest()!=anchor['text_sha256']):return None
        if anchor['source_seq'] is not None:return {'seq':anchor['source_seq'],'server_id':anchor['reply_server_id']}
        for delay in (0,.25,.5,1,2):
            if not 0<=self.clock()-anchor['started']<=180:break
            if delay:self.sleeper(delay)
            try:
                after=anchor['after_seq'];upper=None;matches=[]
                for _ in range(5):
                    page=self.request('/v1/stream',{'chat':anchor['chat_id'],'after':after,'limit':200})
                    if page['epoch']!=anchor['epoch']:return None
                    if upper is None:upper=page['watermark']
                    previous=after
                    for row in page['messages']:
                        seq=row.get('seq')
                        if type(seq) is not int or seq<=previous or row.get('chat_id')!=anchor['chat_id']:return None
                        previous=seq
                        if seq>upper:break
                        if (row.get('is_self')==1 and row.get('msg_type')==49
                            and isinstance(row.get('reference'),dict)
                            and row['reference'].get('kind')=='text_reply'
                            and str(row['reference'].get('server_id'))==anchor['target_server_id']
                            and isinstance(row.get('content'),str)
                            and hashlib.sha256(row['content'].strip().encode()).hexdigest()==anchor['text_sha256']
                            and re.fullmatch(r'[1-9]\d{0,20}',str(row.get('server_id') or ''))
                            and anchor['started']<=float(row['observed_at'])<=self.clock()+2
                            and math.ceil(anchor['started'])<=float(row['source_at'])<=anchor['started']+180
                            and abs(float(row['source_at'])-float(row['observed_at']))<=180):matches.append(row)
                    next_after=page.get('next_after')
                    if next_after is None or next_after>=upper:break
                    if type(next_after) is not int or not after<next_after<=previous:return None
                    after=next_after
                else:return None
            except Exception:return None
            if len(matches)>1:return None
            if len(matches)==1:
                row=matches[0]
                try:
                    with self.db() as db:
                        db.execute('UPDATE reader_quote_checks SET source_seq=?,reply_server_id=?,confirmed_at=? WHERE queued_seq=? AND source_seq IS NULL',
                            (row['seq'],str(row['server_id']),self.clock(),receipt.seq))
                except sqlite3.Error:return None
                return {'seq':row['seq'],'server_id':str(row['server_id'])}
        return None

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def request(self, route, query, *, timeout=20):
        try:
            token = self.token_file.read_text().strip()
            if not re.fullmatch(r'[a-f0-9]{64}', token):
                raise ReaderUnavailable('Reader token unavailable')
            request = urllib.request.Request(self.url+route+'?'+urllib.parse.urlencode(query),
                headers={'Authorization':'Bearer '+token,'Accept':'application/json'})
            with urllib.request.build_opener(NoRedirect()).open(request,timeout=timeout) as response:
                body = response.read(4_000_001)
            if len(body)>4_000_000:
                raise OverflowError('Source response too large')
            value = json.loads(body)
            if route=='/v1/status' and value.get('ok') is True:value={**value,'messages':[]}
            if not re.fullmatch(r'[a-f0-9]{32}', value.get('epoch','')) or not isinstance(value.get('messages'),list):
                raise ReaderUnavailable('Invalid source contract')
            checked = float(value['last_checked'])
            if not math.isfinite(checked) or not -15 <= self.clock()-checked < 30:
                raise ReaderUnavailable('Source snapshot stale')
            self.source_status = {'source':'chatlog-keeper','connected':True,'checked_at':self.clock(),'source_checked_at':checked}
            return value
        except urllib.error.HTTPError as exc:
            self.source_status.update(connected=False,error='reader_http_'+str(exc.code))
            if exc.code == 413:
                raise OverflowError('Source window too large') from None
            raise ReaderUnavailable('Reader rejected request') from None
        except OverflowError:
            raise
        except Exception:
            self.source_status.update(connected=False,error='reader_unavailable')
            raise ReaderUnavailable('Reader unavailable') from None

    def cursor(self, chat, reset=False):
        with self.db() as db:
            row = db.execute('SELECT * FROM reader_cursors WHERE chat_id=?',(chat,)).fetchone()
        if row and not reset:
            return dict(row)
        tail = self.request('/v1/stream', {'chat':chat,'after':'tail','limit':1})
        after,cutover = tail['watermark'],tail['cutover_at']
        if type(after) is not int or not 0 <= after < STRIDE or not math.isfinite(float(cutover)):
            raise ReaderUnavailable('Invalid initial watermark')
        with self.db() as db:
            db.execute('INSERT INTO reader_cursors(chat_id,epoch,after_seq,cutover) VALUES(?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET epoch=excluded.epoch,after_seq=excluded.after_seq,cutover=excluded.cutover,pending_seq=NULL,retry_until=0',
                (chat,tail['epoch'],after,cutover))
        return {'chat_id':chat,'epoch':tail['epoch'],'after_seq':after,'cutover':cutover,'pending_seq':None,'retry_until':0}

    def namespace(self,epoch):
        if epoch not in self.namespaces:
            with self.db() as db:
                db.execute('INSERT OR IGNORE INTO reader_epochs(epoch) VALUES(?)',(epoch,))
                number=db.execute('SELECT id FROM reader_epochs WHERE epoch=?',(epoch,)).fetchone()[0]
            value=OFFSET+number*STRIDE
            if value+STRIDE>=2**53:
                raise ReaderUnavailable('Reader namespace exhausted')
            self.namespaces[epoch]=value
        return self.namespaces[epoch]

    def reply_member(self, chat_id, source_seq):
        number, seq = divmod(source_seq - OFFSET, STRIDE)
        if number <= 0 or seq <= 0:
            return None
        with self.db() as db:
            row = db.execute('SELECT epoch FROM reader_epochs WHERE id=?', (number,)).fetchone()
        if not row:
            return None
        epoch = row['epoch']
        value = self.request('/v1/reply-member', {'chat': chat_id, 'epoch': epoch, 'seq': seq}, timeout=3)
        if value['epoch'] != epoch:
            return None
        return value.get('member')

    def message(self, row, chat, epoch, live=False):
        seq = row.get('seq')
        if type(seq) is not int or not 0<seq<STRIDE or row.get('chat_id')!=chat or row.get('is_self') not in (0,1):
            raise ReaderUnavailable('Cross-group or invalid source record')
        timestamp,observed = float(row['source_at']),float(row['observed_at'])
        if not math.isfinite(timestamp) or timestamp<=0 or not math.isfinite(observed) or observed<=0:
            raise ReaderUnavailable('Invalid original timestamp')
        text,sender,sender_id = row['content'],row.get('sender'),row.get('sender_id')
        if not isinstance(text,str) or sender is not None and not isinstance(sender,str):
            raise ReaderUnavailable('Invalid message data')
        if live and not sender and sender_id:
            sender = '昵称未同步-'+hashlib.sha256(str(sender_id).encode()).hexdigest()[:8]
        reference=row.get('reference');quoted=(row.get('msg_type')==49 and isinstance(reference,dict) and reference.get('kind')=='text_reply')
        quoted_bot=bool(quoted and reference.get('is_bot') is True and re.fullmatch(r'[1-9]\d{0,20}',str(reference.get('server_id') or '')))
        if live and quoted_bot and isinstance(reference.get('bot_text'),str):text+='\n引用 当前机器人 的消息：\n'+reference['bot_text'][:600]
        own = bool(row['is_self'])
        return SimpleNamespace(seq=self.namespace(epoch)+seq,source_seq=seq,chat_id=chat,content=text,
            sender=sender,sender_id=sender_id,message_type='text' if row['msg_type']==1 or quoted else 'media',
            timestamp=datetime.fromtimestamp(timestamp,timezone.utc).isoformat(),
            observed_at=datetime.fromtimestamp(observed,timezone.utc).isoformat(),
            direction='outgoing' if own else 'incoming' if sender_id else 'unknown',
            is_at_me=quoted_bot and not own,source_kind='wechat_database',
            client_id='groupdesk-summary-native' if row.get('is_summary') else None,
            delivery_status='sent' if own and row.get('server_id') else 'observed' if not own else 'unknown')

    def claim(self, *, chat_ids=(),limit=4,lease_seconds=120,timeout=3,require_sender=True,require_at_me=False,replay_existing=False):
        if replay_existing or require_at_me:
            raise ValueError('Live database ingress never replays history')
        deliveries = []
        for chat in sorted(set(map(int,chat_ids))):
            if len(deliveries)>=limit:
                break
            cursor = self.cursor(chat)
            if self.clock()<cursor['retry_until']:
                continue
            page = self.request('/v1/stream', {'chat':chat,'after':cursor['after_seq'],'limit':200})
            if page['epoch']!=cursor['epoch']:
                self.cursor(chat,reset=True)
                continue
            previous = cursor['after_seq']
            for row in page['messages']:
                message = self.message(row,chat,page['epoch'],live=True)
                if message.source_seq<=previous:
                    raise ReaderUnavailable('Source pagination did not advance')
                previous = message.source_seq
                stale = datetime.fromisoformat(message.timestamp).timestamp()<cursor['cutover']
                eligible = message.direction=='incoming' and message.message_type=='text' and not stale
                eligible = eligible and (not require_sender or bool(message.sender)) and not require_at_me
                if not eligible:
                    with self.db() as db:
                        db.execute('UPDATE reader_cursors SET after_seq=?,pending_seq=NULL,retry_until=0 WHERE chat_id=? AND epoch=?', (message.source_seq,chat,cursor['epoch']))
                    continue
                with self.db() as db:
                    db.execute('UPDATE reader_cursors SET pending_seq=? WHERE chat_id=? AND epoch=?',(message.source_seq,chat,cursor['epoch']))
                deliveries.append(SimpleNamespace(consumer=self.consumer,message=message,reader_epoch=cursor['epoch']))
                # Exactly one unacknowledged record per group: later successes
                # cannot jump over a failed earlier message.
                break
        return deliveries

    def finish(self, delivery, acknowledged, retry_delay=10):
        if delivery.consumer!=self.consumer:
            raise ValueError('Wrong reader consumer')
        message=delivery.message
        with self.db() as db:
            row=db.execute('SELECT * FROM reader_cursors WHERE chat_id=?',(message.chat_id,)).fetchone()
            if not row or row['epoch']!=delivery.reader_epoch or row['pending_seq']!=message.source_seq:
                raise ValueError('Stale or unordered reader delivery')
            if acknowledged:
                db.execute('UPDATE reader_cursors SET after_seq=?,pending_seq=NULL,retry_until=0 WHERE chat_id=?',(message.source_seq,message.chat_id))
            else:
                db.execute('UPDATE reader_cursors SET retry_until=? WHERE chat_id=?',(self.clock()+max(1,min(60,float(retry_delay))),message.chat_id))

    def ack(self, delivery):
        self.finish(delivery,True)

    def nack(self, delivery, _reason, retry_delay=10):
        self.finish(delivery,False,retry_delay)

    def reset_live_cursors(self, chat_ids):
        # Resuming one account starts at its current tail. The archive, epoch,
        # send evidence and other robot instances are never changed.
        anchors=[]
        for chat in chat_ids:
            tail=self.request('/v1/stream',{'chat':int(chat),'after':'tail','limit':1})
            if type(tail.get('watermark')) is not int or not 0<=tail['watermark']<STRIDE:
                raise ReaderUnavailable('Invalid resumption tail')
            anchors.append((int(chat),tail))
        with self.db() as db:
            for chat,tail in anchors:
                db.execute('INSERT INTO reader_cursors(chat_id,epoch,after_seq,cutover,pending_seq,retry_until) VALUES(?,?,?,?,NULL,0) ON CONFLICT(chat_id) DO UPDATE SET epoch=excluded.epoch,after_seq=excluded.after_seq,cutover=excluded.cutover,pending_seq=NULL,retry_until=0',
                    (chat,tail['epoch'],tail['watermark'],float(tail['cutover_at'])))

    def summary_plan(self, chat, *, duration_seconds, until=None):
        identifier=int(chat.id if hasattr(chat,'id') else chat)
        end=until or datetime.now(timezone.utc)
        if end.tzinfo is None or not 0<float(duration_seconds)<=31*86400:
            raise ValueError('Invalid history window')
        start=end-timedelta(seconds=float(duration_seconds))
        value=self.request('/v1/history/stats',{'chat':identifier,'start':start.timestamp(),'end':end.timestamp()})
        for field in ('count','text_chars','max_text_chars','through'):
            if type(value.get(field)) is not int or value[field]<0:raise ReaderUnavailable('Invalid source statistics')
        if value['through']>=STRIDE:raise ReaderUnavailable('Invalid source snapshot')
        average=value['text_chars']/max(1,value['count'])+120
        limit=max(1,min(200,int(45000/average)))
        return {k:value[k] for k in ('epoch','through','count','text_chars','max_text_chars')} | {
            'chat_id':identifier,'start':start.timestamp(),'end':end.timestamp(),
            'page_limit':limit,'planned_batches':math.ceil(value['count']/limit)}

    def summary_pages(self, chat, plan):
        identifier=int(chat.id if hasattr(chat,'id') else chat)
        if identifier!=plan['chat_id']:raise ReaderUnavailable('Cross-group summary plan')
        after=count=characters=0
        while True:
            page=self.request('/v1/history',{'chat':identifier,'start':plan['start'],'end':plan['end'],
                'after':after,'limit':plan['page_limit'],'through':plan['through'],'summary':1})
            if page['epoch']!=plan['epoch']:raise ReaderUnavailable('Source account changed')
            result=[];previous=after
            for row in page['messages']:
                message=self.message(row,identifier,page['epoch'])
                if not previous<message.source_seq<=plan['through'] or not plan['start']<=float(row['source_at'])<plan['end']:
                    raise ReaderUnavailable('Invalid summary page')
                if row.get('is_summary') or row['is_self'] and not row.get('server_id'):
                    raise ReaderUnavailable('Unexpected summary source record')
                previous=message.source_seq;count+=1;characters+=len(message.content);result.append(message)
            if count>plan['count'] or characters>plan['text_chars']:raise ReaderUnavailable('Source statistics changed')
            if result:yield result
            following=page.get('next_after')
            if following is None:break
            if type(following) is not int or not after<following==previous<=plan['through']:
                raise ReaderUnavailable('Summary pagination did not advance')
            after=following
        if count!=plan['count'] or characters!=plan['text_chars']:
            raise ReaderUnavailable('Summary snapshot changed or incomplete')

    def get_history(self, chat, *, duration_seconds, until=None):
        identifier=int(chat.id if hasattr(chat,'id') else chat)
        end=until or datetime.now(timezone.utc)
        if end.tzinfo is None or not 0<float(duration_seconds)<=31*86400:
            raise ValueError('Invalid history window')
        start=end-timedelta(seconds=float(duration_seconds))
        after,epoch,result,size=0,None,[],0
        while True:
            page=self.request('/v1/history',{'chat':identifier,'start':start.timestamp(),'end':end.timestamp(),'after':after,'limit':200})
            if epoch and page['epoch']!=epoch:
                raise ReaderUnavailable('Source account changed during history read')
            epoch=page['epoch']
            for row in page['messages']:
                message=self.message(row,identifier,page['epoch'])
                if not start.timestamp()<=float(row['source_at'])<end.timestamp():
                    raise ReaderUnavailable('History escaped requested window')
                if message.source_seq<=after:
                    raise ReaderUnavailable('History did not advance')
                result.append(message);size+=len(message.content.encode())
                if len(result)>5000 or size>1_200_000:
                    raise OverflowError('Summary source too large')
            next_after=page.get('next_after')
            if next_after is None:
                return result
            if type(next_after) is not int or next_after<=after:
                raise ReaderUnavailable('History pagination did not advance')
            after=next_after

def attach_reader(delegate,state):
    url=os.environ.get('CHATLOG_READER_URL','').strip()
    return ReaderAgent(delegate,state,url,os.environ.get('CHATLOG_READER_TOKEN_FILE','/reader-client/api-token')) if url else delegate

if __name__=='__main__':
    arguments=__import__('sys').argv[1:]
    if os.environ.get('CHATLOG_READER_URL') and arguments and arguments[0] in {'prepare','recovery'}:
        state=Path(os.environ.get('BRIDGE_STATE','/state'))
        agent=attach_reader(SimpleNamespace(consumer='maibot-gt'),state)
        groups=json.loads((state/'groups.json').read_text()).values()
        if arguments==['prepare']:
            for group in groups:agent.cursor(int(group['chat_id']))
            print(json.dumps({'reader_cursors_prepared':True}))
        elif arguments[0]=='recovery' and len(arguments)==2:
            end=datetime.fromtimestamp(float(arguments[1]),timezone.utc)
            rows=[]
            for group in groups:
                for message in agent.get_history(int(group['chat_id']),duration_seconds=12*3600,until=end):
                    if message.direction=='incoming' and message.message_type=='text' and message.sender:
                        rows.append({'seq':message.seq,'chat_id':str(message.chat_id),'sender':message.sender,'content':message.content,
                            'message_type':'text','direction':'incoming','source_at':datetime.fromisoformat(message.timestamp).timestamp(),'is_at_me':False})
            print(json.dumps({'rows':rows},ensure_ascii=False))
        else:raise SystemExit('Invalid reader maintenance command')
    else:
        raise SystemExit('Use prepare with the configured reader')
