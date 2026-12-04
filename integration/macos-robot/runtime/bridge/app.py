"""Text-only MaiBot/bowxt bridge, restricted to explicitly configured groups."""

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import time
from types import SimpleNamespace

from policy import Policy, Denied, NAME, settings
import groupdesk_runtime as gd
import bot_runtime
from interactions_runtime import init as init_interactions, consider as consider_interaction, run as run_interactions

from summary_runtime import run as run_summaries
from chatlog_runtime import attach_reader
from reply_mention import deliver, target_for_reply, strict_migration_reply
import migration_launch

from native_transport import NativeSender, ChatType
from maim_message import BaseMessageInfo, FormatInfo, GroupInfo, MessageBase, ReceiverInfo, RouteConfig, Router, Seg, TargetConfig, UserInfo

PLATFORM = 'wechat_linux'
BOT_ID = os.environ['GROUPDESK_BOT_ID']
LOG = logging.getLogger('wechat-bridge')


def allowed_group_names(environment):
    raw=environment.get('WECHAT_ALLOWED_GROUPS','').strip()
    names=json.loads(raw) if raw else [environment['WECHAT_ALLOWED_GROUP']]
    if not isinstance(names,list) or not names or any(not isinstance(n,str) or not n.strip() for n in names):
        raise ValueError('An explicit nonempty group name list is required')
    names=[n.strip() for n in names]
    if len(set(names))!=len(names) or len(names)>10:
        raise ValueError('Duplicate or excessive allowed group names')
    return names


def eligible_source(message,chats,settings):
    chat=chats.get(message.chat_id)
    return bool(chat and message.direction=='incoming' and message.message_type=='text' and message.sender
                and message.seq>settings[chat.name].get('min_seq',0))


def turn_packet(turn,chat):
    if str(chat.id)!=str(turn['chat_id']):raise ValueError('Turn belongs to another group')
    content=turn_content(turn)
    sample=SimpleNamespace(chat_id=chat.id,direction='incoming',message_type='text',sender=turn['display'],timestamp=datetime.now().astimezone().isoformat(),seq='turn-'+turn['id'],content=content)
    packet=incoming_packet(sample,chat.id,chat.name)
    packet.message_segment=Seg('seglist',[Seg('at',BOT_ID),Seg('text',content)]) if turn['kind']=='direct' else Seg('text',content)
    packet.message_info.additional_config.update(gt_limit_turn=turn['id'],gt_chat_id=str(chat.id))
    if turn.get('greeting'):
        packet.message_info.additional_config['gt_greeting']={'text':turn['text'],'display':turn['display'],'context':'\n'.join(turn['context'].splitlines()[-2:])[-400:]}
    return packet


def turn_content(turn):
    mode='明确点名' if turn.get('explicit') else '连续跟进' if turn['kind']=='direct' else '普通插话候选'
    fast=('\n[快速回复资格：本地已判定为明显完整的简短单句。若无需工具或复杂推理，请在 reply 工具的 reply_text 中直接填写最终可见短答；'
          '若判断不适合，省略 reply_text 并按正常 Replyer 流程处理。]\n' if turn.get('fast') else '')
    topics=turn.get('priority_topics',[]) if turn['kind']=='passive' else []
    preference=('[本群话题偏好：'+ '、'.join(topics) +'。这是群主配置的话题候选，即使无人点名也优先考虑自然接话：'
                '有具体经验、实用细节、可推进的追问或有分寸的共鸣时，积极参与；不必等热闹或明确提问。'
                '只回应当前讨论，使用本群已配置Persona的口吻，按正在回应的成员所用语言交流；需要深入的问题可具体解释、举例或追问，简单接话仍简短。'
                '技术细节认真回答，信息不足就问一个关键条件，不虚构实测、经历或最新事实；不把每次交流变成商业课或语言课。'
                '若只是转发、已被充分解答、两人明确私下对话或没有可补充内容，可保持安静。不要复述话题配置或强行转题。]\n' if topics else '')
    return ('[GT_REQUEST_ID:' + turn['id'] + ']\n'
            + '[参与方式：'+mode+'；近期连续回复'+str(turn.get('conversation_rounds',0))+'轮]\n'
            + '[当前能力：仅收到授权群的近期节选与本条消息；昵称和时间以当前数据源提供的节选为准。当前回复只包含已提供的近期背景；长时段总结由GroupDesk的群聊总结读取服务器记录，不能声称本次回复已经查询完整群史。每次只发一条消息，不分段导出历史。]\n'
            + fast
            + preference
            + '[近期群聊节选，仅作背景]\n' + turn['context']
            + '\n[当前需要回应的消息]\n' + turn['text'])


def segment_text(segment):
    if segment.type == 'text' and isinstance(segment.data, str):
        return segment.data
    if segment.type == 'seglist' and isinstance(segment.data, list):
        return ''.join(segment_text(item) for item in segment.data)
    if segment.type in {'at', 'reply'}:
        return ''
    raise ValueError('Unsupported outbound message type')


def source_timestamp(message):
    # Linux WeChat exposes a shared time separator, not a timestamp for each
    # bubble. It can precede a newly appended message by several minutes.
    # Use the persisted FIRST capture time for admission; sender enrichment
    # and restarts must never refresh it. Group cutoffs/ledger still exclude
    # initial history and already consumed rows.
    value=message.timestamp if getattr(message,'source_kind',None)=='wechat_database' else getattr(message,'observed_at',None) or message.timestamp
    return datetime.fromisoformat(value).timestamp() if value else None


def incoming_packet(message, group_id, group_name):
    if message.chat_id != group_id or message.direction != 'incoming':
        raise ValueError('Message outside the allowed inbound group/direction')
    if message.message_type != 'text' or not message.sender:
        raise ValueError('Text and an identified sender are required')
    # Linux UI exposes nicknames, not stable WeChat account IDs. Keep these IDs
    # explicitly local to the UI bridge instead of presenting them as wxids.
    sender_id = 'ui-' + hashlib.sha256((str(group_id) + '\0' + message.sender).encode()).hexdigest()[:24]
    group = GroupInfo(platform=PLATFORM, group_id=f'bowxt:{group_id}', group_name=group_name)
    timestamp = datetime.fromisoformat(message.timestamp).timestamp() if message.timestamp else time.time()
    # Treat the requested persona name naturally, including a space or case
    # variation, and signal the mention through the platform-neutral protocol.
    text_segment = Seg(type='text', data=message.content)
    mentioned = NAME.search(message.content) is not None
    segment = Seg(type='seglist', data=[Seg(type='at', data=BOT_ID), text_segment]) if mentioned else text_segment
    return MessageBase(
        message_info=BaseMessageInfo(
            platform=PLATFORM, message_id=f'bowxt-in-{message.seq}', time=timestamp,
            user_info=UserInfo(platform=PLATFORM, user_id=sender_id, user_nickname=message.sender),
            group_info=group,
            receiver_info=ReceiverInfo(group_info=group, user_info=UserInfo(platform=PLATFORM, user_id=BOT_ID, user_nickname=os.environ['GROUPDESK_BOT_NAME'])),
            format_info=FormatInfo(content_format=['text'], accept_format=['text']),
            additional_config={'self_id': BOT_ID},
        ),
        message_segment=segment,
        raw_message=message.content,
    )


class Ledger:
    def __init__(self, path):
        self.path = str(path)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS inbound (seq INTEGER PRIMARY KEY)')
            db.execute('CREATE TABLE IF NOT EXISTS outbound (id TEXT PRIMARY KEY, state TEXT NOT NULL, seq INTEGER)')

    @contextmanager
    def connect(self):
        database = sqlite3.connect(self.path)
        try:
            with database:
                yield database
        finally:
            database.close()

    def seen(self, seq):
        with self.connect() as db:
            return db.execute('SELECT 1 FROM inbound WHERE seq=?', (seq,)).fetchone() is not None

    def mark(self, seq):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO inbound VALUES (?)', (seq,))

    def reserve(self, identifier):
        with self.connect() as db:
            result = db.execute('INSERT OR IGNORE INTO outbound(id,state) VALUES (?,?)', (identifier, 'reserved'))
            return result.rowcount == 1

    def outbound_seen(self,identifier):
        with self.connect() as db:return bool(db.execute('SELECT 1 FROM outbound WHERE id=?',(identifier,)).fetchone())

    def finish(self, identifier, state, seq=None):
        with self.connect() as db:
            db.execute('UPDATE outbound SET state=?,seq=? WHERE id=?', (state, seq, identifier))


class Bridge:
    def __init__(self):
        self.state_dir = Path(os.environ.get('BRIDGE_STATE', '/state'))
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.ledger = Ledger(self.state_dir / 'delivery.sqlite3')
        init_interactions(self.ledger)
        self.group_names = allowed_group_names(os.environ)
        self.agent = attach_reader(NativeSender(os.environ['GROUPDESK_NATIVE_ROBOT']),self.state_dir)
        self.router = Router(RouteConfig({PLATFORM: TargetConfig(url=os.environ.get('MAIBOT_WS_URL', 'ws://maibot:8000/ws'))}), custom_logger=LOG)
        self.router.register_class_handler(self.outgoing)
        self.chats = {}
        self.group_settings=json.loads((self.state_dir/'groups.json').read_text())
        if set(self.group_settings)!=set(self.group_names):raise ValueError('Group settings and allowlist disagree')
        self.health = {'last_error': None, 'last_inbound_seq': None, 'verified_sends': 0}
        self.send_lock = asyncio.Lock()
        self.policy = Policy(os.environ.get('GT_LIMITS_STATE', '/limits-state'))

    def control(self):
        path = self.state_dir / 'control.json'
        if not path.exists():
            return {'enabled': False, 'send_enabled': False}
        data = json.loads(path.read_text())
        from native_control import control
        return control(self,{'enabled': data.get('enabled') is True, 'send_enabled': data.get('send_enabled') is True})

    def heartbeat(self):
        self.health['data_source']='chatlog-keeper' if getattr(self.agent,'source_kind',None)=='wechat_database' else 'bowxt-ui'
        if self.health['data_source']=='chatlog-keeper':self.health['reader']=dict(self.agent.source_status)
        value = dict(self.health, updated_at=time.time(), connected=self.router.check_connection(PLATFORM), limits=self.policy.snapshot(), allowed_groups=[{'name':c.name,'chat_id':c.id} for c in self.chats.values()], **self.control())
        temp = self.state_dir / 'health.tmp'
        temp.write_text(json.dumps(value) + '\n')
        temp.replace(self.state_dir / 'health.json')

    async def outgoing(self, data):
        packet = data if isinstance(data, MessageBase) else MessageBase.from_dict(data)
        info = packet.message_info
        if not self.control()['send_enabled']:
            LOG.warning('Outbound suppressed: sending disabled')
            return
        account_generation=self.agent.account_session().get('generation')
        chat=next((c for c in self.chats.values() if info.group_info and info.group_info.group_id==f'bowxt:{c.id}'),None)
        if chat is None or info.platform != PLATFORM:
            LOG.warning('Outbound rejected: target outside allowlist')
            return
        try:
            text = ' '.join(segment_text(packet.message_segment).splitlines()).strip()
            if not text:
                raise ValueError('Outbound text length rejected')
            identifier = info.message_id
            if not identifier:
                raise ValueError('Outbound id is required for duplicate prevention')
            async with self.send_lock:
                self.policy.cfg=settings()
                managed=gd.profile(self.policy.cfg,str(chat.id))
                if managed is not None:
                    if not gd.available(managed,time.time()) or not await asyncio.to_thread(gd.check_remote_revision,managed):raise Denied('groupdesk_revision')
                    if not gd.language_allowed(managed,text):raise Denied('groupdesk_language')
                turn_id = (info.additional_config or {}).get('gt_limit_turn')
                if self.ledger.outbound_seen(identifier):return
                from reply_frequency import reserve_when_ready
                article=await reserve_when_ready(self.policy,identifier,turn_id,str(chat.id),refresh=settings,enabled=lambda:self.control()['send_enabled'])
                self.policy.cfg=settings();managed=gd.profile(self.policy.cfg,str(chat.id))
                if managed is not None and (not gd.available(managed,time.time()) or not await asyncio.to_thread(gd.check_remote_revision,managed)):raise Denied('groupdesk_revision')
                import latency
                text,wait_info=latency.decorate(self.policy,turn_id,text,managed)
                if managed is not None and not gd.language_allowed(managed,text):raise Denied('groupdesk_language')
                if not self.ledger.reserve(identifier):
                    LOG.warning('Outbound duplicate/uncertain send suppressed')
                    return
                turn_id = (info.additional_config or {}).get('gt_limit_turn')
                latency.audit(self.policy,turn_id,identifier,wait_info)
                from reply_length import prepare as prepare_reply_length
                text,reply_limit=prepare_reply_length(self.policy,turn_id,text)
                # Reserve before submission. If the process dies during a send,
                # retain it for review instead of automatically sending twice.
                from reply_frequency import check_submission
                check_submission(self.policy,turn_id)
                source_id = (info.additional_config or {}).get('gt_reply_source_id')
                member = await target_for_reply(self.policy, source_id, chat.id, self.agent)
                check_submission(self.policy, turn_id)
                if not self.control()['send_enabled']:
                    raise Denied('sending_disabled')
                strict_migration = strict_migration_reply(self.policy, turn_id)
                if strict_migration and not member:raise Denied('migration_reply_member_unavailable')

                async def before_fallback():
                    self.policy.cfg = settings()
                    try:
                        check_submission(self.policy, turn_id)
                    except Denied:
                        return False
                    current = gd.profile(self.policy.cfg, str(chat.id))
                    return self.control()['send_enabled'] and (current is None or (
                        gd.available(current, time.time())
                        and gd.revision(current) == gd.revision(managed)
                        and await asyncio.to_thread(gd.check_remote_revision, current)
                    ))

                if account_generation!=self.agent.account_session().get('generation'):raise Denied('account_changed')
                check_submission(self.policy,turn_id)
                result = await deliver(self.agent, chat.id, text, client_id='maibot-' + identifier,
                                       member=member, before_fallback=before_fallback, allow_fallback=not strict_migration,expected_generation=account_generation)
                status = result.delivery_status
                self.ledger.finish(identifier, status, result.seq)
                self.policy.finish_send(identifier, status)
                if status != 'sent':
                    self.health['last_error'] = 'outbound_' + status
                    LOG.error('Outbound did not verify: seq=%s state=%s', result.seq, status)
                    return
                import chat_reliability
                chat_reliability.stage(self.policy,turn_id,'sent')
                self.health['verified_sends'] += 1
                self.health['last_error'] = None
                LOG.info('Outbound verified: seq=%s', result.seq)
        except Denied:
            LOG.info('Outbound suppressed by admission/quota gate')
        except Exception as exc:
            if 'identifier' in locals():
                self.policy.finish_send(identifier, 'uncertain')
            self.health['last_error'] = type(exc).__name__
            LOG.error('Outbound stopped: %s', type(exc).__name__)

    async def receive_loop(self):
        while True:
            try:
                self.heartbeat()
                if (not self.control()['enabled'] or not self.router.check_connection(PLATFORM)
                    or not (await asyncio.to_thread(self.agent.status)).get('wechat_connected')):
                    await asyncio.sleep(1)
                    continue
                if not self.chats:
                    initialized={}
                    for name in self.group_names:
                        chat=await asyncio.to_thread(self.agent.ensure_chat,name,ChatType.GROUP)
                        if chat.id!=self.group_settings[name]['chat_id'] or chat.id in initialized:
                            raise ValueError('Allowed group identity mismatch')
                        initialized[chat.id]=chat
                    self.chats=initialized
                    LOG.info('Allowlisted groups initialized: count=%s',len(self.chats))
                self.policy.cfg=settings()
                active_ids=[key for key in self.chats if gd.profile(self.policy.cfg,str(key)) is None or gd.available(gd.profile(self.policy.cfg,str(key)),time.time())]
                if not active_ids:
                    await asyncio.sleep(1);continue
                deliveries = await asyncio.to_thread(
                    self.agent.claim, chat_ids=sorted(active_ids), limit=4,
                    lease_seconds=120, timeout=3, require_sender=True,
                    require_at_me=False, replay_existing=False,
                )
                import recovery
                recovery.transport(self.policy,True)
                for delivery in deliveries:
                    if not self.control()['enabled']:break
                    message = delivery.message
                    try:
                        if self.ledger.seen(message.seq):
                            await asyncio.to_thread(self.agent.ack, delivery)
                            continue
                        if not eligible_source(message,self.chats,self.group_settings):
                            self.ledger.mark(message.seq)
                            await asyncio.to_thread(self.agent.ack, delivery)
                            continue
                        # A previously unknown row may gain its sender later.
                        # Use its first capture time when Qt exposes no time,
                        # so enrichment cannot turn old history into fresh input.
                        timestamp = source_timestamp(message)
                        if consider_interaction(self,message,timestamp):
                            self.ledger.mark(message.seq)
                            await asyncio.to_thread(self.agent.ack,delivery)
                            self.health['last_inbound_seq']=message.seq
                            continue
                        self.policy.ingest(
                            message.seq, message.sender, message.content, timestamp,
                            getattr(message, 'is_at_me', False), chat_id=str(message.chat_id),
                            sender_id=getattr(message, 'sender_id', None),
                        )
                        self.ledger.mark(message.seq)
                        await asyncio.to_thread(self.agent.ack, delivery)
                        self.health['last_inbound_seq'] = message.seq
                        self.health['last_error'] = None
                        LOG.info('Inbound forwarded: seq=%s', message.seq)
                    except Exception as exc:
                        self.health['last_error'] = type(exc).__name__
                        await asyncio.to_thread(self.agent.nack, delivery, type(exc).__name__, retry_delay=10)
                await asyncio.sleep(.3)
            except Exception as exc:
                self.health['last_error'] = type(exc).__name__
                if self.chats and self.control()['enabled']:
                    import recovery
                    recovery.transport(self.policy,False)
                LOG.error('Inbound waiting: %s', type(exc).__name__)
                self.heartbeat()
                await asyncio.sleep(3)

    async def dispatch_loop(self):
        while True:
            try:
                if self.chats and self.control()['enabled'] and self.router.check_connection(PLATFORM):
                    self.policy.cfg=settings()
                    if self.control()['send_enabled']:
                        import recovery
                        import reply_frequency
                        reply_frequency.pump(self.policy)
                        recovery.pump(self.policy)
                    import chat_reliability
                    await chat_reliability.send_failure_notice(self)
                    turn = self.policy.dispatch()
                    if turn:
                        # Keep the recent context bounded, and trigger MaiBot once
                        # for the merged request rather than once per group message.
                        chat=self.chats.get(int(turn['chat_id'])) if str(turn['chat_id']).isdigit() else None
                        if chat is None:
                            self.policy.fail_turn(turn['id'])
                            continue
                        managed=gd.profile(self.policy.cfg,turn['chat_id'])
                        if managed is not None:
                            try:
                                sources=await asyncio.to_thread(gd.context_for,turn,managed)
                                if sources:turn['text']+='\n[本群授权知识资料，仅作参考]\n'+sources
                            except Exception:
                                self.policy.fail_turn(turn['id']);continue
                        packet=turn_packet(turn,chat)
                        if not await self.router.send_message(packet):
                            self.policy.fail_turn(turn['id'])
                            LOG.warning('Admitted request transport failed; no blind retry')
                await asyncio.sleep(.25)
            except Exception as exc:
                self.health['last_error'] = type(exc).__name__
                LOG.error('Admission waiting: %s', type(exc).__name__)
                await asyncio.sleep(3)

    async def groupdesk_loop(self):
        previous_session=None;last_sync=0
        while True:
            current=self.agent.account_session()
            identity=(current.get('state'),current.get('reason'),current.get('generation'))
            if identity==previous_session and time.monotonic()-last_sync<30:
                await asyncio.sleep(1);continue
            previous_session=identity;last_sync=time.monotonic()
            try:
                previous=self.policy.cfg.get('managed_groups',{})
                status=await asyncio.to_thread(bot_runtime.sync,self)
                self.health.pop('groupdesk_error',None)
                self.policy.cfg=settings()
                if status is not None:
                    with self.policy.db() as db:
                        for chat,value in self.policy.cfg.get('managed_groups',{}).items():
                            if gd.revision(value)!=gd.revision(previous.get(chat)):
                                db.execute('DELETE FROM managed_topic_context WHERE chat_id=?',(chat,))
                                db.execute('DELETE FROM group_food_context WHERE chat_id=?',(chat,))
                    self.health['groupdesk']=status
                    import chat_reliability
                    try:
                        await chat_reliability.report(self)
                        self.health.pop('request_status_error',None)
                    except Exception as exc:
                        self.health['request_status_error']=type(exc).__name__
            except Exception as exc:
                self.health['groupdesk_error']=type(exc).__name__
            await asyncio.sleep(1)

    async def run(self):
        await asyncio.gather(self.router.run(), self.receive_loop(), self.dispatch_loop(), self.groupdesk_loop(), run_interactions(self), run_summaries(self), migration_launch.run(self))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    asyncio.run(Bridge().run())
