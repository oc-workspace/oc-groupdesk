import {installationReportSchema} from '../shared/installation-diagnostics.js';
import {saveReports,installationSummary} from './installation-diagnostics.js';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import type express from 'express';
import {spawn} from 'node:child_process';
import {randomUUID} from 'node:crypto';
import {mkdir,readFile,writeFile,rename,lstat} from 'node:fs/promises';
import path from 'node:path';
import {z} from 'zod';
import {controlPool,controlTransaction,pool,audit} from './db.js';
import {ensureAdminAlias,withBot} from './bot-workspaces.js';
import {accessibleBot} from './user-access.js';
import {allowed} from '../shared/user-permissions.js';
import {digest,token,requireCondition} from './security.js';

const setupRequests=new Set<string>();
const activeJobs=new Map<string,{id:string;cancel:()=>void}>();
const actions=['cancel','prepare','login','permissions','probe','capture','connect','start','stop','review-send'] as const;
const input=z.object({action:z.enum(actions),confirmed:z.literal(true),license_accepted:z.boolean().optional(),
 account:z.string().max(128).regex(/^[A-Za-z0-9_-]+$/).optional(),native_ids:z.array(z.string().regex(/^[A-Za-z0-9_-]+@chatroom$/)).max(10).optional()}).strict();
export function macNativeEnvironment(){
 const bundle=process.env.GROUPDESK_MAC_NATIVE_BUNDLE,root=process.env.GROUPDESK_MAC_NATIVE_ROOT;
 return process.platform==='darwin'&&bundle&&root?{bundle:path.resolve(bundle),root:path.resolve(root)}:null;
}
async function json(p:string){return JSON.parse(await readFile(p,'utf8'));}
async function save(p:string,v:unknown){const t=p+'.'+randomUUID();await writeFile(t,JSON.stringify(v),{mode:0o600,flag:'wx'});await rename(t,p);}
async function context(req:express.Request){
 const env=macNativeEnvironment();requireCondition(env,409,'请在Mac安装包打开的本机站点使用自动准备；其他设备继续使用安装指引');
 const id=z.uuid().parse(req.params.id),bot=await accessibleBot(req.admin!,id);
 requireCondition(bot.owner_user_id===req.admin!.id&&allowed(req.admin!,'bots.manage'),403,'只能由机器人所有人在自己的本机准备');
 const task=(await controlPool.query('SELECT * FROM managed_bot_onboarding WHERE bot_id=$1',[id])).rows[0];
 requireCondition(task?.deployment_mode==='self_hosted'&&task.device_kind==='computer',409,'请先选择部署到自己的电脑');
 const directory=path.join(env.root,'robots',id),folder=path.join(env.root,'run','native-setup');await mkdir(folder,{recursive:true,mode:0o700});
 const status=path.join(folder,id+'.json');
 return {env,id,bot,task,directory,status};
}
async function installationEvent(c:Awaited<ReturnType<typeof context>>,action:string,ok:boolean,result:any){
 const preference=await installationSummary(c.id);
 const verified=action==='start'&&ok&&result?.reader_connected===true;
 const event=installationReportSchema.parse({contract:1,report_id:randomUUID(),generated_at:new Date().toISOString(),phase:verified?'verify':action==='prepare'?'install':action==='configure'?'connect':'plan',outcome:ok?(verified||action==='prepare'?'success':'info'):'blocked',reading_mode:preference.reading_mode,selected_method:preference.reading_mode==='gui'?'gui':['probe','start','configure'].includes(action)?'chatlog_keeper':'unknown',used_method:verified?'chatlog_keeper':'unknown',platform:'macos',arch:'arm64',wechat_version:/^\d{1,3}(?:\.[0-9A-Za-z]{1,12}){1,4}$/.test(result?.wechat?.version||'')?result.wechat.version:'unknown',compatibility:result?.wechat?.version?'needs_verification':'unknown',failure_code:ok?'none':result?.error?.startsWith('device_confirmation')?'permission_required':'install_failed'});
 await controlTransaction(async db=>{const b=(await db.query("SELECT owner_user_id FROM managed_bots WHERE id=$1 AND deleted_at IS NULL FOR SHARE",[c.id])).rows[0];if(b?.owner_user_id===c.bot.owner_user_id)await saveReports(c.id,[event],'site','native-mac',db);});
}
async function execute(c:Awaited<ReturnType<typeof context>>,action:string,payload:unknown,onSuccess?:(r:any)=>Promise<void>){
 const current=await json(c.status).catch(()=>null);
 requireCondition(!current||current.status!=='working'||Date.now()-current.started_at>10*60_000,409,'上一个准备任务仍在进行，请查看进度');
 const job={id:randomUUID(),action,status:'working',started_at:Date.now(),result:null as any};
 await save(c.status,job);
 const child=spawn(path.join(c.env.bundle,'runtime/python/bin/python3'),['-I','-B',path.join(c.env.bundle,'integration/macos-robot/installer.py'),action,'--instance',c.env.root,'--bot',c.id],{stdio:['pipe','pipe','ignore'],detached:true,env:{...process.env,PYTHONNOUSERSITE:'1',PYTHONDONTWRITEBYTECODE:'1'}});
 let output='',ended=false;
 const cancel=()=>{try{if(child.pid&&child.exitCode===null&&child.signalCode===null)process.kill(-child.pid,'SIGTERM');}catch{}};
 activeJobs.set(c.id,{id:job.id,cancel});
 const timer=setTimeout(cancel,9*60_000);timer.unref();
 child.stdout.on('data',b=>{output+=b.toString();if(output.length>1024*1024){output='';cancel();}});
 async function finish(code:number|null){
  if(ended)return;ended=true;clearTimeout(timer);activeJobs.delete(c.id);
  try{
   const result=JSON.parse(output.trim().split('\n').at(-1)||'{}');
   if(code!==0||!result.status){await installationEvent(c,action,false,result);await save(c.status,{...job,status:'blocked',result:{status:'blocked',error:/^[a-z_]+$/.test(result.error)?result.error:'component_operation_failed'}});return;}
   const live=(await controlPool.query("SELECT b.owner_user_id,a.status FROM managed_bots b JOIN admins a ON a.id=b.owner_user_id WHERE b.id=$1 AND b.deleted_at IS NULL AND a.deleted_at IS NULL",[c.id])).rows[0];
   requireCondition(live?.owner_user_id===c.bot.owner_user_id&&live.status==='active',409,'机器人所有权或账号状态已变化');
   if(onSuccess)await onSuccess(result);
   await installationEvent(c,action,true,result);
   await save(c.status,{...job,status:'completed',finished_at:Date.now(),result});
  }catch{await save(c.status,{...job,status:'blocked',result:{status:'blocked',error:'connection_configuration_pending'}});}
 }
 child.once('error',()=>{void finish(-1);});child.once('close',code=>{void finish(code);});
 child.stdin.on('error',()=>{});child.stdin.end(JSON.stringify(payload));
 return job;
}
export function registerMacNativeSetup(app:express.Express){
 app.get('/api/bots/:id/native-setup/terms',async(req,res)=>{const c=await context(req);const resource=path.join(c.env.bundle,'runtime/robot/site-packages/src/_resources');const [license,privacy]=await Promise.all([readFile(path.join(resource,'EULA.md'),'utf8'),readFile(path.join(resource,'PRIVACY.md'),'utf8')]);res.set('Cache-Control','private, no-store').type('text/plain').send(license+'\n\n'+privacy);});
 app.get('/api/bots/:id/native-setup',async(req,res)=>{
  if(!macNativeEnvironment()){res.json({available:false});return;}
  const c=await context(req),job=await json(c.status).catch(()=>null),installation=await json(path.join(c.directory,'native-installation.json')).catch(()=>null);
  const directory=await json(path.join(c.directory,'group-directory.json')).catch(()=>null);
  let live:any=null;if(installation){try{const r=await promisify(execFile)(path.join(c.env.bundle,'runtime/python/bin/python3'),['-I','-B',path.join(c.env.bundle,'integration/macos-robot/installer.py'),'status','--instance',c.env.root,'--bot',c.id],{timeout:12000,maxBuffer:65536});live=JSON.parse(r.stdout.trim().split('\n').at(-1)||'{}');}catch{live={online:false};}}
  const native=await json(path.join(c.directory,'native.json')).catch(()=>null);
  const safeJob=job&&{...job,result:job.result&&{...job.result,account_fingerprint:undefined}};
  res.json({available:true,configured_native_ids:(native?.groups||[]).map((g:any)=>g.native_id),bot_state:c.bot.state,bot_revision:c.bot.revision,live,job:safeJob,prepared:installation?.status==='prepared',groups:directory?.groups||[],reading_authorized:c.task.reader_authorized_by===c.bot.owner_user_id&&!!c.task.reader_authorized_at});
 });
 app.post('/api/bots/:id/native-setup',async(req,res)=>{
  const c=await context(req),body=input.parse(req.body);
  requireCondition(!setupRequests.has(c.id),409,'本机器人的上一步操作仍在保存，请稍后刷新');
  setupRequests.add(c.id);
  try{
  if(body.action==='cancel'){const job=await json(c.status).catch(()=>null),active=activeJobs.get(c.id);requireCondition(job?.status==='working'&&active?.id===job.id,409,'没有可取消的当前任务；请刷新状态');active!.cancel();await audit(req.admin!.username,'bot.native_mac_cancel',c.id,{job_id:job.id},controlPool);res.json({ok:true});return;}
  requireCondition(c.bot.state==='paused'||body.action==='stop'||body.action==='start'&&c.bot.state==='active'||body.action==='review-send'&&['active','pausing'].includes(c.bot.state),409,'请先在后台暂停机器人并确认停止，再准备或修改本机环境');
  const authorized=c.task.requested_wechat_id===c.bot.wechat_id&&c.task.account_confirmed_by===c.bot.owner_user_id&&!!c.task.account_confirmed_at&&c.task.reader_authorized_by===c.bot.owner_user_id&&!!c.task.reader_authorized_at;
  let payload:any={actor_id:req.admin!.id,actor_label:req.admin!.username,reading_authorized:authorized,license_accepted:body.license_accepted===true},action:string=body.action,callback:((r:any)=>Promise<void>)|undefined;
  if(body.action==='prepare'){
   requireCondition(body.license_accepted===true,400,'请阅读并确认MaiBot许可与隐私说明');
   const existing=await json(path.join(c.directory,'native-installation.json')).catch(()=>null);
   requireCondition(!c.bot.runtime_instance_id||existing?.instance_id===c.bot.runtime_instance_id,409,'该机器人已有其他设备绑定，请新建机器人或先按迁移流程处理');
   if(!existing&&await lstat(c.directory).catch(()=>null))requireCondition(false,409,'本机目录无法确认归属，已保留');
   const instance=existing?.instance_id||randomUUID(),secret=token();
   let connection=await json(path.join(c.directory,'connection.json')).catch(()=>null);
   if(!connection){
    await controlTransaction(async db=>{
     await db.query('SELECT pg_advisory_xact_lock(78511966)');
     const b=(await db.query('SELECT * FROM managed_bots WHERE id=$1 FOR UPDATE',[c.id])).rows[0];
     requireCondition(b?.owner_user_id===req.admin!.id&&b.state==='paused'&&!b.account_fingerprint,409,'机器人绑定已变化');
     const adapters=(await db.query('SELECT name FROM managed_bot_adapters WHERE bot_id=$1',[c.id])).rows;
     requireCondition(adapters.every(x=>x.name==='native-mac'),409,'已有其他设备凭据，不能覆盖');
     await db.query('DELETE FROM managed_bot_adapters WHERE bot_id=$1',[c.id]);
     await db.query("INSERT INTO managed_bot_adapters(token_hash,bot_id,name,group_external_ids) VALUES($1,$2,'native-mac','[]')",[digest(secret),c.id]);
     await db.query('UPDATE managed_bots SET runtime_instance_id=$2,revision=revision+1 WHERE id=$1',[c.id,instance]);
     await db.query("INSERT INTO managed_bot_device_pairings(code_hash,bot_id,owner_user_id,expires_at,consumed_at,instance_id) VALUES($1,$2,$3,now()+interval '10 minutes',now(),$4)",[digest(token()),c.id,req.admin!.id,instance]);
    });
    connection={contract:1,bot_id:c.id,wechat_id:c.bot.wechat_id,runtime_instance_id:instance,url:new URL(process.env.PUBLIC_ORIGIN||'http://localhost:3110').origin,token:secret,groups:{}};
   }
   payload={actor_id:req.admin!.id,actor_label:req.admin!.username,bot_id:c.id,instance_id:instance,name:c.bot.name,wechat_id:c.bot.wechat_id,connection};
   callback=async r=>{if(r.status==='prepared')await controlPool.query("UPDATE managed_bot_onboarding SET environment_prepared_at=now(),environment_prepared_by=$2,device_os='macos',revision=revision+1,updated_at=now() WHERE bot_id=$1",[c.id,req.admin!.id]);};
  }
  if(['probe','capture','connect','start','review-send'].includes(body.action))requireCondition(authorized,409,'请先完成本人微信账号确认和聊天读取授权');
  if(['probe','capture'].includes(body.action))requireCondition((await installationSummary(c.id)).reading_mode!=='gui',409,'已选择GUI备用。当前自动连接仅支持数据库读取；GUI程序已内置，请展开AI指引完成本微信版本的界面适配和验收，不会自动改用数据库取钥');
  if(body.action==='capture'){action='probe';payload={...payload,account:body.account,active_capture:true,confirm_restart:true};}
  if(body.action==='probe')payload.account=body.account;
  if(body.action==='start')requireCondition(body.license_accepted===true,400,'请确认已阅读MaiBot许可与隐私说明');
  if(body.action==='connect'){
   requireCondition(allowed(req.admin!,'groups.manage'),403,'没有管理群的权限');
   const choices=await json(path.join(c.directory,'group-directory.json'));
   requireCondition(Date.now()/1000-choices.generated_at<900,409,'群列表已过期，请重新检查');
   const ids=[...new Set(body.native_ids||[])];requireCondition(ids.length>0&&ids.every(id=>choices.groups.some((g:any)=>g.native_id===id)),400,'请选择当前读取到的群');
   requireCondition(ids.every(id=>choices.groups.filter((g:any)=>g.name===choices.groups.find((x:any)=>x.native_id===id).name).length===1),409,'有重名群，无法安全自动定位，请先在微信改成唯一群名并重新检查');
   const groups=ids.map(native_id=>({native_id,name:choices.groups.find((g:any)=>g.native_id===native_id).name,chat_id:parseInt(digest(native_id).slice(0,7),16)+1}));
   requireCondition(new Set(groups.map(g=>g.chat_id)).size===groups.length,409,'群标识冲突，请联系维护者');
   action='configure';payload={...payload,groups};
   callback=async()=>{await withBot(c.id,async()=>{
    await ensureAdminAlias(req.admin!);
    const externals=groups.map(g=>'bowxt-'+c.id.replaceAll('-','')+':'+g.chat_id);
    await controlTransaction(async db=>{
     const bot=(await db.query('SELECT owner_user_id,state FROM managed_bots WHERE id=$1 FOR UPDATE',[c.id])).rows[0];
     requireCondition(bot.owner_user_id===req.admin!.id&&bot.state==='paused',409,'机器人状态已变化');
     await db.query("UPDATE managed_bot_adapters SET group_external_ids=$2 WHERE bot_id=$1 AND name='native-mac'",[c.id,JSON.stringify(externals)]);
    });
    for(const [i,g] of groups.entries()){
     const old=(await pool.query('SELECT id FROM groups WHERE external_id=$1 AND deleted_at IS NULL',[externals[i]])).rows[0];
     if(!old)await pool.query('INSERT INTO groups(id,name,external_id,created_by_user_id) VALUES($1,$2,$3,$4)',[randomUUID(),g.name,externals[i],req.admin!.id]);
    }
    const conf=await json(path.join(c.directory,'connection.json'));
    await pool.query("INSERT INTO runtime_adapters(token_hash,name,group_external_ids) VALUES($1,'native-mac',$2) ON CONFLICT(token_hash) DO UPDATE SET group_external_ids=excluded.group_external_ids",[digest(conf.token),JSON.stringify(externals)]);
   });};
  }
  const job=await execute(c,action,payload,callback);
  await audit(req.admin!.username,'bot.native_mac_'+body.action,c.id,{job_id:job.id},controlPool);res.status(202).json(job);
  }finally{setupRequests.delete(c.id);}
 });
}
