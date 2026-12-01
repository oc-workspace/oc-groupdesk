# 群间 GroupDesk

自托管的微信群机器人管理站点，按用户、机器人和群隔离话题、人设、模型、知识、互动与总结。GroupDesk控制面在rococo-root以Docker部署；微信、Reader与MaiBot运行端在rococo-root2。

React/Vite、TypeScript/Express、PostgreSQL控制库与机器人业务库，配套后台worker和互动worker。API Key仅所有人可查看完整值，其他人含站点管理员只见末6位。

## 技术栈

| 层级 | 核心技术与组件 | 说明 |
| --- | --- | --- |
| **前端界面** | React 19、TypeScript 5.9、Vite 7、Lucide React、原生模块化 CSS | 控制面单页应用（`web/`），全量严格类型检查与按模块组织的样式 |
| **后端与 Worker** | Node.js ≥ 22.13（ESM）、TypeScript、`tsx`、Express 5、Zod 4、Multer 2、`pdf-parse` 2 | 控制面 API 服务（`server/index.ts`）、后台任务 Worker（`server/worker.ts`）、群互动 Worker（`server/interactions/`）及 JSON Schema 导出（`schemas/`） |
| **数据存储** | PostgreSQL 16（`pg`）、SQL 顺序迁移（`migrations/`）、SQLite 3（WAL / mmap） | 控制库与按机器人独立隔离的业务库/角色（`gdb_*` / `gdr_*`），配合 `FOR UPDATE SKIP LOCKED` 任务队列；SQLite 用于 Chatlog Reader 归档与运行端本地账本 |
| **AI 模型与 Skill** | OpenAI Chat Completions / OpenAI Responses / Google Gemini 三协议、Agent Skills（`skills/`、`catalog/`） | 支持按群与阶段路由模型、连通性探测、兼容重试；内置话题词表、基础/特色 Persona 组合与群总结（含 Hermes 格式模板） |
| **安全与鉴权** | Helmet 8、`express-rate-limit` 8、`cookie-parser`、Node `crypto`（`scrypt` / `AES-256-GCM` / `SHA-256`）、GitHub OAuth 2.0、RSA-3072 / OAEP-SHA256 | HttpOnly + SameSite 会话与 CSRF 防护、API Key 加密存储与脱敏展示、上游 HTTPS/公网 IP SSRF 校验、Chatlog Reader 密钥信封与 `tmpfs` 解密快照 |
| **运行端与采集** | Python 3.12（MaiBot 1.3.18 适配器、Chatlog Reader、`pycryptodome`、`zstandard`、Linux `inotify`）、Swift（`ScreenCaptureKit` / `Vision` OCR / `Cocoa`） | 负责群配置同步与租约校验、微信数据库事件驱动只读采集、回复可靠性与巡检恢复，以及 macOS 原生 GUI 采集工具（`integration/`） |
| **部署与打包** | Docker（多阶段构建）、Docker Compose、Nginx（HTTPS 反代）、`systemd`、Bash + `pg_dump`、Python 打包工具 | 容器非 root + 只读根文件系统 + 三网络隔离（`internal` / `model-egress` / `edge`）；支持源码独立安装包与免 Docker 的 macOS 原生安装包（`.app` / `.dmg` / `.tar.gz`，内置 Node 与可重定位 PostgreSQL 16） |
| **测试与质检** | `node:test` + `node:assert/strict`（`tsx --test`）、`tsc --noEmit`、Python `unittest`、Docker Compose 隔离测试库（`compose.test.yaml`） | 覆盖前端构建、TypeScript 单元测试、独立 `tmpfs` PostgreSQL 集成测试与 Python 运行端合成回归测试 |

## 文档导航

- [项目总览、当前能力与待办规划](docs/README.md)：唯一功能导航及规划入口。
- [每日进度与发布证据](docs/progress/README.md)：按天保留测试、PR、部署和验收记录。
- [运行环境与备份盘点](docs/runtime-maintenance.md)：总管理员受控清理独立栈，旧目录和备份只读。
- [部署、备份、恢复与运行状态](docs/operations.md)：统一运维说明。

## 运行与开发说明

群总结在微信锁定或掉线时保留正文与分段进度，微信恢复后先核对原回执，再继续发送剩余分段。

开发检查：`npm run build`、`npm test`；数据库集成检查只在专用隔离测试库运行。发布严格遵循[开发与生产发布脚本说明](https://github.com/oc-workspace/openclaw-workspace/blob/main/openclaw-开发与生产发布脚本说明.md)。密钥、Cookie和真实群聊不进入Git或日志。

独立安装请先阅读 [安装包说明](distribution/README.md) 与 [开发/恢复边界](docs/standalone-distribution.md)。现有生产部署不由独立安装测试自动替换。

群聊回复的格式兼容、延后补答与故障进度见 [回复可靠性说明](integration/maibot/reliability/README.md)。
