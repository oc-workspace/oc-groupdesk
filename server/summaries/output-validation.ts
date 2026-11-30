import {createHash} from 'node:crypto';
import {HttpError} from '../security.js';
import {builtinSummarySlugs} from './templates.js';
import {summaryReportStart,validateSummaryReport} from './report-contract.js';
const confirmation=/^(?:已收到|收到.{0,10}记录|请选择|please (?:select|choose)|I (?:have )?received|受け取りました|承知しました)/iu;
export class SummaryOutputError extends HttpError{
 constructor(public code:'summary_confirmation'|'summary_structure',public detail=''){
  super(502,code==='summary_confirmation'?'模型返回了操作确认而非总结，自动纠正一次后仍不合格，请重新生成':'总结格式不完整'+(detail?'：'+detail:'')+'；自动纠正一次后仍不合格，请重新生成');
 }
}
export function validateGeneratedSummary(raw:string,slug:string,language:string){
 let report=raw.trim(),removed_preamble=false;
 if(confirmation.test(report.replace(/^[*_\s]+/u,''))){
  const start=summaryReportStart(report,language);
  // Only a short acknowledgement before a valid built-in report can be removed.
  if(!builtinSummarySlugs.includes(slug as typeof builtinSummarySlugs[number])||start<=0||start>300)throw new SummaryOutputError('summary_confirmation');
  report=report.slice(start);removed_preamble=true;
 }
 if(report.length<20||report.length>10000)throw new SummaryOutputError('summary_structure','总结正文长度需为20—10000字符');
 try{report=validateSummaryReport(report,slug,language);}catch(e){if(e instanceof HttpError&&e.status===502)throw new SummaryOutputError('summary_structure',e.message.replace(/^总结格式不完整：/u,'').replace(/，请补齐或重新生成$/u,'').slice(0,240));throw e;}
 return {report,removed_preamble};
}
export type SummaryOutputDiagnostic={attempt:number;characters:number;sha256:string;code:string;removed_preamble:boolean;detail?:string};
export const summaryRepairPrompt='\n【最终输出纠正】上次输出未通过确认语或报告结构检查。本次必须直接生成最终总结，不确认收到、不询问模板或范围、不等待下一步。严格遵守上述最终报告格式契约。材料少或没有重点话题时按契约如实说明；不得虚构内容或原始时间。';
export async function resolveSummaryOutput(generate:(attempt:number,feedback?:string)=>Promise<string>,slug:string,language:string,record:(event:SummaryOutputDiagnostic)=>Promise<void>,validate:(report:string)=>void){
 let feedback='';
 for(let attempt=1;attempt<=2;attempt++){
  // Network, truncation and cancellation failures are not content-repair retries.
  const raw=await generate(attempt,feedback);
  const diagnostic:SummaryOutputDiagnostic={attempt,characters:raw.length,sha256:createHash('sha256').update(raw).digest('hex'),code:'accepted',removed_preamble:false};
  let result;
  try{result=validateGeneratedSummary(raw,slug,language);validate(result.report);}
  catch(e){diagnostic.code=e instanceof SummaryOutputError?e.code:'other_validation';if(e instanceof SummaryOutputError&&e.detail)diagnostic.detail=e.detail;await record(diagnostic);if(e instanceof SummaryOutputError&&attempt===1){feedback=e.detail;continue;}throw e;}
  await record({...diagnostic,removed_preamble:result.removed_preamble});return result.report;
 }
 throw new Error('Unreachable summary validation state');
}
