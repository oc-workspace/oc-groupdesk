import type express from 'express';
import {randomUUID} from 'node:crypto';
import {z} from 'zod';
import {transaction,audit} from '../db.js';
import {requireCondition} from '../security.js';
import {resolveWindow} from '../../shared/summaries.js';
import {summaryCommandMode,summaryCommandTexts,summaryWindowKind,focusedSummary} from '../../shared/summary-commands.js';
import {enqueue,group,settings,language} from './core.js';

const command=z.object({
 external_id:z.string().min(1).max(200),
 epoch:z.string().regex(/^[a-f0-9]{32}$/),
 seq:z.number().int().positive(),
 server_id:z.string().regex(/^[1-9][0-9]{0,20}$/),
 sender_id:z.string().trim().min(1).max(200),
 sender_name:z.string().trim().min(1).max(500).nullable(),
 source_at:z.string().datetime({offset:true}),
 text:z.enum(summaryCommandTexts)
});

export function registerSummaryCommands(app:express.Express){
 app.post('/api/runtime/summaries/command',async(req,res)=>{
  const b=command.parse(req.body),at=Date.parse(b.source_at),now=Date.now();
  requireCondition(at<=now+30000&&at>=now-600000,409,'群命令已过期或时间无效');
  const result=await transaction(async db=>{
   const found=(await db.query('SELECT id FROM groups WHERE deleted_at IS NULL AND external_id=$1 FOR UPDATE',[b.external_id])).rows[0];
   requireCondition(found,404,'群不存在');
   const g=await group(found.id,db);
   requireCondition(!req.runtimeGroups||req.runtimeGroups.includes(g.external_id),403,'此适配器未授权该群');
   const s=await settings(g.id,db);requireCondition(g.enabled&&s.config.enabled&&s.config.group_command_enabled===true,409,'本群未启用群命令总结');
   const mode=summaryCommandMode(b.text),kind=summaryWindowKind(mode),focus=focusedSummary(mode);
   const bounds=resolveWindow({kind},s.config.timezone,at);
   const source=(await db.query("SELECT id FROM summary_jobs WHERE group_id=$1 AND trigger_kind='group_command' AND trigger_source_epoch=$2 AND trigger_source_seq=$3",[g.id,b.epoch,b.seq])).rows[0];
   const candidate=source?.id?(await db.query('SELECT * FROM summary_jobs WHERE id=$1',[source.id])).rows[0]:
    (await db.query(`SELECT * FROM summary_jobs WHERE group_id=$1 AND wants_publish AND window_start=$2
      AND ($3='today' OR window_end=$4) AND window_end<=$4
      AND (CASE WHEN trigger_kind='group_command' THEN (trigger_mode IN ('previous_day_focus','today_focus'))=$5 ELSE NOT $5 END)
      AND status IN ('waiting_source','reading','queued','generating','delivery_ready','delivering','sent','uncertain')
      ORDER BY CASE WHEN status='sent' THEN 0 WHEN status='uncertain' THEN 2 ELSE 1 END,created_at DESC LIMIT 1`,
      [g.id,bounds.start,kind,bounds.end,focus])).rows[0];
   const created=!candidate;
   let j=candidate;
   if(!j){
    const id=await enqueue(db,g.id,{kind},true,randomUUID(),at);
    await db.query("UPDATE summary_jobs SET trigger_kind='group_command',trigger_mode=$2,trigger_actor_id=$3,trigger_actor_name=$4,trigger_source_epoch=$5,trigger_source_seq=$6,trigger_source_server_id=$7 WHERE id=$1",[id,mode,b.sender_id,b.sender_name,b.epoch,b.seq,b.server_id]);
    await audit('group_command','summary.command_queued',id,{group_id:g.id,sender_id:b.sender_id,mode,source_seq:b.seq},db);
    j=(await db.query('SELECT * FROM summary_jobs WHERE id=$1',[id])).rows[0];
   }
   const notify=(created||Boolean(source))&&['waiting_source','reading','queued','generating','delivery_ready','delivering'].includes(j.status);
   const lang=j.config?.language||language(g,s.config);
   const notice=notify?{notify_started:true,start_notice_text:lang==='en'?'Starting the summary, please wait.':lang==='ja'?'まとめの作成を始めます。少々お待ちください。':'开始制作总结，稍等'}:{notify_started:false};
   if(source)return {state:'already_processed',job_id:j.id,window_end:j.window_end,...notice};
   if(j.status!=='sent')return {state:j.status==='uncertain'?'uncertain':'in_progress',job_id:j.id,window_end:j.window_end,...notice};
   const part=(await db.query('SELECT body,wechat_server_id FROM summary_parts WHERE job_id=$1 AND ordinal=0',[j.id])).rows[0];
   if(!part?.wechat_server_id)return {state:'reference_unavailable',job_id:j.id,window_end:j.window_end};
   return {state:'already_sent',job_id:j.id,window_end:j.window_end,server_id:part.wechat_server_id,anchor_text:part.body};
  });res.json(result);
 });
}
