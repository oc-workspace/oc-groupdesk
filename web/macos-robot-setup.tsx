import {nativeSessionMessages} from '../shared/native-account-session';
import {useEffect,useState} from 'react';
import {LoadingButton,LoadingStatus} from './loading';
type API=(p:string,m?:string,b?:unknown)=>Promise<any>;
const errors:Record<string,string>={send_in_progress:'当前界面发送尚未结束，请稍后刷新并核对，不会重复发送。',device_confirmation_required:'需要在这台Mac上确认设备操作。请打开GroupDesk并重新继续。',device_confirmation_cancelled:'本机确认已取消，未继续安装或读取。可以准备好后再试。',unsupported_platform:'当前自动安装仅支持M系列Mac。其他设备请使用下面的安装指引。',incomplete_robot_package:'安装包里的机器人组件不完整，请使用新版完整Mac安装包。',wechat_data_unavailable:'还没有找到已登录的微信资料。请打开微信并完成登录后重试；已经登录仍找不到时，可能是版本或资料目录尚未适配。',wechat_messages_unavailable:'这个微信账号还没有同步群记录，请先在微信打开目标群。',reading_authorization_required:'请先在接入流程第2步确认微信账号并授权读取。',database_key_unavailable:'暂时未能解锁本账号聊天数据库，原微信和资料均已保留。',component_init_failed:'MaiBot准备未完成，资料已保留，请查看本机安装记录。',account_selection_mismatch:'当前微信账号与已绑定账号不同，请切回原账号，或为新微信号另建机器人。',wechat_process_ambiguous:'无法确认唯一的微信进程，请只保留本机器人使用的微信窗口。',incomplete_database_keys:'当前微信数据库尚未完整验证，暂不启用机器人。',connection_configuration_pending:'连接配置尚未完成，请刷新状态后重试；不会自动发送消息。',component_operation_failed:'准备未完成，现有资料已保留。请重新检查或查看安装记录。'};
export function MacRobotSetup({botId,api,onUpdate,notify,onAvailable}:{botId:string;api:API;onUpdate:()=>void;onAvailable?:(v:boolean)=>void;notify:(s:string,error?:boolean)=>void}){
 const [data,setData]=useState<any>(null),[busy,setBusy]=useState(''),[error,setError]=useState(''),[confirm,setConfirm]=useState<string|null>(null),[accepted,setAccepted]=useState(false),[selected,setSelected]=useState<string[]>([]),[account,setAccount]=useState('');
 const endpoint='/bots/'+botId+'/native-setup';
 async function load(){const x=await api(endpoint);setData(x);return x;}
 useEffect(()=>{let alive=true;void api(endpoint).then(x=>{if(alive){setData(x);setSelected(x.configured_native_ids||[]);onAvailable?.(x.available===true);}}).catch(()=>{});return()=>{alive=false;};},[api,botId]);
 useEffect(()=>{if(data?.job?.status!=='working')return;const t=setTimeout(()=>{void load().then(x=>{if(x.job?.status!=='working')onUpdate();}).catch(e=>setError(e.message));},1800);return()=>clearTimeout(t);},[data]);
 const result=data?.job?.result,working=!!busy||data?.job?.status==='working';
 if(!data?.available)return null;
 async function act(action:string,extra:Record<string,unknown>={}){
  if(working)return;setBusy(action);setError('');setConfirm(null);
  try{await api(endpoint,'POST',{action,confirmed:true,...extra});await load();onUpdate();notify('任务已保存，准备期间会在这里显示结果。');}
  catch(e){setError((e as Error).message);}finally{setBusy('');}
 }
 return <section className="onboarding-model-guide mac-native-setup" aria-label="本机机器人自动安装">
 <strong>这台 Mac 可以自动准备机器人</strong>{data.live?.wechat?.version&&data.live.wechat.version!=='unknown'&&<p className="hint">本机微信：{data.live.wechat.version}（构建{data.live.wechat.build}）。授权后会验证实际读取兼容性，组件准备好不代表已读通。</p>}
 {data.live?.account_session&&<div className={data.live.account_session.state==='ready'?'deployment-success':'deployment-notice'} role="status"><strong>{data.live.account_session.state==='ready'?'机器人账号连接已恢复':data.live.account_session.state==='checking'?'正在自动检查账号':'已自动暂停读取与回复'}</strong><p>{nativeSessionMessages[data.live.account_session.reason]||'连接检查进行中，请稍后手动刷新。'}</p>{data.live.account_session.state==='ready'&&data.bot_state!=='active'&&<p>后台仍是人工暂停或尚未启用；不会替你开启。准备好后到机器人接入任务手动启用。</p>}<p className="hint">切回常用账号时自动暂停，不读取其聊天；重新登录原机器人账号后自动检查原读取连接并恢复。监测只检查微信进程和账号文件名，不扫描其他账号的聊天。页面状态仍需手动刷新。</p></div>}
 {data.live?.account_session?.state==='checking'&&!working&&<LoadingStatus label="正在后台自动核对原账号和恢复连接，完成后请手动刷新状态。"/>}
 <p>MaiBot、读取器和收发桥接已包含在App里，不用再找运行包或输入命令。不会覆盖现有微信，也不会自动向群里发消息。</p>
 <ol><li><b>准备组件：</b>点击下方按钮，程序自动建立本机器人的独立配置；这台Mac会弹出本人确认窗口。</li><li><b>本人登录与授权：</b>在微信完成扫码，再到接入任务确认账号并授权聊天读取；根据系统提示开放辅助功能及屏幕录制权限。</li><li><b>选择群并检查连接：</b>读取群列表后勾选群、完成连接，最后设置Key/模型并启用。</li></ol>
 <div className="bot-setup-actions">
 <LoadingButton className="button primary" loading={busy==='prepare'||data.job?.status==='working'&&data.job.action==='prepare'} disabled={working||data.prepared} onClick={()=>{setAccepted(false);setConfirm('prepare');}}>{data.prepared?'组件已准备，保留现有配置':'自动准备本机机器人'}</LoadingButton>
 <button className="button" disabled={working||!data.prepared} onClick={()=>void act('login')}>打开微信登录</button>
 <button className="button" disabled={working||!data.prepared} onClick={()=>void act('permissions')}>打开系统授权设置</button>
 <button className="button" disabled={working||!data.prepared} onClick={()=>void act('stop')}>停止本机组件（关闭自动恢复）</button>
 <button className="button" onClick={()=>void load().then(()=>onUpdate()).catch(e=>setError(e.message))}>刷新本机状态</button>
 </div>
 {data.bot_state==='active'&&['reading_setup_required','reading_check_failed','group_changed','license_confirmation_required'].includes(data.live?.account_session?.reason)&&<LoadingButton className="button small" loading={busy==='pause'} disabled={working} onClick={()=>{setBusy('pause');void api('/bots/'+botId+'/pause','POST',{revision:data.bot_revision}).then(async()=>{await load();onUpdate();notify('已请求暂停，待停止确认后按下方完成读取准备；原群、人设和模型配置都保留。');}).catch(e=>setError(e.message)).finally(()=>setBusy(''));}}>暂停机器人，处理读取提示</LoadingButton>}
 {['send_review_required','draft_review_required'].includes(data.live?.account_session?.reason)&&<button className="button primary small" disabled={working} onClick={()=>{setAccepted(false);setConfirm('review-send');}}>我已检查微信，确认后继续</button>}
 {data.prepared&&<><p>组件已准备不代表微信已连接。完成本人登录及接入任务中的读取授权后，再点下面的检查。</p>
 <LoadingButton className="button primary small" loading={working&&['probe','capture'].includes(data.job?.action)} disabled={working||!data.reading_authorized} onClick={()=>void act('probe',account?{account}:{})}>检查读取并列出微信群</LoadingButton>
 {!data.reading_authorized&&<p className="hint">请先完成接入任务中的账号确认和聊天读取授权；这之前不会扫描聊天数据库或取钥。</p>}</>}
 {result?.status==='select_account'&&<label>检测到多个微信资料，请选择本机器人当前登录的账号<select value={account} onChange={e=>setAccount(e.target.value)}><option value="">请选择账号</option>{result.accounts.map((a:any)=><option key={a.id} value={a.id}>{a.label}</option>)}</select></label>}
 {result?.status==='needs_key_capture'&&<div className="deployment-notice"><p>这个微信版本需要在登录时完成一次读取准备。请先保存其他微信操作，再退出本机微信；接下来可能需要重新扫码或手机确认。程序不会替你关闭系统保护或改动原微信。</p><button className="button" disabled={working} onClick={()=>{setAccepted(false);setConfirm('capture');}}>继续准备读取（可能需要重新登录）</button></div>}
 {!!data.groups?.length&&<fieldset disabled={working}><legend>选择要接入的群（最多10个）</legend>{data.groups.map((g:any)=><label className="inline-check" key={g.native_id}><input type="checkbox" checked={selected.includes(g.native_id)} onChange={e=>setSelected(e.target.checked?[...selected,g.native_id]:selected.filter(x=>x!==g.native_id))}/>{g.name}</label>)}<button className="button primary small" disabled={working||!selected.length||selected.length>10} onClick={()=>void act('connect',{native_ids:selected})}>保存所选群的连接配置</button></fieldset>}
 {result?.status==='configured'&&<p className="deployment-success">群连接配置已保存，群默认保持停用；请到群管理选择话题、人设及模型。现在可以启动组件检查真实连接。</p>}
 {data.prepared&&<button className="button small" disabled={working} onClick={()=>{setAccepted(false);setConfirm('start');}}>启动组件并检查连接</button>}
 {data.job?.status==='working'&&<button className="button small" onClick={()=>void api(endpoint,'POST',{action:'cancel',confirmed:true}).then(()=>load()).catch(e=>setError(e.message))}>取消当前准备任务</button>}
 {working&&<LoadingStatus label="正在准备本机组件，请稍候。进度已保存；如果Mac出现本机确认窗口，请本人核对。仅任务进行期间自动更新。"/>}
 {data.prepared&&data.live&&!data.live.online&&<p className="hint">MaiBot：{data.live.connected?'已连接':'等待启动或连接'} · 读取器：{data.live.reader_connected?'已连接':'等待授权或读取验证'} · 桥接进程：{data.live.components?.bridge?'已启动':'尚未启动'}。只有完整接入检查通过才能启用。</p>}
 {data.live?.online===true&&<p className="deployment-success">读取器、MaiBot和桥接的本机连接已正常；是否可启用仍按接入任务的真实健康和模型权限判断。</p>}
 {(error||data.job?.status==='blocked')&&<p className="form-error" role="alert">{error||errors[result?.error]||'本步骤尚未完成，请刷新并根据提示继续。现有资料已保留。'}</p>}
 <p className="hint">系统授权时，请按Mac弹窗为GroupDesk或本包的wechat-gui-sender、wechat-ui-connect组件开启辅助功能及屏幕录制；这些开关仍由你本人操作。未安装微信时，请先从微信官方渠道安装并登录。</p>
 <p className="hint">电脑必须保持开机、不休眠。换到常用微信会自动暂停，回到原机器人账号会自动检查恢复；手动停止的组件或后台暂停不会被擅自开启。发送时会核对当前账号和目标群；不确定是否发出时不会自动重发。</p>
 {confirm&&<div className="modal-backdrop"><section className="modal" role="dialog" aria-modal="true" aria-label="确认本机机器人操作"><h2>{confirm==='review-send'?'确认微信草稿和发送结果':confirm==='prepare'?'准备本机机器人':confirm==='capture'?'确认登录期读取准备':'启动本机组件'}</h2>
 <p>{confirm==='review-send'?'请先在原机器人微信查看相关群聊和输入框，确认是否已经发出，并由你本人处理草稿。程序不会替你清空输入框，也不会重发结果不明的旧消息。确认后仅继续原配置的自动连接；手动暂停状态保持。':confirm==='prepare'?'将在本机GroupDesk资料目录为此机器人准备MaiBot、读取器和桥接，不下载运行包、不修改已有微信，也不开始读取聊天。':confirm==='capture'?'仅处理本人确认的微信账号。请先自行退出当前微信；程序将使用独立兼容副本准备读取，可能提示重新登录。密钥只在本机加密保存，不上传站点或模型；不兼容时停止并保留原资料。':'将启动本机器人专属的MaiBot、读取器与桥接。只有已授权的群可读取；后台启用前不会自动回复。原始聊天资料留在这台Mac；启用后的模型调用会按你配置的模型服务处理必要上下文。'}</p>
 <p><a href={'/api'+endpoint+'/terms'} target="_blank" rel="noreferrer">查看MaiBot许可与隐私说明</a></p>
 <label className="inline-check"><input type="checkbox" checked={accepted} onChange={e=>setAccepted(e.target.checked)}/>{confirm==='review-send'?'我已在原机器人微信核对群聊并处理输入框，了解旧消息不会自动重发':confirm==='capture'?'我已自行退出微信，并同意这次账号专属的登录期读取准备':'我已阅读许可与隐私说明，同意此项本机操作'}</label>
 <div className="modal-actions"><button className="button" onClick={()=>setConfirm(null)}>返回</button><button className="button primary" disabled={!accepted||working} onClick={()=>void act(confirm,{license_accepted:true,...(account?{account}:{})})}>确认并继续</button></div>
 </section></div>}
 </section>;
}
