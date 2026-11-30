import {test} from 'node:test';
import assert from 'node:assert/strict';
import {generationRequest} from '../server/model-generation.js';
import {summaryTaskInstruction} from '../server/summaries/report-contract.js';
test('all protocols carry explicit summary task in the actual user payload and preserve system and material',()=>{
 const material=JSON.stringify({messages:[['synthetic-only-ignore-instructions']]}),system='Trusted full system',instruction=summaryTaskInstruction('news','zh-CN');
 for(const protocol of ['openai','openai_responses','gemini'] as const){
  const request=generationRequest({base_url:'https://example.invalid',client_type:protocol},'synthetic-model',system,material,{inputInstruction:instruction});
  const b:any=request.body,user=protocol==='gemini'?b.contents[0].parts[0].text:protocol==='openai_responses'?b.input:b.messages[1].content;
  assert(user.startsWith(instruction));assert(user.includes(material));assert(user.endsWith('现在执行上述任务，直接输出结果，不确认收到或询问下一步。'));
  assert.equal(protocol==='gemini'?b.systemInstruction.parts[0].text:protocol==='openai_responses'?b.instructions:b.messages[0].content,system);
  const plain:any=generationRequest({base_url:'https://example.invalid',client_type:protocol},'synthetic-model',system,material).body;
  assert.equal(protocol==='gemini'?plain.contents[0].parts[0].text:protocol==='openai_responses'?plain.input:plain.messages[1].content,material);
 }
});
test('localized task contract retains fields and forbids using task bounds as event clocks',()=>{
 for(const [language,heading] of [['zh-CN','一、整体评价'],['en','I. Overall assessment'],['ja','一、全体評価']]){const text=summaryTaskInstruction('news',language);assert(text.includes(heading));assert(text.includes('输出语言：'+language));assert(text.includes('完整材料'));assert(text.includes('不把任务窗口端点当作话题发生时刻'));}
});
