# Agent 军团工作台（Magnet Legion Workbench）

一个总指挥入口，把所有智能体和服务集中到一个群聊式工作台里。
你是总领导，在频道里下发任务；智能体按你给它定义的角色与能力自动认领，
也可以被你手动 @ 指定。目标是少打开每个平台各自的工作台。

覆盖场景：视频创作、软件与容器开发、代码故障处理、公众号 / 知乎 / 51CTO / 抖音自媒体、
社区产品运营、电商自动化运营、服务器 / VPS / 容器维护。

接入对象示例：多个智能体账号、文案智能体号池、API 网关与各公益站、
DeepSeek，以及发布、电商、社区队列、运维机器人等服务型成员。

## 架构

```text
PC 端 (Tauri) ───────┐
安卓端 (Capacitor) ──┼── HTTP / SSE ── 容器后端 (服务器 常驻, FastAPI + SQLite)
Web 版 (容器直出) ───┘                    │
                                          ├─ 群聊频道 / 任务卡 / 自动认领路由
                                          ├─ 审批红线 / 成果仓库 / 实时事件 (SSE)
                                          ├─ 智能体注册表（角色、能力、并发、健康、额度）
                                          └─ 适配器层
                                               ├─ openai_compatible
                                               │    API 网关 / DeepSeek / 媒体智能体接口
                                               │    文案智能体接口 / 公益站聚合
                                               ├─ muse_relay
                                               │    现有中转站 中转站工人（24 小时）
                                               ├─ launcher_bridge
                                               │    PC 启动器 智能体 账号（电脑在线时）
                                               ├─ webhook_service
                                               │    发布服务 / 电商 / 社区运营队列
                                               │    服务器维护机器人
                                               └─ mock
                                                    联调与人工任务
```

要点：

- **业务状态全部在容器后端**：任务、认领、心跳、改派、审批不依赖 PC 开机，
  关掉任何一个客户端任务照常跑。
- **窗口型账号不直连托管**：中转站工人走现有中转站、PC 账号走现有拉取桥，
  复用已经跑通的签名 / 审批链路；本系统不保存任何平台的登录态。
- **自动认领**按能力匹配（硬门槛）× 在线健康 × 空闲并发 × 优先级权重 ×
  近期成功率 × 额度余量打分，最高分成员在群聊里以自己的身份接单；
  手动 @ 直接指派，不走打分。
- **认领租约**：claimed / running 的任务靠心跳续租，超时（`LEASE_SECONDS`）
  释放回池并改派没试过的成员，同一任务同一时刻只归一个成员。
- **审批红线**：对外发布、付款 / 下单、删除数据、明文凭据、危险 shell，
  命中任一先进入待审批，你在群聊卡片上批准后才派发，审批留痕。

频道完全自定义：空库只建一个「总指挥」频道起步，其余频道（名称/图标/默认能力标签）在界面「频道管理」里增删改。
每个频道有默认能力标签与路由偏好，任务发在哪个频道就优先找哪类成员。

- **幕僚长（🎯 给目标）**：看板顶部输入目标，选一个对话成员（OpenAI 兼容 API）拆解成子任务
  （标题 / 正文 / 建议负责人 / 验收标准），可编辑增删、逐条选负责人，确认后批量建卡派发。
- **公司记忆（🧠）**：任务进入待验收 / 已完成时自动沉淀结果摘要（按任务去重），侧栏可查、搜、加、删；
  派单时按频道自动带最近 5 条。成员表单另有「私有记忆」，只注入该成员自己的提示词。
- **绩效 / 额度（📊）**：侧栏入口看每位成员今日 / 本周完成、成功率、在手任务；智能体管理成员卡同步显示。
  额度读数据目录 `worker-quota.json`（`{"workers": {"<工人名>": {"quota_weekly": n, "quota_extra": n}}}`），
  按成员名 / 工人名匹配，匹配不上的原样附摘要。
- **定时任务（⏰）**：一次 / 每天 / 每周，到点自动在所选频道建卡派发（选成员指定派发，不选自动认领），
  可启停、删除；错过的时间只补跑一次。时间按 `WORKBENCH_TZ`（默认 Asia/Shanghai）理解。
- **每日战报（📰）**：昨日完成、当前阻塞、今日待办（常态清单 + 排队任务）、待审批一屏看清，可一键复制文本。
- **经营看板（💼）**：侧栏入口，每频道一张业务线卡（待办/进行中/已完成/阻塞任务数 + 本月收入/成本/净额），
  可按频道/类型/金额/备注/日期记账（频道可空，未归属单独汇总但计入本月总账），本月条目可删。
- **对外通知（🔔）**：侧栏「通知设置」填飞书/企业微信群机器人或 generic webhook，勾选完成/阻塞/待审批事件，
  任务状态变化时异步推送（失败只记日志不阻塞任务）；地址只存服务器、界面脱敏显示，可发测试消息验证。

## 三端形态

| 形态 | 技术 | 说明 |
| --- | --- | --- |
| Web 版 | 容器直出（React） | 浏览器打开后端地址即用，与 PC / 安卓同一份前端代码 |
| PC 端 | Tauri（Windows） | 壳 + 原生通知 / 托盘，业务状态仍在容器后端 |
| 安卓端 | Flutter 原生（APK） | 原生界面，随时在手机上下任务、批审批；同一份代码兼容 Windows |
| 安卓端（旧） | Capacitor（APK） | 套壳版，已弃用，保留仅供参考 |

三端首次打开都要填**后端地址**（见快速开始），之后自动记住。

## 快速开始

### 1. 服务器 部署后端（推荐，GHCR 预构建镜像）

服务器 上只需要三个文件：`docker-compose.yml`、`.env`、`data/`（+ 可选 `secrets/`）。

```bash
# 在 服务器 上建目录，把仓库根目录的 docker-compose.yml 和 .env.example 放进去
cp .env.example .env        # 填好各 secret_ref 对应的真实值（见下文）
mkdir -p data secrets
docker compose up -d
```

- 镜像：`ghcr.io/<仓库所有者>/magnet-legion-workbench:latest`，`pull_policy: always`，
  每次 `up` 自动拉最新；离线时可用 `docker compose up -d --pull never`。
- 端口：默认 `8930`，可在 `.env` 里改 `LEGION_PORT`。
- 数据：`./data` 挂到容器 `/data`（SQLite + 成果文件），备份就备这个目录；
  `./secrets` 只读挂到 `/secrets`（可选的 secret 文件目录）。
- 健康检查：`GET /api/health`，compose 已配 healthcheck。

启动后浏览器打开 `http://<服务器地址>:8930`，首次访问设置总领导密码，
随后在智能体注册表里确认 / 调整预置成员（首次启动会种子一批模板，可改可删）。

### 2. 本地构建镜像（不走 GHCR）

```bash
cp .env.example .env
mkdir -p data secrets
docker compose -f deploy/docker-compose.build.yml up -d --build
```

构建上下文是仓库根目录，用根目录多阶段 `Dockerfile`：
先用 node 构建 `web/` 前端，再把 `server/` 后端 + `web/dist`
打进 python 运行时镜像（前端落在 `/app/static`，由后端直出）。

> **两个 Dockerfile 的分工**（不冲突）：
> - 根目录 `Dockerfile`：全量镜像，前端 + 后端，CI 推 GHCR 和本地构建版 compose 用它；
> - `server/Dockerfile`：后端单独开发 / 调试用，只含 `server/`，构建上下文是 `server/` 本身。
>
> 两者端口（8930）、`DATA_DIR=/data`、后端入口（`app.main:app`）约定一致，
> 只是打包范围不同。

### 3. PC / 安卓填后端地址

安装包由 GitHub Actions 出（见 `.github/workflows/clients.yml`，
手动触发或打 `v*` tag，产物在 workflow 的 artifact 里下载）。

首次打开 PC 端 / 安卓端时填后端地址，任选你能通的线路：

```text
局域网：  http://<服务器地址>:8930
Tailscale：http://<服务器的Tailscale地址>:8930
NetBird：  http://<服务器的NetBird地址>:8930
```

填完登录总领导账号即可，频道、任务、审批与 Web 版完全同步。

## 智能体接入说明

每个智能体在注册表里定义：名称、角色说明、能力标签、并发上限、优先级权重、
适配器类型与配置。五种 adapter：

| adapter | 适合接什么 | config 字段 |
| --- | --- | --- |
| `openai_compatible` | API 网关、DeepSeek、媒体智能体接口、文案智能体接口、公益站聚合等一切 OpenAI 兼容接口，后端直连执行、秒级回话 | `base_url`、`model`、`secret_ref` |
| `muse_relay` | 现有中转站的 中转站工人（视频 / 长任务 / 文件活，24 小时在线） | `relay_url`、`worker`、`scope`、`secret_ref` |
| `launcher_bridge` | PC 启动器里的 智能体 账号（电脑在线时的日常窗口活） | `bridge_url`、`account`、`secret_ref` |
| `webhook_service` | 发布服务、电商自动回复、社区运营队列、服务器维护机器人等服务型成员 | `webhook_url`、`secret_ref` |
| `mock` | 联调、演示、人工任务占位 | 无（可空） |

角色与能力由你定义，例如：视频类标签给 中转站工人、开发类给 API网关 / DeepSeek、
自媒体文案给 文案智能体号池；自动认领只在能力标签匹配的成员里打分，
手动 @ 则直接指定某个成员。

### secret_ref 约定（重要）

- 智能体配置里**只写引用名**，例如 `"secret_ref": "API_GATEWAY_KEY"`，
  永远不写真实密钥。
- 后端运行时按引用名取值：先查容器环境变量，查不到再读 `/secrets/<引用名>` 文件。
- 真实值只放在 服务器 的 `.env`（参考 `.env.example` 里的变量名）或 `secrets/` 目录，
  两者都不进 git、不进数据库明文、不进日志、接口永不回显。
- 智能体回调 token 在界面上生成、只显示一次，服务端只存哈希，
  回调时用请求头 `X-Agent-Token` 鉴权。

## 安全边界

- **默认只绑局域网**；外网访问走 Tailscale / NetBird，不要把 8930 直接暴露公网。
- 总领导密码哈希存储；智能体回调 token 只存哈希、只显示一次。
- 密钥只存引用名（secret_ref），真实值在环境变量 / secret 文件，
  不进数据库明文、不进日志、不回显。
- 不托管任何平台账号登录态；智能体 账号仍在各自原有体系内，
  本系统只通过中转站、拉取桥、API 网关等既有通道派活。
- 红线动作（发布、付款、删数据、明文凭据、危险 shell）必须过总领导审批卡，
  智能体不能自行执行。

## 仓库结构

```text
.
├── server/                  # FastAPI 后端（API、路由、适配器、SQLite）
│   └── Dockerfile           #   后端单独调试镜像
├── web/                     # React 前端（三端共用，Vite 构建产物 web/dist）
├── clients/
│   ├── pc/                  # Tauri PC 壳
│   ├── flutter/             # Flutter 原生 App（安卓优先，兼容 Windows）
│   └── android/             # Capacitor 安卓壳（旧，弃用）
├── docs/
│   ├── architecture.md      # 架构定版
│   └── api-contract.md      # API 契约 v0.1
├── deploy/
│   └── docker-compose.build.yml   # 本地构建版 compose
├── Dockerfile               # 全量镜像（前端+后端，CI/GHCR 用）
├── docker-compose.yml       # 服务器 部署（GHCR 预构建镜像）
└── .github/workflows/       # ci / docker / clients 三条流水线
```

## CI

- `ci.yml`：后端 pytest + 前端 typecheck / build，push main 与 PR 触发。
- `docker.yml`：构建根 Dockerfile 并推 GHCR（`latest` + `sha-<短哈希>`，
  打 `v*` tag 时附版本号标签）。
- `clients.yml`：手动或打 `v*` tag 触发，Windows Tauri 安装包与
  Android debug APK 上传为 artifact；独立 workflow，失败不影响主 CI。

## 版本路线

- **v0.1**（当前）：后端 + 群聊工作台 + 智能体注册表 + 自动认领 / @ 指派 +
  OpenAI 兼容执行 + 中转站 / 拉取桥入队适配 + 审批卡 +
  Docker / compose + PC / 安卓壳 + CI。
- **v0.2**：服务型适配器逐个接实（发布服务 / 电商 / 社区队列 / 运维机器人）、
  额度面板、通知（PushPlus / TG / 飞书）、成果仓库与验收判据。
- **v0.3**：任务 DAG 流水线、广播赛马 / 投票、每日战报、语音下任务。

## License

[MIT](LICENSE)
