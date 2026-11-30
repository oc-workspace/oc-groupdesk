"""Execute the actual production message builder with synthetic dependencies."""
import ast
from contextvars import ContextVar
from datetime import datetime
import os
from pathlib import Path
import sys
from types import ModuleType,SimpleNamespace as N
import unittest
from unittest.mock import patch

import chat_reliability
import test_native_queue as native_queue


def load_function(path,name,namespace):
    tree=ast.parse(Path(path).read_text())
    node=next(n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name==name)
    node.decorator_list=[]
    node.returns=None
    for arg in (*node.args.posonlyargs,*node.args.args,*node.args.kwonlyargs):
        arg.annotation=None
    module=ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[]))
    exec(compile(module,str(path),'exec'),namespace)
    return namespace[name]


class RealSendEntryTests(unittest.TestCase):
    setUp=native_queue.NativeQueueTests.setUp
    ingest=native_queue.NativeQueueTests.ingest

    def prepare(self):
        root=Path(os.environ['RELIABILITY_RUNTIME'])
        self.ingest(100,'A synthetic direct question?')
        self.now+=5
        turn=self.p.dispatch()
        self.assertIsNotNone(turn)
        bound=ModuleType('group_guard')
        bound.TURN=ContextVar('test_native_turn',default=None)
        bound.policy=lambda:self.p
        bound.stamp_outbound=load_function(root/'limits/group_guard.py','stamp_outbound',
            {'TURN':bound.TURN,'policy':bound.policy})
        modules=patch.dict(sys.modules,{'group_guard':bound})
        modules.start();self.addCleanup(modules.stop)
        self.bound=bound;self.turn=turn
        bound.TURN.set(turn['id'])
        stream=N(platform='wechat_linux',account_id='synthetic-bot',scope='group',
            group_id='bowxt:16',group_name='Synthetic group',context=None,session_id='synthetic-session')
        self.manager=N(get_session_by_session_id=lambda _:stream)
        namespace={'_chat_manager':self.manager,'get_bot_account':lambda *args:'synthetic-bot',
            'time':N(time=lambda:self.now),'datetime':datetime,'GroupInfo':N,
            '_inherit_platform_io_route_metadata':lambda _: {'synthetic_route':'preserved'},
            'SessionMessage':N,'MessageInfo':N,'UserInfo':N,'global_config':N(bot=N(nickname='Synthetic Bot')),
            '_clone_message_sequence':lambda value:list(value),'_build_processed_plain_text':lambda _:'Synthetic answer',
            '_detect_outbound_message_flags':lambda _:dict(is_emoji=False,is_picture=False,is_command=False)}
        self.build=load_function(root/'patched/send_service.py','_build_outbound_session_message',namespace)
        self.stream=stream
        return turn

    def test_real_builder_prevents_completion_before_delayed_bridge_admission(self):
        turn=self.prepare()
        anchor=N(platform='wechat_linux',message_info=N(group_info=N(group_id='bowxt:16')),
            message_id='bowxt-in-turn-'+turn['id'])
        anchor.deepcopy=lambda:anchor
        message=self.build(['synthetic-text'],'synthetic-session','Synthetic answer',anchor)
        self.assertEqual(message.message_info.additional_config['gt_limit_turn'],turn['id'])
        self.assertEqual(message.message_info.additional_config['gt_reply_source_id'],anchor.message_id)
        self.assertEqual(message.message_info.additional_config['synthetic_route'],'preserved')
        self.assertFalse(chat_reliability.complete_bound_turn())
        self.now+=3
        # Run the existing native send admission against the real Policy DB,
        # after the model loop has finished and the bridge message arrives.
        self.p.reserve_send('synthetic-send',turn['id'],chat_id='16')
        self.p.finish_send('synthetic-send','sent')
        with self.p.db() as db:
            self.assertEqual(db.execute('SELECT status FROM turns WHERE id=?',(turn['id'],)).fetchone()[0],'sent')

    def test_unattributed_send_does_not_mark_another_active_request_as_sending(self):
        turn=self.prepare()
        self.bound.TURN.set(None)
        message=self.build(['text'],'synthetic-session','Synthetic answer')
        self.assertEqual(message.message_info.additional_config['gt_limit_turn'],'unattributed')
        with self.p.db() as db:
            self.assertIsNone(db.execute('SELECT stage FROM request_outcomes WHERE turn_id=?',(turn['id'],)).fetchone())

    def test_missing_stream_never_marks_a_send_in_flight(self):
        turn=self.prepare()
        self.manager.get_session_by_session_id=lambda _:None
        self.build.__globals__['logger']=N(error=lambda *args:None)
        self.assertIsNone(self.build(['text'],'missing','Synthetic answer'))
        with self.p.db() as db:
            self.assertIsNone(db.execute('SELECT stage FROM request_outcomes WHERE turn_id=?',(turn['id'],)).fetchone())


if __name__=='__main__':unittest.main()
