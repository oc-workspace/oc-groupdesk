import {test} from 'node:test';
import assert from 'node:assert/strict';
import {validateGeneratedSummary,resolveSummaryOutput,SummaryOutputError,type SummaryOutputDiagnostic} from '../server/summaries/output-validation.js';
import {HttpError} from '../server/security.js';
const report='一、整体评价\n本时段只有简短交流。\n二、重点话题总结\n本时段没有可展开的重点话题。\n三、其他话题\n今日高光时刻：没有可确认的高光。\n散场彩蛋：下次继续交流。';
test('valid acknowledgement-prefixed report is cleaned without losing its sections',()=>{
 for(const prefix of ['已收到记录。\n','**已收到**，以下是报告：\n']){const result=validateGeneratedSummary(prefix+report,'news','zh-CN');assert.equal(result.report,report);assert.equal(result.removed_preamble,true);}
 assert.equal(validateGeneratedSummary(report,'news','zh-CN').removed_preamble,false);
});
test('English and Japanese acknowledgement wrappers preserve localized contracts',()=>{
 for(const [language,prefix,body] of [
  ['en','I received the records.\n','I. Overall assessment\nBrief greetings.\nII. Main topics\nNo substantial topics in this period.\nIII. Other topics\nHighlights: No confirmed highlight.\nClosing note: See you.'],
  ['ja','承知しました。\n','一、全体評価\n短い挨拶でした。\n二、主な話題\nこの期間に掘り下げる主な話題はありません。\n三、その他の話題\n今日のハイライト：特にありません。\n締めのひとこと：また今度。']
 ])assert.equal(validateGeneratedSummary(prefix+body,'news',language).report,body);
});
test('confirmation-only, incomplete sections, long wrappers and custom formats are not silently accepted',()=>{
 for(const body of ['已收到','请选择总结范围，收到后我会开始整理本次报告。','已收到\n一、整体评价\n只有一章','已收到'+ 'x'.repeat(301)+'\n'+report])assert.throws(()=>validateGeneratedSummary(body,'news','zh-CN'),SummaryOutputError);
 assert.throws(()=>validateGeneratedSummary('已收到\n'+report,'custom','zh-CN'),SummaryOutputError);
});
test('one correction uses a second attempt and diagnostics never contain content',async()=>{
 const events:SummaryOutputDiagnostic[]=[];let calls=0;
 const result=await resolveSummaryOutput(async attempt=>{assert.equal(attempt,++calls);return attempt===1?'已收到 synthetic-private-content':report;},'news','zh-CN',async e=>{events.push(e);},()=>{});
 assert.equal(result,report);assert.equal(calls,2);assert.deepEqual(events.map(e=>e.code),['summary_confirmation','accepted']);assert.match(events[0].sha256,/^[a-f0-9]{64}$/);assert(!JSON.stringify(events).includes('synthetic-private-content'));
});
test('two invalid outputs fail with a strict retry cap',async()=>{
 let calls=0;const events:SummaryOutputDiagnostic[]=[];
 await assert.rejects(resolveSummaryOutput(async()=>{calls++;return '请选择总结时间范围，请确认之后再继续。';},'news','zh-CN',async e=>{events.push(e);},()=>{}),/自动纠正一次后仍不合格/);assert.equal(calls,2);assert.equal(events.length,2);
});
test('structural repair is allowed once and a valid first output needs no extra call',async()=>{
 let calls=0;assert.equal(await resolveSummaryOutput(async()=>++calls===1?'这是缺少全部必需章节的一段合成总结文本，只用于测试格式修复。':report,'news','zh-CN',async()=>{},()=>{}),report);assert.equal(calls,2);
 calls=0;await resolveSummaryOutput(async()=>{calls++;return report;},'news','zh-CN',async()=>{},()=>{});assert.equal(calls,1);
});
test('transport, untrusted timestamps, cancellation and failed diagnostic writes never trigger extra calls',async()=>{
 for(const where of ['transport','validation','record']){let calls=0;const failure=new HttpError(502,'synthetic failure');await assert.rejects(resolveSummaryOutput(async()=>{calls++;if(where==='transport')throw failure;return report;},'news','zh-CN',async()=>{if(where==='record')throw failure;},()=>{if(where==='validation')throw failure;}),e=>e===failure);assert.equal(calls,1);}
});


test('specific safe validation detail reaches diagnostics, retry feedback and the final error',async()=>{
 const events:SummaryOutputDiagnostic[]=[];let calls=0;
 await assert.rejects(resolveSummaryOutput(async(attempt,feedback)=>{calls++;if(attempt===2)assert.match(feedback||'',/缺少或顺序错误/);return '这是合成的无章节正文，其中私有占位词 synthetic-private-body 不应写入诊断。';},'news','zh-CN',async e=>{events.push(e);},()=>{}),/缺少或顺序错误/);
 assert.equal(calls,2);assert(events.every(e=>e.detail?.includes('缺少或顺序错误')));assert(!JSON.stringify(events).includes('synthetic-private-body'));
});
