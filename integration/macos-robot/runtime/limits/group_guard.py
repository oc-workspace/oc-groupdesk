"""MaiBot attempt guard. No model input/output or credentials are persisted."""
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import replace
import asyncio
import json
import os
import re

from policy import Policy, Denied, greeting_candidate

TURN = ContextVar('gt_limit_turn', default=None)
GREETING_INPUT = ContextVar('gt_greeting_input',default=None)
BACKGROUND = re.compile(r'\[近期群聊节选，仅作背景\]\n.*?(?=\n\[当前需要回应的消息\])', re.S)
MARKER = re.compile(r'\[GT_REQUEST_ID:[0-9a-f]{32}\]')


def compact_request(request, turn_id, maximum, serialize):
    """Drop redundant old bridge backgrounds, then safe old text items.

    Never truncate persona/system instructions, the current marked input or
    structured tool/replay dependencies. Oversized protected input still fails
    the existing size gate rather than silently losing its current question.
    """
    from src.llm_models.payload_content.context_item import ContextTextPart
    marker='[GT_REQUEST_ID:'+turn_id+']'
    changed=False
    items=[]
    for item in request.context_items:
        if type(item).__name__ not in {'SystemMessageItem','UserMessageItem','AssistantMessageItem'} or getattr(item,'replay',None):
            items.append(item); continue
        parts=[]; item_changed=False
        for part in item.parts:
            if not isinstance(part,ContextTextPart): parts.append(part); continue
            text=part.text
            def prune(match):
                previous=list(MARKER.finditer(text,0,match.start()))
                if previous and previous[-1].group()!=marker:
                    return '[近期群聊节选，仅作背景]\n[较早背景已省略]'
                return match.group()
            short=BACKGROUND.sub(prune,text)
            item_changed |= short!=text
            parts.append(ContextTextPart(short))
        items.append(replace(item,parts=tuple(parts)) if item_changed else item)
        changed |= item_changed
    request.context_items=items
    def snapshot():
        value=json.dumps(serialize(request),ensure_ascii=False,default=str)
        return value,len(value.encode('utf-8'))
    serialized,size=snapshot()
    # Removing a standalone old conversational message is safe only for a
    # plain text history. A tool chain is kept intact and may be rejected.
    plain=all(type(i).__name__ in {'SystemMessageItem','UserMessageItem','AssistantMessageItem'} and not getattr(i,'replay',None) for i in items)
    if size>maximum and plain:
        last=items[-1] if items else None
        for item in list(items):
            if size<=maximum: break
            if item is last or type(item).__name__=='SystemMessageItem': continue
            if any(marker in getattr(p,'text','') for p in item.parts): continue
            items=[i for i in items if i is not item];request.context_items=items
            changed=True;serialized,size=snapshot()
    return serialized,size,changed


def policy():
    return Policy(os.environ.get('GT_LIMITS_STATE','/limits-state'))


def authorize_fast_reply(text):
    """Only bridge-classified active turns may bypass the Replyer model."""
    identifier=TURN.get()
    return bool(identifier and policy().authorize_fast_reply(identifier,text))


def bind_source_turn(message):
    """Bind the long-lived reasoning parent before planner/replyer tasks fork.

    Only bridge-assigned transport metadata, not a marker inside user text,
    can switch the parent to a new admitted request.
    """
    TURN.set(None)
    GREETING_INPUT.set(None)
    info=getattr(message,'message_info',None)
    config=getattr(info,'additional_config',None) or {}
    identifier=config.get('gt_limit_turn')
    active=policy().active_turn()
    if (not active or identifier!=active['id'] or
            getattr(message,'message_id',None)!='bowxt-in-turn-'+active['id'] or
            getattr(message,'platform',None)!='wechat_linux'):
        from src.llm_models.exceptions import ReqAbortException
        raise ReqAbortException('GT source binding: no_matching_admitted_input')
    if active.get('chat_id') and (
            config.get('gt_chat_id')!=active['chat_id'] or
            getattr(getattr(info,'group_info',None),'group_id',None)!='bowxt:'+active['chat_id']):
        from src.llm_models.exceptions import ReqAbortException
        raise ReqAbortException('GT source binding: group_mismatch')
    TURN.set(identifier)
    greeting=config.get('gt_greeting')
    if active.get('greeting') and isinstance(greeting,dict) and greeting_candidate(str(greeting.get('text',''))):
        GREETING_INPUT.set(dict(greeting,turn_id=identifier))


class Attempt:
    def __init__(self, identifier):
        self.identifier=identifier
        self.tokens=None

    def record(self, usage):
        if usage is not None:
            value=getattr(usage,'total_tokens',0)
            if isinstance(value,int) and value>0: self.tokens=value


@asynccontextmanager
async def guarded_attempt(task, purpose, request):
    from src.llm_models.exceptions import ReqAbortException
    from src.llm_models.request_snapshot import serialize_client_request_snapshot
    p=policy()
    try:
        turn=p.active_turn()
        if not turn or task not in p.cfg['task_output_tokens']:
            raise Denied('no_active_turn_or_background')
        maximum=p.cfg['task_output_tokens'][task]
        if task=='replyer' and turn['article']: maximum=p.cfg['article_output_tokens']
        if not hasattr(request,'max_tokens'): raise Denied('unsupported_request')
        original=json.dumps(serialize_client_request_snapshot(request),ensure_ascii=False,default=str)
        if '[GT_REQUEST_ID:'+turn['id']+']' not in original:
            raise Denied('request_not_for_active_turn')
        if TURN.get() and TURN.get()!=turn['id']:
            raise Denied('stale_task')
        import groupdesk_runtime as gd
        managed=gd.profile(p.cfg,turn.get('chat_id',''))
        greeting=GREETING_INPUT.get()
        persona_mode='article' if turn.get('article') else 'ordinary'
        if turn.get('greeting') and task=='planner' and greeting and greeting['turn_id']==turn['id'] and (not managed or managed['policy']['persona']=='gt-persona'):
            from greeting_request import simplify_greeting_request
            with p.db() as db:
                fresh=not db.execute('SELECT 1 FROM attempts WHERE turn_id=?',(turn['id'],)).fetchone()
            if simplify_greeting_request(request,greeting,fresh_turn=fresh):
                persona_mode='short'
                maximum=min(maximum,256)
                with p.db() as db:p.count(db,'greeting_request_slimmed')
        bundle=None
        if task in {'planner','replyer'}:
            try:
                from persona_runtime import bind_request
                discussion=[t['name'] for t in p.cfg.get('group_priority_topics',{}).get(turn.get('chat_id',''),[]) if t.get('detailed')]
                names=json.loads(turn.get('managed_topics','[]'))
                if managed:discussion=[t['name'] for t in managed['topics'] if t['name'] in names and t['policy']['reply_depth']=='detailed']
                bundle=bind_request(request,persona_mode,discussion_topics=discussion,managed_profile=managed,managed_topics=names)
            except (OSError,ValueError,KeyError):
                raise Denied('persona_skill_unavailable') from None
        if task in {'planner','replyer'}:
            import recovery
            recovery.bind(p,request,turn['id'])
            import latency
            latency.bind(p,request,turn['id'],task)
            import reply_length
            reply_length.bind(p,request,turn,task)
            import newcomer_welcome
            newcomer_welcome.bind(p,request,turn,task)
        request.max_tokens=min(request.max_tokens or maximum,maximum)
        # Remove plugin/body overrides that could bypass the output cap.
        for field in ('max_tokens','max_completion_tokens','max_output_tokens'):
            if field in request.extra_params:
                request.extra_params[field]=min(int(request.extra_params[field]),maximum)
        serialized,size,compacted=compact_request(request,turn['id'],p.cfg['max_request_bytes'],serialize_client_request_snapshot)
        if '[GT_REQUEST_ID:'+turn['id']+']' not in serialized:
            raise Denied('request_not_for_active_turn')
        if compacted:
            with p.db() as db: p.count(db,'request_context_compacted')
        old=TURN.get()
        if old and old!=turn['id']:
            raise Denied('stale_task')
        identifier,turn_id=p.reserve_model(task,size,request.max_tokens,expected_turn_id=turn['id'])
        if bundle:
            from persona_runtime import record_binding
            try:record_binding(p,identifier,turn,bundle,task)
            except Exception:
                p.settle_model(identifier,0)
                raise Denied('persona_binding_audit_failed') from None
        TURN.set(turn_id)
        import chat_reliability
        chat_reliability.stage(p,turn_id,task)
    except (Denied,OSError,ValueError,TypeError) as exc:
        # ReqAbortException is explicitly not retried by MaiBot's orchestrator.
        reason=str(exc) if isinstance(exc,Denied) and re.fullmatch(r'[a-z_]{1,64}',str(exc)) else type(exc).__name__
        raise ReqAbortException('GT admission/budget gate: '+reason) from None
    attempt=Attempt(identifier)
    failure=None
    try:
        try:
            # Leave five seconds for delivery; a second model call shares the
            # same turn deadline instead of receiving a fresh full timeout.
            async with asyncio.timeout(max(0.1, turn['expires'] - p.clock() - 5)):
                yield attempt
        except TimeoutError as exc:
            failure=exc
            raise ReqAbortException('GT turn deadline reached') from None
        except Exception as exc:
            failure=exc
            # Compare only in memory; never retain the provider response/body.
            current=exc
            for _ in range(4):
                message=str(current).lower()
                status=getattr(current,'status_code',None)
                if 'per-model cooldown' in message or 'model is unavailable' in message:
                    p.open_circuit(300,'model_unavailable');break
                if status==429:
                    p.open_circuit(120,'provider_rate_limit');break
                current=current.__cause__
                if current is None:break
            raise
    finally:
        # Shield settlement from cancellation. If the process dies, the reserve
        # remains charged in SQLite and the next day starts a fresh budget.
        await asyncio.shield(asyncio.to_thread(p.settle_model,identifier,attempt.tokens))
        if failure is not None:
            import chat_reliability
            chat_reliability.model_failed(p,turn_id,task,failure)


def stamp_outbound(message):
    """Require the context of the task which generated this response."""
    identifier=TURN.get()
    config=message.message_info.additional_config
    if config is None:
        config={}
        message.message_info.additional_config=config
    config['gt_limit_turn']=identifier or 'unattributed'
    if identifier:
        import chat_reliability
        chat_reliability.stage(policy(),identifier,'sending')
    return message
