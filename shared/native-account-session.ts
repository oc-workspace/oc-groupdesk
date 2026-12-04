import {z} from 'zod';
export const nativeAccountSessionSchema=z.object({state:z.enum(['paused','checking','ready']),reason:z.enum(["connected","other_account","login_required","multiple_wechat","multiple_accounts","account_unconfirmed","checking_account","verifying_original_account","reading_setup_required","reading_check_failed","group_changed","component_restart_required","component_stop_required","license_confirmation_required","components_stopped","monitor_waiting","account_check_failed","system_permission_required","desktop_locked","sender_check_failed","send_review_required","draft_review_required","component_starting"])}).strict();
export const nativeSessionMessages:Record<string,string>={
 send_review_required:'切号时有一条发送的结果未能确认，已暂停且不会自动重发。请在原机器人微信核对群聊和输入框，再点击下方确认继续；旧送达记录会保留。',draft_review_required:'微信输入框已有草稿，已暂停，程序不会清空它。请在原机器人微信处理草稿后，点击下方确认继续。',
 system_permission_required:'Mac系统权限未齐全，已自动暂停。请点击“打开系统授权设置”，由本人开启辅助功能及屏幕录制；完成后会自动检查恢复。',desktop_locked:'Mac已锁屏或桌面暂不可操作，机器人已自动暂停；解锁回到微信桌面后会自动检查恢复。',sender_check_failed:'发送组件检查未通过，已暂停读取与回复。请先点击“启动组件并检查连接”重试；原配置已保留。',
 component_starting:'原机器人账号及读取连接已验证，正在自动启动机器人组件；完成后请手动刷新查看。',
 connected:'已回到机器人账号，连接已自动检查恢复。',other_account:'已切换到其他微信账号，机器人已自动暂停，不读取该账号聊天。重新登录原机器人账号后会自动检查恢复。',
 login_required:'微信尚未登录，机器人已自动暂停。请登录原机器人账号，程序会自动检查恢复。',multiple_wechat:'检测到多个微信实例，无法确认目标。请只保留机器人使用的微信实例，再等待自动检查。',multiple_accounts:'无法确认唯一的机器人账号，已暂停读取和回复。请退出其他微信实例，再只登录原机器人账号；若已是原号仍无法识别，请暂停后重新核对接入。',
 account_unconfirmed:'暂时无法确认当前微信账号，已暂停读取和回复；程序会自动重试账号检查。',checking_account:'正在核对是否已回到原机器人账号，暂不读取和回复。',verifying_original_account:'已找到原机器人账号，正在验证原读取连接并恢复。',
 reading_setup_required:'原读取凭据暂时不可用。请先暂停机器人，再按下方读取准备提示完成本人授权；原配置已保留。',reading_check_failed:'原账号读取验证尚未通过，已暂停。请刷新查看具体步骤；不会改读其他账号。',
 group_changed:'原微信群名称或绑定有变化。请暂停机器人，重新检查并确认群连接，原配置已保留。',component_restart_required:'原账号已找到，但组件未能自动启动。请点击“启动组件并检查连接”重试。',component_stop_required:'组件停止尚未确认，已阻止读取和发送；请停止本机组件后重新启动。',
 license_confirmation_required:'组件许可已变化，请重新阅读并确认后启动。',components_stopped:'本机组件已手动停止，不会自动启动。需要时点击“启动组件并检查连接”。',monitor_waiting:'正在等待本机账号监测，暂不读取和回复。',account_check_failed:'本机账号检查暂未成功，已暂停读取和回复，将自动重试。'};
