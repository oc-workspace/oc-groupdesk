"""Group-isolated contexts with shared admission, delivery and token quotas.

Only pending/recent context contains chat text. Metrics contain counts only.
All decisions and reservations use SQLite BEGIN IMMEDIATE across containers.
"""
from contextlib import contextmanager
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import hashlib
import json
import re
import sqlite3
import time
import uuid
import groupdesk_runtime as gd
import latency
import reply_limits
import reply_frequency as frequency
import newcomer_welcome as welcome
from food_participation import FOOD_TOPIC, authored_text, combination, continuation, rules_for, validate_rules, EXIT

# Keep the original name and share aliases with the transport mention marker.
# A short Latin alias must not match the start of a longer word such as 小Team.
from bot_names import NAME, scoped_names
QUESTION = re.compile(r'[?？]|怎么|如何|建议|请教|求助|有人知道|帮忙|怎么看')
ARTICLE = re.compile(r'写.{0,8}(文章|长文|文案)|详细(解释|说明|分析)|展开说')
SOCIAL = re.compile(
    r'终于|搞定|拿下|报喜|好消息|第一[笔单个]|收到.{0,8}(付款|offer)|上岸|升职|毕业|生日'
    r'|好累|累坏|有点累|压力好大|焦虑|沮丧|心情不好|不敢开口|紧张'
    r'|笑死|绷不住|冷笑话|段子|翻车|离谱|乌龙|趣事'
    r'|\b(finally|good news|first (customer|sale|payment)|passed my|got (an? )?offer|'
    r'exhausted|stressed|rough day|funny|hilarious|plot twist)\b'
    r'|合格しました|やった|嬉しい|緊張します|疲れた', re.I)
FAST_BLOCK = re.compile(
    r'分析|解释|比较|对比|建议|方案|规划|总结|查询|查找|搜索|调查|写.{0,6}(文章|文案|代码|计划)'
    r'|翻译|排查|计算|证明|推荐|预测|评价|看法|观点|意义|价值|优缺点|为什么|怎么|如何|详细|展开'
    r'|\b(analy[sz]e|compare|explain|research|search|write|translate|debug|calculate|recommend|why|how)\b',
    re.I,
)
FAST_KNOWN = re.compile(
    r'(在吗|你好|您好|早上好|早安|下午好|晚上好|晚安|谢谢|感谢|辛苦了|恭喜|你好吗|吃饭了吗'
    r'|收到|好的|好呀|可以|没问题|笑死|哈哈+|好久不见|你是谁|hello|hi|thanks|thank you)[!！?？。~～…]*',
    re.I,
)
GREETING = re.compile(r'(?:在吗|你好|您好|早上好|早安|下午好|晚上好|晚安|谢谢|感谢|辛苦了|恭喜|收到|好的|好呀|没问题|hello|hi|thanks|thank you|good morning|good evening|good night|こんにちは|こんばんは|おはよう|ありがとう)[!！?？。~～…]*',re.I)
SUMMON = re.compile(r'(?:说说话|说句话|冒个泡|吱一声|出来聊聊|出来说句话|在不在|起床了[ ,，]*说句话|say something|say hi|お話ししよう)[!！?？。~～…]*',re.I)
REMINDER = re.compile(r'(?:说说话|说句话|冒个泡|吱一声|在吗|还在吗|在不在|收到吗|等你回复|怎么还没回复|怎么不说话|怎么还不回复|(?:这是)?又?罢工了|还没回复吗|are you there|still there|any response)[!！?？。~～…]*',re.I)


def reminder_candidate(text):
    return '\n' not in text and bool(REMINDER.fullmatch(addressless(text)))


def addressless(text):
    return re.sub(r'^[\s,，:：@]+|[\s,，:：@]+$','',NAME.sub('',text))


def greeting_candidate(text):
    visible=addressless(text)
    return '\n' not in text and bool(GREETING.fullmatch(visible) or SUMMON.fullmatch(visible))


def candidate(text):
    """Cheap eligibility only; the planner still decides whether to speak."""
    if len(text) >= 4 and QUESTION.search(text):
        return 'question'
    if len(text) >= 4 and SOCIAL.search(text):
        return 'social'
    return None


def validate_topics(config):
    groups=config.get('group_priority_topics',{})
    if not isinstance(groups,dict) or len(groups)>10:
        raise ValueError('invalid_group_priority_topics')
    for chat,topics in groups.items():
        if not isinstance(chat,str) or not chat.isdecimal() or not isinstance(topics,list) or len(topics)>16:
            raise ValueError('invalid_group_priority_topics')
        names=set()
        for topic in topics:
            if not isinstance(topic,dict):raise ValueError('invalid_priority_topic')
            name=topic.get('name');words=topic.get('keywords')
            if (not isinstance(name,str) or not 1<=len(name)<=32 or '\n' in name or name in names
                    or not isinstance(words,list) or not 1<=len(words)<=512
                    or not isinstance(topic.get('detailed',False),bool)
                    or any(not isinstance(w,str) or not 2<=len(w)<=64 or w!=w.strip() or '\n' in w for w in words)):
                raise ValueError('invalid_priority_topic')
            names.add(name)
    validate_rules(config)


@lru_cache(maxsize=4096)
def topic_pattern(word):
    # Owner-configured literal terms, never executable regular expressions.
    # Common English compounds accept spaces and typographic hyphens alike:
    # text to speech / text-to-speech, split tunneling / split-tunneling.
    body=r'[\s\-\u2010-\u2015]+'.join(re.escape(part) for part in re.split(r'[\s\-\u2010-\u2015]+',word))
    left=r'(?<![A-Za-z0-9_])' if re.match(r'[A-Za-z0-9_]',word) else ''
    right=r'(?![A-Za-z0-9_])' if re.search(r'[A-Za-z0-9_]$',word) else ''
    return re.compile(left+body+right,re.I)


def priority_topics(config,chat_id,text):
    """Cheap group-scoped eligibility, not a promise or quota bypass."""
    if gd.profile(config,chat_id) is not None:return gd.topics(config,chat_id,text)
    topics=config.get('group_priority_topics',{}).get(str(chat_id),[])
    if not topics:return []
    visible=re.sub(r'https?://\S+','',text,flags=re.I)
    visible=re.sub(r'```.*?(?:```|$)','',visible,flags=re.S)
    visible='\n'.join(line for line in visible.splitlines() if not line.lstrip().startswith('>')).strip()
    ordinary=len(visible)>=6 and not re.fullmatch(r'[“\"「].*[”\"」]',visible,flags=re.S)
    return [topic['name'] for topic in topics if
            (food_signal(config,chat_id,text) if topic['name']==FOOD_TOPIC and rules_for(config,chat_id)
             else ordinary and any(topic_pattern(word).search(visible) for word in topic['keywords']))]


def food_signal(config,chat_id,text):
    if not rules_for(config,chat_id):return ''
    visible=authored_text(text)
    if len(visible)<2:return ''
    # Explicitly leaving the food conversation must not seed a new anchor.
    if re.search(r'不聊(?:吃的|美食|菜|食物)|别聊(?:吃的|美食)|stop talking about food',visible,re.I):return ''
    topic=next(t for t in config['group_priority_topics'][str(chat_id)] if t['name']==FOOD_TOPIC)
    if any(topic_pattern(word).search(visible) for word in topic['keywords']):return 'explicit'
    return 'combination' if combination(visible) else ''


def fast_candidate(text, direct):
    """Conservative local gate for an obviously complete short message."""
    if not direct or '\n' in text or 'http://' in text.lower() or 'https://' in text.lower():
        return False
    visible=addressless(text)
    if not 2 <= len(visible) <= 60 or ARTICLE.search(visible) or FAST_BLOCK.search(visible):
        return False
    if re.search(r'[`{}\[\]<>]|```',visible):
        return False
    return bool(FAST_KNOWN.fullmatch(visible) or re.search(r'[。！？!?~～…]$',visible))


def settings():
    import os
    result=json.loads(Path(os.environ['GROUPDESK_POLICY_DEFAULTS']).read_text())
    managed=gd.load_profiles()
    connection=json.loads(gd.CONNECTION.read_text())
    result['managed_groups']={str(chat):(managed or {}).get(str(chat),{'enabled':False,'valid_until':0,'revision':'not-applied'}) for chat in connection['groups']}
    return result


class Denied(Exception):
    pass


class Policy:
    def __init__(self, directory, config=None, clock=time.time):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / 'limits.sqlite3'
        self.cfg = config or settings()
        validate_topics(self.cfg)
        self.clock = clock
        with self.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS observed(seq INTEGER PRIMARY KEY, ts REAL, sender TEXT, text TEXT);
              CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, sender TEXT UNIQUE, display TEXT, kind TEXT, first REAL, last REAL, text TEXT, article INTEGER);
              CREATE TABLE IF NOT EXISTS turns(id TEXT PRIMARY KEY, sender TEXT, kind TEXT, created REAL, expires REAL, status TEXT, article INTEGER, ended REAL);
              CREATE TABLE IF NOT EXISTS sends(id TEXT PRIMARY KEY, turn_id TEXT UNIQUE, ts REAL, day TEXT, kind TEXT, status TEXT);
              CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, turn_id TEXT, task TEXT, ts REAL, day TEXT, reserved INTEGER, charged INTEGER, reported INTEGER, state TEXT);
              CREATE TABLE IF NOT EXISTS circuits(name TEXT PRIMARY KEY, until REAL, reason TEXT);
              CREATE TABLE IF NOT EXISTS metrics(name TEXT PRIMARY KEY, value INTEGER);
              CREATE TABLE IF NOT EXISTS conversation(id INTEGER PRIMARY KEY CHECK(id=1), last REAL, rounds INTEGER);
              CREATE TABLE IF NOT EXISTS group_conversation(chat_id TEXT PRIMARY KEY,last REAL,rounds INTEGER);
              CREATE TABLE IF NOT EXISTS group_food_context(chat_id TEXT PRIMARY KEY,anchor_seq INTEGER,anchor_ts REAL,anchor_text TEXT,unrelated INTEGER);
              CREATE TABLE IF NOT EXISTS food_classifications(seq INTEGER PRIMARY KEY,chat_id TEXT,ts REAL,reason TEXT,anchor_seq INTEGER);
            ''')
            # Existing production databases retain all quota/history rows.
            # Old requests predate explicit-vs-followup tracking; grandfather
            # them as explicit instead of revoking already-granted permission.
            for table in ('pending', 'turns'):
                columns={r['name'] for r in db.execute('PRAGMA table_info('+table+')')}
                if 'explicit' not in columns:
                    db.execute('ALTER TABLE '+table+' ADD COLUMN explicit INTEGER NOT NULL DEFAULT 1')
                if 'fast' not in columns:
                    db.execute('ALTER TABLE '+table+' ADD COLUMN fast INTEGER NOT NULL DEFAULT 0')
                if 'greeting' not in columns:
                    db.execute('ALTER TABLE '+table+' ADD COLUMN greeting INTEGER NOT NULL DEFAULT 0')
            for table in ('observed','pending','turns'):
                if 'chat_id' not in {r['name'] for r in db.execute('PRAGMA table_info('+table+')')}:
                    db.execute('ALTER TABLE '+table+' ADD COLUMN chat_id TEXT NOT NULL DEFAULT ""')
            if 'food_anchor_seq' not in {r['name'] for r in db.execute('PRAGMA table_info(pending)')}:
                db.execute('ALTER TABLE pending ADD COLUMN food_anchor_seq INTEGER NOT NULL DEFAULT 0')
            for table in ('pending', 'turns'):
                if 'reply_source_seq' not in {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN reply_source_seq INTEGER')
            if 'reply_member' not in {r['name'] for r in db.execute('PRAGMA table_info(turns)')}:
                db.execute('ALTER TABLE turns ADD COLUMN reply_member TEXT')
            gd.init_db(db)
            import recovery
            recovery.init(db)
            latency.init(db)
            frequency.init(db)
            import chat_reliability
            chat_reliability.init(db)
            welcome.init(db)
            for table in ('pending','turns'):
                cols={r['name'] for r in db.execute('PRAGMA table_info('+table+')')}
                for name,definition in [('policy_revision',"TEXT NOT NULL DEFAULT ''"),('topic_context_json',"TEXT NOT NULL DEFAULT '{}'"),('managed_topics',"TEXT NOT NULL DEFAULT '[]'")]:
                    if name not in cols:db.execute('ALTER TABLE '+table+' ADD COLUMN '+name+' '+definition)
        self.path.chmod(0o600)

    def migrate_legacy_chat(self,chat_id):
        """Assign existing single-group records once; retain every quota row."""
        chat_id=str(chat_id)
        if not chat_id:raise ValueError('A real legacy group ID is required')
        with self.db() as db:
            for table in ('observed','pending','turns'):
                db.execute('UPDATE '+table+' SET chat_id=?,sender=? || sender WHERE chat_id=""',(chat_id,chat_id+':'))
            old=db.execute('SELECT last,rounds FROM conversation WHERE id=1').fetchone()
            if old:db.execute('INSERT OR IGNORE INTO group_conversation VALUES (?,?,?)',(chat_id,old['last'],old['rounds']))

    @staticmethod
    def conversation_for(db,chat_id):
        return (db.execute('SELECT * FROM group_conversation WHERE chat_id=?',(chat_id,)).fetchone()
                if chat_id else db.execute('SELECT * FROM conversation WHERE id=1').fetchone())

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def day(self, now):
        return datetime.fromtimestamp(now, ZoneInfo(self.cfg['timezone'])).date().isoformat()

    @staticmethod
    def count(db, name, n=1):
        db.execute('INSERT INTO metrics VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=value+excluded.value', (name,n))

    def usage(self, db, now):
        return db.execute('SELECT COALESCE(SUM(charged),0) FROM attempts WHERE day=?', (self.day(now),)).fetchone()[0]

    def debounce(self, row, now):
        """Whether a pending bundle still needs more time to collect messages."""
        if row['welcome_due']:return now<row['welcome_due']
        if row['fast']:
            quiet=self.cfg.get('fast_debounce_seconds',.15)
            maximum=self.cfg.get('fast_debounce_max_seconds',.75)
            return now-row['last']<quiet and now-row['first']<maximum
        kind=row['kind']
        quiet=self.cfg.get(kind+'_debounce_seconds',self.cfg['debounce_seconds'])
        maximum=self.cfg.get(kind+'_debounce_max_seconds',12)
        return now-row['last']<quiet and now-row['first']<maximum

    def after_turn(self, db, kind, now):
        """Keep passive turns calm while allowing a new direct request sooner."""
        seconds=self.cfg.get(kind+'_after_turn_seconds',self.cfg['after_turn_seconds'])
        import chat_reliability
        if chat_reliability.settling(db,now):
            return True
        return db.execute(
            'SELECT 1 FROM turns WHERE ended>? AND status NOT IN ("superseded_idle","idle_released")',
            (now-seconds,),
        ).fetchone() is not None

    def _quota(self, db, kind, now, table='turns', explicit=False,chat_id=''):
        managed=gd.profile(self.cfg,chat_id)
        if managed is not None:
            if not gd.available(managed,now):return 'groupdesk_unavailable'
            if not explicit and (managed['policy']['participation']=='quiet' or (managed.get('interaction')=='mention' and kind!='direct')):return 'mention_only'
            if kind=='passive' and managed['policy']['participation']=='moderate':
                col='created' if table=='turns' else 'ts'
                if db.execute(f'SELECT 1 FROM {table} WHERE chat_id=? AND kind="passive" AND {col}>?' if table=='turns' else 'SELECT 1 FROM sends s JOIN turns t ON s.turn_id=t.id WHERE t.chat_id=? AND s.kind="passive" AND s.ts>?',(chat_id,now-180)).fetchone():return 'group_passive_cooldown'
        # Admission counts attempts, even if MaiBot chooses silence; the send
        # gate independently caps actual messages. Unknown sends still count.
        if table=='turns' and db.execute('SELECT 1 FROM circuits WHERE until>?',(now,)).fetchone():
            return 'provider_cooldown'
        for window, maximum in frequency.windows(self.cfg):
            if db.execute(f'SELECT COUNT(*) FROM {table} WHERE {"created" if table=="turns" else "ts"}>?', (now-window,)).fetchone()[0] >= maximum:
                return 'reply_window'
        since = datetime.fromtimestamp(now, ZoneInfo(self.cfg['timezone'])).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
        if db.execute(f'SELECT COUNT(*) FROM {table} WHERE {"created" if table=="turns" else "ts"}>=?', (since,)).fetchone()[0] >= self.cfg['daily_replies']:
            return 'reply_daily'
        if kind=='passive':
            col = 'created' if table=='turns' else 'ts'
            if db.execute(f'SELECT COUNT(*) FROM {table} WHERE kind="passive" AND {col}>?',(now-self.cfg['passive_interval'],)).fetchone()[0]:
                return 'passive_cooldown'
            if db.execute(f'SELECT COUNT(*) FROM {table} WHERE kind="passive" AND {col}>?',(now-3600,)).fetchone()[0] >= self.cfg['passive_hourly']:
                return 'passive_hourly'
            if db.execute('SELECT COUNT(*) FROM observed WHERE ts>? AND chat_id=?',(now-60,chat_id)).fetchone()[0] > self.cfg['busy_messages_per_minute']:
                return 'busy'
        conversation=self.conversation_for(db,chat_id)
        limits=reply_limits.for_group(self.cfg,chat_id)
        if not explicit and limits['enabled'] and conversation and now-conversation['last'] < limits['reset_seconds'] and conversation['rounds'] >= limits['max_rounds']:
            return 'conversation_rounds'
        if table=='sends': return None
        usage = self.usage(db, now)
        if usage >= self.cfg['daily_tokens']:
            return 'budget'
        if not explicit and usage >= self.cfg['daily_tokens']*self.cfg['soft_budget_ratio']:
            return 'soft_budget'
        return None

    @scoped_names
    def ingest(self, seq, sender, text, timestamp=None, at_me=False, chat_id='',
               *, sender_id=None, reply_source_seq=None):
        import recovery
        sender_key = recovery.sender_key(chat_id, sender, sender_id)
        source_seq = seq if reply_source_seq is None else reply_source_seq
        result = self._ingest(seq, sender, text, timestamp, at_me, chat_id,
                              sender_key=sender_key, reply_source_seq=source_seq)
        recovery.track(self, seq, sender, text, timestamp, at_me, chat_id, result, key=sender_key)
        return result

    def _ingest(self, seq, sender, text, timestamp=None, at_me=False, chat_id='',
                *, sender_key=None, reply_source_seq=None):
        now = self.clock()
        text = str(text).strip()[:self.cfg['input_chars']]
        display = str(sender)[:80]
        chat_id = str(chat_id)
        if sender_key is None:
            from recovery import sender_key as make_sender_key
            sender_key = make_sender_key(chat_id, sender)
        sender = sender_key
        with self.db() as db:
            latency.expire_pending(self, db, now)
            if db.execute('SELECT 1 FROM observed WHERE seq=?',(seq,)).fetchone(): return 'duplicate'
            # Keep a bounded, recent buffer. Expired source messages never queue.
            db.execute('INSERT INTO observed(seq,ts,sender,text,chat_id) VALUES (?,?,?,?,?)',(seq,now,sender,(display+': '+text)[:600],chat_id))
            db.execute('DELETE FROM observed WHERE seq NOT IN (SELECT seq FROM observed ORDER BY seq DESC LIMIT 200) OR ts<?',(now-600,))
            self.count(db,'received')
            if timestamp and now-timestamp > self.cfg['queue_ttl_seconds']:
                self.count(db,'expired_input'); return 'expired'
            welcome_result=welcome.ingest(self,db,sender,display,text,chat_id,now,timestamp,bool(at_me or NAME.search(text)),candidate(text)=='question')
            if welcome_result is not None:return welcome_result
            # A pure nudge carries no new task. Keep the original task's TTL,
            # fast eligibility and quota reservation; never schedule a second
            # reply simply because its first response has not arrived yet.
            if reminder_candidate(text):
                active=db.execute('SELECT id FROM turns t WHERE sender=? AND chat_id=? AND status="active" AND expires>? AND (kind="direct" OR EXISTS (SELECT 1 FROM attempts a WHERE a.turn_id=t.id) OR EXISTS (SELECT 1 FROM sends s WHERE s.turn_id=t.id))',(sender,chat_id,now)).fetchone()
                waiting=db.execute('SELECT id,kind FROM pending WHERE sender=? AND chat_id=?',(sender,chat_id)).fetchone()
                if active or waiting:
                    if waiting and (at_me or NAME.search(text)):
                        db.execute('UPDATE pending SET kind="direct",explicit=1 WHERE id=?',(waiting['id'],))
                    self.count(db,'coalesced_active_reminder' if active else 'coalesced_pending_reminder')
                    return 'coalesced_reminder'
            followup = db.execute('SELECT 1 FROM turns t JOIN sends s ON t.id=s.turn_id WHERE t.sender=? AND s.status="sent" AND t.ended>?', (sender,now-reply_limits.for_group(self.cfg,chat_id)['followup_seconds'])).fetchone()
            existing = db.execute('SELECT kind,explicit,fast FROM pending WHERE sender=?',(sender,)).fetchone()
            explicit = bool(at_me or NAME.search(text) or (existing and existing['explicit']))
            direct = bool(at_me or NAME.search(text) or followup or (existing and existing['kind']=='direct'))
            kind = 'direct' if direct else 'passive'
            fast = bool(direct and (fast_candidate(text,direct) or greeting_candidate(text)) and not existing)
            managed=gd.profile(self.cfg,chat_id);topic_refs={}
            topics=priority_topics(self.cfg,chat_id,text)
            if managed is not None:
                topics,topic_refs=gd.classify(db,self.cfg,chat_id,seq,text,display,now,timestamp);food_anchor=0
            else:topics,food_anchor=self.food_classification(db,seq,chat_id,text,display,now,timestamp,topics)
            generic=candidate(text)
            if managed is not None and generic and not managed['policy'].get('base_questions' if generic=='question' else 'base_social'):generic=None
            eligible='topic' if topics else generic
            if not eligible and managed is not None and gd.banter_candidate(db,managed,chat_id,seq,text,now,topics):eligible='banter'
            if not text or (not direct and not existing and not eligible):
                self.count(db,'filtered'); return 'filtered'
            reason = self._quota(db, kind, now, explicit=explicit,chat_id=chat_id)
            if reason:
                if reason=='reply_window' and direct:
                    return frequency.defer(self,db,seq,sender,display,text,min(now,timestamp) if timestamp is not None else now,chat_id,explicit,gd.revision(managed),topic_refs,reply_source_seq=reply_source_seq)
                self.count(db,'suppressed_'+reason); return reason
            latency.expire_pending(self,db,now)
            old = db.execute('SELECT * FROM pending WHERE sender=?',(sender,)).fetchone()
            if old:
                if now-old['first'] <= self.cfg['merge_window_seconds']:
                    merged = (old['text']+'\n'+text)[-self.cfg['input_chars']:]
                    # Any continuation proves this was not a self-contained
                    # single sentence; return it to the normal safe path.
                    db.execute('UPDATE pending SET text=?,last=?,kind=?,article=?,explicit=?,fast=0,greeting=0 WHERE id=?',(merged,now,'direct' if direct or old['kind']=='direct' else 'passive',int(bool(old['article'] or ARTICLE.search(text))),int(explicit),old['id']))
                    merged_anchor=0 if food_signal(self.cfg,chat_id,merged) else old['food_anchor_seq'] or food_anchor
                    db.execute('UPDATE pending SET food_anchor_seq=? WHERE id=?',(merged_anchor,old['id']))
                    if managed is not None:
                        refs=json.loads(old['topic_context_json']);refs.update(topic_refs)
                        direct_keys={t['id'] for t in managed['topics'] if gd.direct_signal(t['policy'],merged)[0]}
                        refs={k:v for k,v in refs.items() if k not in direct_keys}
                        db.execute('UPDATE pending SET topic_context_json=?,policy_revision=? WHERE id=?',(json.dumps(refs),gd.revision(managed),old['id']))
                    self.count(db,'merged'); return 'merged'
                if direct:
                    return frequency.defer(self,db,seq,sender,display,text,
                        min(now,timestamp) if timestamp is not None else now,chat_id,explicit,
                        gd.revision(managed),topic_refs,reply_source_seq=reply_source_seq)
                self.count(db,'sender_queue_full'); return 'sender_queue_full'
            if db.execute('SELECT COUNT(*) FROM pending').fetchone()[0] >= self.cfg['queue_limit']:
                victim = db.execute('SELECT id FROM pending WHERE kind="passive" ORDER BY first LIMIT 1').fetchone() if direct else None
                if not victim:
                    if direct:
                        return frequency.defer(self,db,seq,sender,display,text,
                            min(now,timestamp) if timestamp is not None else now,chat_id,explicit,
                            gd.revision(managed),topic_refs,reply_source_seq=reply_source_seq)
                    self.count(db,'queue_full'); return 'queue_full'
                db.execute('DELETE FROM pending WHERE id=?',(victim['id'],)); self.count(db,'evicted_passive')
            db.execute('INSERT INTO pending (id,sender,display,kind,first,last,text,article,explicit,fast) VALUES (?,?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,sender,display,kind,now,now,text,int(bool(ARTICLE.search(text))),int(explicit),int(fast)))
            db.execute('UPDATE pending SET chat_id=?,food_anchor_seq=?,received_at=?,reply_source_seq=? WHERE sender=?',
                       (chat_id,food_anchor,min(now,timestamp) if timestamp is not None else now,reply_source_seq,sender))
            if managed is not None:db.execute('UPDATE pending SET policy_revision=?,topic_context_json=? WHERE sender=?',(gd.revision(managed),json.dumps(topic_refs),sender))
            if explicit and fast and greeting_candidate(text) and (not managed or managed['policy']['persona']=='gt-persona'):
                db.execute('UPDATE pending SET greeting=1 WHERE sender=?',(sender,))
            if fast: self.count(db,'fast_eligible')
            if eligible and not direct: self.count(db,'candidate_'+eligible)
            self.count(db,'queued'); return 'queued'

    def food_anchor(self,db,chat_id,seq,now):
        rule=rules_for(self.cfg,chat_id)
        if not rule or not seq:return None
        return db.execute('SELECT * FROM group_food_context WHERE chat_id=? AND anchor_seq=? AND anchor_ts>? AND unrelated<?',
                          (chat_id,seq,now-rule['context_seconds'],rule['max_intervening_messages'])).fetchone()

    def food_classification(self,db,seq,chat_id,text,display,now,timestamp,topics):
        rule=rules_for(self.cfg,chat_id)
        if not rule:return topics,0
        db.execute('DELETE FROM group_food_context WHERE anchor_ts<?',(now-180,))
        visible=authored_text(text);signal=food_signal(self.cfg,chat_id,text);anchor_seq=0
        state=db.execute('SELECT * FROM group_food_context WHERE chat_id=?',(chat_id,)).fetchone()
        if signal:
            anchor_ts=min(now,float(timestamp)) if timestamp else now
            anchor_text=(display+': '+visible)[:rule['anchor_chars']]
            db.execute('INSERT OR REPLACE INTO group_food_context VALUES (?,?,?,?,0)',(chat_id,seq,anchor_ts,anchor_text))
            reason=signal
        elif EXIT.search(visible) or any(t!=FOOD_TOPIC for t in priority_topics(self.cfg,chat_id,visible)):
            db.execute('DELETE FROM group_food_context WHERE chat_id=?',(chat_id,));reason='topic_changed'
        elif state and self.food_anchor(db,chat_id,state['anchor_seq'],now) and continuation(visible):
            anchor_seq=state['anchor_seq'];topics=list(dict.fromkeys(topics+[FOOD_TOPIC]));reason='context'
        else:
            reason='none'
            if state:
                db.execute('UPDATE group_food_context SET unrelated=unrelated+1 WHERE chat_id=?',(chat_id,))
                db.execute('DELETE FROM group_food_context WHERE chat_id=? AND (unrelated>=? OR anchor_ts<=?)',
                           (chat_id,rule['max_intervening_messages'],now-rule['context_seconds']))
        db.execute('INSERT OR REPLACE INTO food_classifications VALUES (?,?,?,?,?)',(seq,chat_id,now,reason,anchor_seq))
        db.execute('DELETE FROM food_classifications WHERE seq NOT IN (SELECT seq FROM food_classifications ORDER BY ts DESC,seq DESC LIMIT 2000)')
        self.count(db,'food_'+reason)
        return topics,anchor_seq

    def dispatch(self):
        frequency.pump(self)
        now=self.clock()
        with self.db() as db:
            db.execute('DELETE FROM observed WHERE ts<?',(now-600,))
            db.execute('DELETE FROM group_food_context WHERE anchor_ts<?',(now-180,))
            expired = db.execute('UPDATE turns SET status="expired",ended=expires WHERE status="active" AND expires<=?',(now,)).rowcount
            self.count(db,'expired_turns',expired)
            removed=latency.expire_pending(self,db,now)
            self.count(db,'expired_queue',removed)
            if latency.model_busy(db,now): return None
            active=db.execute('SELECT * FROM turns WHERE status="active"').fetchone()
            if active:
                # MaiBot may keep a passive input for later without starting a
                # model request. Such an idle lease must not block a ready
                # direct request for the entire 90-second TTL. Real work and
                # pending/uncertain sends are never interrupted here.
                idle=(active['kind']=='passive'
                      and not db.execute('SELECT 1 FROM attempts WHERE turn_id=?',(active['id'],)).fetchone()
                      and not db.execute('SELECT 1 FROM sends WHERE turn_id=?',(active['id'],)).fetchone())
                ready=False
                released=False
                if idle and now-active['created']>=self.cfg.get('idle_passive_release_seconds',8):
                    db.execute('UPDATE turns SET status="idle_released",ended=? WHERE id=?',(now,active['id']))
                    self.count(db,'released_idle_passive')
                    released=True
                elif idle:
                    for row in db.execute('SELECT * FROM pending WHERE kind="direct" ORDER BY first'):
                        if self.debounce(row,now): continue
                        if db.execute('SELECT 1 FROM turns WHERE sender=? AND created>?',(row['sender'],now-self.cfg['user_interval'])).fetchone(): continue
                        if not self._quota(db,'direct',now,explicit=bool(row['explicit']),chat_id=row['chat_id']):
                            ready=True;break
                if not ready and not released: return None
                if ready:
                    db.execute('UPDATE turns SET status="superseded_idle",ended=? WHERE id=?',(now,active['id']))
                    self.count(db,'preempted_idle_passive')
            candidates=db.execute('SELECT * FROM pending ORDER BY CASE kind WHEN "direct" THEN 0 ELSE 1 END,first').fetchall()
            for row in candidates:
                if welcome.expired(row,now):
                    db.execute('DELETE FROM pending WHERE id=?',(row['id'],));self.count(db,'welcome_expired');continue
                managed=gd.profile(self.cfg,row['chat_id']);managed_background=[]
                if managed is not None:
                    if row['policy_revision']!=gd.revision(managed):
                        db.execute('DELETE FROM pending WHERE id=?',(row['id'],));self.count(db,'managed_revision_cancelled');continue
                    refs=json.loads(row['topic_context_json'])
                    managed_background=gd.anchor_background(db,managed,row['chat_id'],refs,now)
                    if row['kind']=='passive' and refs and len(managed_background)!=len(refs):
                        db.execute('DELETE FROM pending WHERE id=?',(row['id'],));self.count(db,'managed_context_cancelled');continue
                food_anchor=self.food_anchor(db,row['chat_id'],row['food_anchor_seq'],now)
                if row['kind']=='passive' and row['food_anchor_seq'] and not food_anchor:
                    db.execute('DELETE FROM pending WHERE id=?',(row['id'],));self.count(db,'food_context_cancelled');continue
                if self.debounce(row,now): continue
                # A recent request by this person waits within the bounded queue.
                if db.execute('SELECT 1 FROM turns WHERE sender=? AND created>?',(row['sender'],now-self.cfg['user_interval'])).fetchone(): continue
                if self.after_turn(db,row['kind'],now): continue
                reason=self._quota(db,row['kind'],now,explicit=bool(row['explicit']),chat_id=row['chat_id'])
                if reason:
                    self.count(db,'suppressed_'+reason)
                    if reason=='reply_window':frequency.mark_pending(self,db,row,now)
                    # Direct requests wait for capacity up to their TTL. Passive
                    # candidates are discarded rather than answered out of topic.
                    if row['kind']=='passive': db.execute('DELETE FROM pending WHERE id=?',(row['id'],))
                    continue
                expires=latency.deadline(self,row,now)
                if row['welcome_due']:expires=min(expires,row['welcome_expires'])
                if expires-now<=5:
                    db.execute('DELETE FROM pending WHERE id=?',(row['id'],));self.count(db,'expired_queue');continue
                from model_routing import shortcut_allowed
                if not shortcut_allowed(gd.profile(self.cfg,row['chat_id'])):
                    row=dict(row,fast=0,greeting=0)
                db.execute('INSERT INTO turns (id,sender,kind,created,expires,status,article,ended,explicit,fast,received_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',(row['id'],row['sender'],row['kind'],now,expires,'active',row['article'],None,row['explicit'],row['fast'],row['received_at'] or row['first']))
                db.execute('UPDATE turns SET greeting=?,chat_id=?,policy_revision=? WHERE id=?',(row['greeting'],row['chat_id'],row['policy_revision'],row['id']))
                db.execute('UPDATE turns SET welcome_due=?,welcome_expires=?,frequency_deadline=? WHERE id=?',(row['welcome_due'],row['welcome_expires'],row['frequency_deadline'],row['id']))
                db.execute('UPDATE turns SET reply_member=?,reply_source_seq=? WHERE id=?',
                           (row['display'], row['reply_source_seq'], row['id']))
                db.execute('DELETE FROM pending WHERE id=?',(row['id'],))
                recent=db.execute('SELECT sender,ts,text FROM observed WHERE ts>? AND chat_id=? ORDER BY seq DESC',(now-self.cfg['context_age_seconds'],row['chat_id'])).fetchall()
                seen=set(); selected=[]
                for message in recent:
                    # Current merged request is provided separately. Keep only
                    # the newest occurrence of repeated background messages.
                    if message['sender']==row['sender'] and row['first']<=message['ts']<=row['last']: continue
                    if message['text'] in seen: continue
                    seen.add(message['text']); selected.append(message['text'])
                    if len(selected)>=self.cfg['context_messages']: break
                if food_anchor and not any(food_anchor['anchor_text'] in item for item in selected):
                    selected=selected[:max(0,self.cfg['context_messages']-1)]
                    selected.append('[近期美食话题，约'+str(max(0,round(now-food_anchor['anchor_ts'])))+'秒前，仅作背景]\n'+food_anchor['anchor_text'])
                if managed_background:
                    label,text=managed_background[0];selected=selected[:max(0,self.cfg['context_messages']-1)]
                    selected.append('['+label+'近期背景，非新消息]\n'+text)
                context='\n'.join(reversed(selected))
                if food_anchor:
                    # Keep the small food anchor even when older recent text
                    # consumes the normal background character budget.
                    prefix='[美食背景，仅作背景]\n'+food_anchor['anchor_text']+'\n'
                    if len(context)>self.cfg['context_chars']:
                        prefix=prefix[:self.cfg['context_chars']]
                        remaining=self.cfg['context_chars']-len(prefix)
                        context=prefix+(context[-remaining:] if remaining else '')
                if managed_background:
                    prefix='[近期话题背景]\n'+managed_background[0][1]+'\n'
                    if len(context)>self.cfg['context_chars']:
                        prefix=prefix[:self.cfg['context_chars']];remaining=self.cfg['context_chars']-len(prefix)
                        context=prefix+(context[-remaining:] if remaining else '')
                context=context[-self.cfg['context_chars']:]
                self.count(db,'dispatched_'+row['kind'])
                if row['fast']: self.count(db,'dispatched_fast')
                conversation=self.conversation_for(db,row['chat_id'])
                rounds=conversation['rounds'] if conversation and now-conversation['last']<reply_limits.for_group(self.cfg,row['chat_id'])['reset_seconds'] else 0
                topics=priority_topics(self.cfg,row['chat_id'],row['text']) if row['kind']=='passive' else []
                if food_anchor and row['kind']=='passive':topics=list(dict.fromkeys(topics+[FOOD_TOPIC]))
                if managed is not None:
                    topics=list(dict.fromkeys(topics+[name for name,_ in managed_background]))
                    db.execute('UPDATE turns SET managed_topics=? WHERE id=?',(json.dumps(gd.topics(self.cfg,row['chat_id'],row['text'])+[name for name,_ in managed_background]),row['id']))
                if topics:self.count(db,'dispatched_topic')
                return dict(row,context=context,conversation_rounds=rounds,priority_topics=topics,expires=expires)
            return None

    def fail_turn(self, turn_id):
        with self.db() as db:
            db.execute('UPDATE turns SET status="failed",ended=? WHERE id=? AND status="active"',(self.clock(),turn_id))

    def authorize_fast_reply(self, turn_id, text):
        """Authorize one Planner-written short body for the active fast turn."""
        now=self.clock()
        text=str(text).strip()
        with self.db() as db:
            row=db.execute('SELECT fast FROM turns WHERE id=? AND status="active" AND expires>?',(turn_id,now)).fetchone()
            if (not row or not row['fast'] or not text or len(text)>self.cfg.get('fast_reply_chars',180)
                    or '\n' in text or '[GT_REQUEST_ID:' in text or '[快速回复资格' in text):
                return False
            self.count(db,'fast_reply_used')
            return True

    def halt(self):
        with self.db() as db:
            db.execute('DELETE FROM pending')
            db.execute('UPDATE frequency_waiting SET status="cancelled" WHERE status="waiting"')
            db.execute('DELETE FROM group_food_context')
            db.execute('DELETE FROM managed_topic_context')
            db.execute('UPDATE turns SET status="paused",ended=? WHERE status="active"',(self.clock(),))

    def open_circuit(self, seconds, reason):
        with self.db() as db:
            db.execute('INSERT INTO circuits VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET until=excluded.until,reason=excluded.reason',('provider',self.clock()+seconds,reason))
            db.execute('DELETE FROM pending')
            self.count(db,'provider_cooldowns')

    def reserve_send(self, identifier, turn_id,chat_id=None):
        now=self.clock()
        with self.db() as db:
            turn=db.execute('SELECT * FROM turns WHERE id=? AND status="active" AND expires>?',(turn_id,now)).fetchone()
            if not turn: raise Denied('no_active_turn')
            managed=gd.profile(self.cfg,turn['chat_id'])
            if managed is not None and turn['policy_revision']!=gd.revision(managed):raise Denied('groupdesk_revision')
            if chat_id is not None and turn['chat_id']!=str(chat_id):raise Denied('wrong_target_group')
            if turn['frequency_deadline'] and (not frequency.catchup(self.cfg)['enabled'] or now>=min(turn['frequency_deadline'],(turn['received_at'] or turn['created'])+frequency.catchup(self.cfg)['within_minutes']*60)):raise Denied('frequency_expired')
            reason=self._quota(db,turn['kind'],now,table='sends',explicit=bool(turn['explicit']),chat_id=turn['chat_id'])
            if reason:raise Denied('send_frequency' if reason=='reply_window' and turn['kind']=='direct' and frequency.catchup(self.cfg)['enabled'] else 'send_quota')
            if not db.execute('INSERT OR IGNORE INTO sends VALUES (?,?,?,?,?,?)',(identifier,turn_id,now,self.day(now),turn['kind'],'reserved')).rowcount: raise Denied('duplicate_send')
            return bool(turn['article'])

    def finish_send(self, identifier, status):
        with self.db() as db:
            row=db.execute('SELECT s.turn_id,s.status,t.explicit,t.chat_id FROM sends s JOIN turns t ON t.id=s.turn_id WHERE s.id=?',(identifier,)).fetchone()
            if row:
                db.execute('UPDATE sends SET status=? WHERE id=?',(status,identifier))
                db.execute('UPDATE turns SET status=?,ended=? WHERE id=?',('sent' if status=='sent' else 'uncertain',self.clock(),row['turn_id']))
                self.count(db,'sends_'+status)
                if status=='sent' and row['status']!='sent':
                    now=self.clock(); previous=self.conversation_for(db,row['chat_id'])
                    rounds=1 if row['explicit'] or not previous or now-previous['last']>=reply_limits.for_group(self.cfg,row['chat_id'])['reset_seconds'] else previous['rounds']+1
                    if row['chat_id']:
                        db.execute('INSERT INTO group_conversation VALUES (?,?,?) ON CONFLICT(chat_id) DO UPDATE SET last=excluded.last,rounds=excluded.rounds',(row['chat_id'],now,rounds))
                    else:
                        db.execute('INSERT INTO conversation VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET last=excluded.last,rounds=excluded.rounds',(now,rounds))

    def reserve_model(self, task, input_bytes, output_tokens, expected_turn_id=None):
        now=self.clock()
        with self.db() as db:
            turn=db.execute('SELECT * FROM turns WHERE status="active" AND expires>? ORDER BY created DESC LIMIT 1',(now,)).fetchone()
            reason=None
            if db.execute('SELECT 1 FROM circuits WHERE until>?',(now,)).fetchone(): reason='provider_cooldown'
            elif not turn: reason='no_active_turn'
            elif expected_turn_id is not None and turn['id']!=expected_turn_id: reason='stale_turn'
            elif gd.profile(self.cfg,turn['chat_id']) is not None and (not gd.available(gd.profile(self.cfg,turn['chat_id']),now) or turn['policy_revision']!=gd.revision(gd.profile(self.cfg,turn['chat_id']))):reason='groupdesk_revision'
            elif turn['greeting'] and task!='planner': reason='greeting_auxiliary'
            elif task not in self.cfg['task_calls_per_turn']: reason='background_task'
            elif input_bytes>self.cfg['max_request_bytes']: reason='request_size'
            elif db.execute('SELECT COUNT(*) FROM attempts WHERE ts>?',(now-60,)).fetchone()[0]>=self.cfg['calls_per_minute']: reason='model_rate'
            elif db.execute('SELECT COUNT(*) FROM attempts WHERE turn_id=?',(turn['id'],)).fetchone()[0]>=self.cfg['calls_per_turn']: reason='turn_calls'
            elif db.execute('SELECT COUNT(*) FROM attempts WHERE turn_id=? AND task=?',(turn['id'],task)).fetchone()[0]>=self.cfg['task_calls_per_turn'][task]: reason='task_calls'
            elif latency.model_busy(db,now): reason='model_busy'
            # UTF-8 byte count plus output cap and envelope allowance is a
            # conservative reservation, not an exact provider tokenizer.
            reserved=input_bytes+output_tokens+2048
            if not reason and self.usage(db,now)+reserved>self.cfg['daily_tokens']: reason='budget_reservation'
            if reason:
                self.count(db,'model_denied_'+reason)
                # Commit the metric before raising out of the transaction.
                result=reason
            else:
                identifier=uuid.uuid4().hex
                db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?)',(identifier,turn['id'],task,now,self.day(now),reserved,reserved,0,'reserved'))
                self.count(db,'model_calls')
                return identifier,turn['id']
        raise Denied(result)

    def settle_model(self, identifier, tokens=None):
        # On timeout, cancellation, missing usage or crash, keep the full reserve.
        with self.db() as db:
            db.execute('UPDATE attempts SET charged=CASE WHEN ? IS NULL THEN reserved ELSE ? END,reported=?,state="settled" WHERE id=?', (tokens,tokens,int(tokens is not None),identifier))

    def active_turn(self):
        with self.db() as db:
            row=db.execute('SELECT * FROM turns WHERE status="active" AND expires>?',(self.clock(),)).fetchone()
            return dict(row) if row else None

    def snapshot(self):
        now=self.clock()
        with self.db() as db:
            db.execute('DELETE FROM group_food_context WHERE anchor_ts<?',(now-180,))
            db.execute('DELETE FROM managed_topic_context WHERE ts<?',(now-180,))
            tokens=self.usage(db,now)
            cooldown=db.execute('SELECT until,reason FROM circuits WHERE until>?',(now,)).fetchone()
            return {'provider_cooldown_seconds':max(0,round(cooldown['until']-now)) if cooldown else 0,'provider_cooldown_reason':cooldown['reason'] if cooldown else None,'day':self.day(now),'tokens_charged_or_reserved':tokens,'daily_token_limit':self.cfg['daily_tokens'],'budget_mode':'paused' if tokens>=self.cfg['daily_tokens'] else 'mentions_only' if tokens>=self.cfg['daily_tokens']*self.cfg['soft_budget_ratio'] else 'normal','frequency_waiting':db.execute('SELECT COUNT(*) FROM frequency_waiting WHERE status="waiting"').fetchone()[0],'pending':db.execute('SELECT COUNT(*) FROM pending').fetchone()[0],'active':db.execute('SELECT COUNT(*) FROM turns WHERE status="active" AND expires>?',(now,)).fetchone()[0],'model_calls_today':db.execute('SELECT COUNT(*) FROM attempts WHERE day=?',(self.day(now),)).fetchone()[0],'reported_tokens_today':db.execute('SELECT COALESCE(SUM(charged),0) FROM attempts WHERE day=? AND reported=1',(self.day(now),)).fetchone()[0],'unreported_attempts_today':db.execute('SELECT COUNT(*) FROM attempts WHERE day=? AND reported=0',(self.day(now),)).fetchone()[0],'sends_today':db.execute('SELECT COUNT(*) FROM sends WHERE day=?',(self.day(now),)).fetchone()[0],'metrics':dict(db.execute('SELECT name,value FROM metrics'))}
