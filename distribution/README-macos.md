# GroupDesk macOS 原生独立安装包（免 Docker）

本包为 **macOS 原生独立站点包（不依赖 Docker）**，内置独立 Python、Node.js、GnuPG 运行组件、独立可重定位 PostgreSQL 16 数据库、预构建的前后端产物及 `manage-macos.py` 管理工具。

- **干净发行边界**：不含原站点的机器人、群聊、聊天记录、用户、付费 Key、私人 Persona、第三方 Skill 或微信登录资料；仅包含独立编写的五份基础总结模板。
- **默认隔离与安全**：Web 与私有 PostgreSQL 均默认仅绑定本机回环 `127.0.0.1`；私有数据与配置保存在独立目录（权限 `0700` / `0600`），不触碰本机已有的 PostgreSQL 或线上环境；后台 worker 默认关闭，须显式开启。
- **不包含微信与机器人运行端**：站点安装启动成功不代表微信/Reader/MaiBot 已接通，机器人宿主机仍按各自接入向导单独准备与备份。

---


## 方式一：直接打开 App（推荐）

1. 打开 DMG，把 GroupDesk 拖到「应用程序」。已有旧版时替换 App 文件，**不要删除资料文件夹**。可先从旧 App 停止服务；如果旧版在别的位置运行，请先从那份旧 App 停止服务。
2. 从「应用程序」双击 GroupDesk，选择 **启动或打开 GroupDesk**。程序会先检查默认资料位置和已登记的旧安装；找到多份资料时让你选择，不会自动删除其他安装。
3. 按窗口上的按钮继续：
   - **开始安装**：第一次使用，设置管理员密码，自动准备独立数据库。
   - **继续安装 / 修复并保留资料**：接续上次中断，保留可以核验的密码、Key和资料，只补齐安全确认的缺项。
   - **升级并保留资料**：设置一个恢复副本密码；程序先停服务、制作并验证加密恢复副本，再升级。原有后台任务按原来启用状态恢复，不打开原先关闭的任务。
   - **打开 GroupDesk**：当前版本已准备好，直接打开，不重新安装或清空资料。
4. 完成后自动打开本机网页。首次登录用 admin 和你设置的管理员密码。再次双击 App 可以停止服务、查看运行记录或进入「卸载与清理」。

资料默认保存在 ~/Library/Application Support/GroupDesk/default。安装中断后再次打开 App，会重新检查；无法确认归属、缺少关键密钥、数据库损坏或大版本不兼容时，保留文件并暂停，不用空站点冒充恢复。这里只自动处理本程序能确认的准备文件和空目录，不扫描或清空整台电脑。

升级前的恢复副本保存在资料目录旁的「GroupDesk 安装恢复副本」文件夹，使用 macOS 自带 AES-256 加密，不依赖 GnuPG。恢复密码只在这次操作的内存中使用，不上传、不保存；请本人记住。升级失败会尝试还原升级前资料并停止服务；若还原也失败，会明确提示并保留当前资料和恢复副本，不能显示成功。请保留旧安装包以恢复旧程序版本。

这些恢复副本用于本机安装升级回退，**不是安装程序，也不代替跨电脑迁移备份**；不要随意把里面的文件拖回正在运行的资料目录。卸载页的「先备份」使用包内GnuPG工具，两种格式分别处理，均无需另装软件。

此完整离线包适用 Apple Silicon / macOS15+；Python、Node、PostgreSQL和GnuPG均随包提供，不需要Docker、Homebrew或另外下载运行组件。首次未公证提示请在「系统设置 → 隐私与安全性」中按 macOS 提示确认本人的安装来源。

## 方式二：命令行管理（支持多实例、自定义端口、备份与恢复）

安装包内的管理工具位于：
- `.dmg` 安装后：`/Applications/GroupDesk.app/Contents/Resources/bundle/distribution/manage-macos.py`
- `.tar.gz` 解压后：`<解压目录>/distribution/manage-macos.py`

普通用户直接打开App即可。下面命令仅供维护人员使用，解释器位于App内runtime/python/bin/python3，无需安装系统Python或GnuPG。

### 1. 初始化并启动新实例

```sh
MANAGE="/Applications/GroupDesk.app/Contents/Resources/bundle/distribution/manage-macos.py"

python3 "$MANAGE" init \
  --target "$HOME/groupdesk-test-instance" \
  --project gd-mac-test \
  --port 3110

python3 "$MANAGE" up --target "$HOME/groupdesk-test-instance"
```

- `init` 会隐藏输入 16 位以上管理员密码，自动生成独立的数据库角色/密码、加密密钥和机器人令牌，并自动分配一个不冲突的私有 PostgreSQL 回环端口（也可用 `--pg-port` 指定）。
- 已存在的目标目录或被占用的端口会直接中止，绝不覆盖旧数据。
- 启动成功后访问 `http://localhost:3110` 登录；业务空间默认全空。

### 2. 常用运维命令

```sh
# 查看运行状态（可加 --json）
python3 "$MANAGE" status --target "$HOME/groupdesk-test-instance"

# 查看日志（可指定 --service app|postgres|worker|interaction-worker）
python3 "$MANAGE" logs --target "$HOME/groupdesk-test-instance"

# 显式开启后台 worker（需先核对模型 Key 和计划）
python3 "$MANAGE" up --target "$HOME/groupdesk-test-instance" --workers

# 停止全部服务（含私有 PostgreSQL）
python3 "$MANAGE" down --target "$HOME/groupdesk-test-instance"

# 可选：注册/移除当前用户登录自启 LaunchAgent
python3 "$MANAGE" launchd-install --target "$HOME/groupdesk-test-instance"
python3 "$MANAGE" launchd-uninstall --target "$HOME/groupdesk-test-instance"
```

### 3. 加密备份与空实例恢复

```sh
# 加密备份（自动暂停写入、校验全部表指纹与密文解密）
python3 "$MANAGE" backup \
  --target "$HOME/groupdesk-test-instance" \
  --output "$HOME/groupdesk-backup.gpg" \
  --passphrase-file "$HOME/.groupdesk-recovery-passphrase"

# 初始化一个全新空目标并恢复
python3 "$MANAGE" init \
  --target "$HOME/groupdesk-restore-test" \
  --project gd-mac-restore \
  --port 3111 \
  --isolated

python3 "$MANAGE" restore \
  --target "$HOME/groupdesk-restore-test" \
  --source "$HOME/groupdesk-backup.gpg" \
  --passphrase-file "$HOME/.groupdesk-recovery-passphrase" \
  --confirm-empty-target
```

- 恢复仅允许全新的空目标；恢复前逐表核对原始指纹，恢复后自动执行 `reconcile.ts` 暂停所有机器人、失效旧令牌/配对码、停用旧定时计划且不启动 worker。
- 原生模式的 `--isolated` 会禁止启动 worker 并为进程注入失效代理变量以阻止常规 HTTP 出站，但不同于 Linux Docker 内部网络命名空间隔离；公网访问仍须另行配置 HTTPS 反向代理及 `--origin https://your-domain.example`。

## 不用了，怎样卸载？

1. 双击电脑里的 **GroupDesk App**，选择 **卸载与清理**。即使服务没有启动，也能进入；请从电脑上的 App 打开，不要从 DMG 安装磁盘或废纸篓运行。
2. 选择 **保留我的资料，只卸载 App**，或 **删除本机资料，并卸载 App**。
3. 看清资料位置、大小、删除与保留清单。需要备份时先点 **先备份**；确认后才开始处理。永久删除还需输入「删除本机资料」。完成窗口会告诉你哪些已处理、哪些保留。

| 选择 | 会处理什么 | 会保留什么 |
|---|---|---|
| 保留资料，只卸载 App | 停止这份安装的服务和自带数据库、取消它的登录自启、把 App 移入废纸篓 | 此实例数据库、聊天素材、上传文件、账号、Key 配置、日志；重新安装可继续使用 |
| 删除本机资料，并卸载 App | 上述操作，加上永久删除此实例数据库、导入素材、知识库文件、账号/Key/密码配置、日志和临时运行记录 | 微信与微信本地聊天记录、另外安装的机器人、其他软件/实例、另存的备份和下载的安装包 |

**数据库和素材的永久删除不能在 App 中撤销。** App 本身移入废纸篓，清空废纸篓后才释放 App 占用的空间；程序不会替你清空整个废纸篓。删除本机 Key 配置不等于撤销模型服务商那里的 Key。

如果别的 GroupDesk 实例还在使用同一 App，程序会保留 App 并说明原因，只处理当前实例。发现陌生文件夹、链接、归属不明的进程或同名启动项时会停止，不会强行扩大范围。若只完成部分操作，结果窗口会明确说明，请按提示保留现状。

「先备份」会让你选择资料目录之外的保存位置、设置备份密码，并调用现有加密备份工具；完整离线包已内置GnuPG。备份失败时不会自动继续删除，可选择保留资料卸载。密码不要发给别人；备份另存后不会被本次清理删除。

App 菜单处理默认本机实例；另外通过命令行创建的实例需逐一指定目标，工具支持 distribution/macos-cleanup.py preview --target /实际实例目录，核验清单后才能提交匹配的卸载确认。不要用删除整个 GroupDesk 父文件夹的方式代替逐实例清理。

## 本机机器人自动准备（20261203-r5）

完整Mac包已经附带MaiBot、Reader与桥接及其依赖。机器人管理→保存自己的微信资料→选择自己的电脑→自动准备本机机器人。无需额外寻找运行包或安装Python/编译工具。本人仍需登录微信、确认账号与读取授权、开放系统权限，并选择群和Key/模型；只有真实连接通过后才能启用。组件安装本身不调用AI。

自动流程首先支持固定chatlog-keeper的数据库路径；GUI组件同包提供，特定微信布局仍需适配和验收，不能因组件已安装就显示在线。当前Mac短文本发送限制及其他使用边界见包内“先看这里”。已安装微信和原始聊天资料不被覆盖。

“停止”、升级与卸载会同时处理本App管理的机器人进程。加密备份包含这些机器人的私有资料；恢复后运行凭据不会重放，资料保留在恢复实例的独立私有恢复目录（不放进上传下载目录），需要重新确认连接。其他设备的独立机器人和微信资料不在这个清理范围。
