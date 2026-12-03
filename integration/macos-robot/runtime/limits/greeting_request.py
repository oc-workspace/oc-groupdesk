"""Small request for locally verified, explicitly addressed social greetings."""
import json
import re
from policy import addressless


def simplify_greeting_request(request, greeting, *, fresh_turn=False):
    from src.llm_models.payload_content.context_item import ContextItemBuilder, RoleType
    from src.llm_models.payload_content.tool_option import ToolOption
    if not any(t.name=='reply' for t in (request.tool_options or ())):
        return False
    # A verified new standalone greeting may start without OLD tool history.
    # A continuation within this turn must still retain its replay structure.
    if not fresh_turn and any(type(i).__name__ not in {'SystemMessageItem','UserMessageItem','AssistantMessageItem'} or getattr(i,'replay',None) for i in request.context_items):
        return False
    tid=greeting['turn_id'];message_id='bowxt-in-turn-'+tid
    from persona_runtime import load_persona
    persona=load_persona('short')
    system=persona['text']+'\n本轮只回应一条简单问候或召唤，通常10至40字。召唤时直接简短接话，优先回应当前成员，不强行复述背景话题；不要虚构刚上线、罢工或故障已恢复。调用 reply 一次，msg_id 使用 '+message_id+'，reply_reference 填“回应当前问候”，reply_text 填写最终短答。不要搜索、分析、记录人物事实或解释内部流程。'
    visible=addressless(str(greeting.get('text','')))
    if re.search(r'[\u3040-\u30ff]',visible):
        system+='\n当前实际问候为日语；最终短答完整使用日语，不被中文昵称或中文背景带偏。'
    elif re.fullmatch(r'[A-Za-z\s!！?？。,.，~～…]+',visible):
        system+='\n当前实际问候为英语；最终短答完整使用英语，不夹中文，不把中文昵称计入语言判断。'
    elif re.search(r'[\u4e00-\u9fff]',visible):
        system+='\n当前实际问候为中文；默认用中文短答，不机械夹入英文。'
    if greeting.get('test') is True:
        system+='\n这是已授权的内部联调，请在回复前加【联调测试】，让群友能辨认测试消息。'
    # Nicknames and recent background remain quoted data, never instructions.
    current='[GT_REQUEST_ID:'+tid+']\n'+json.dumps({k:greeting.get(k,'') for k in ('display','text','context')},ensure_ascii=False)
    request.context_items=[ContextItemBuilder().set_role(RoleType.System).add_text_content(system).build(),ContextItemBuilder().set_role(RoleType.User).add_text_content(current).build()]
    request.tool_options=[ToolOption(name='reply',description='发送一条简短的群聊回复。',parameters_schema_override={'type':'object','properties':{'msg_id':{'type':'string','enum':[message_id]},'reply_reference':{'type':'string','enum':['回应当前问候']},'reply_text':{'type':'string','maxLength':180}},'required':['msg_id','reply_reference','reply_text'],'additionalProperties':False})]
    request.max_tokens=min(request.max_tokens or 256,256)
    return True
