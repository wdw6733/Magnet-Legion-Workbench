# Agent 军团工作台（Magnet Legion Workbench）

**积木式派单**的多智能体工作台：新建任务像搭积木——
**① 选任务类型 ② 选执行智能体 ③ 写需求 ④ 点执行**，后台真执行，
结果在页面下方的「在办 / 等你拍板 / 已交付」三列里看，卡片可展开。

- **任务类型积木**：视频、文章文字、自媒体文章、代码开发、服务器维护、资金、其他
  （可增删）；每类可预配默认执行者，下单时自动带出，也可手工改选。
- **执行者积木**：启用的智能体成员（OpenAI 兼容接口、视频 / 生图、
  代码渲染、容器智能体、中转站工人、拉取桥、Webhook 等适配器），
  分主力 / 备用两组（备用默认折叠，配置区可改分组），积木上带健康诊断小字
  （诚实状态：在线只认新鲜心跳、互联待命单独标；额度余量有数据源才显示；
  最近失败原因），也可「自动认领」。任务详情带成本账（执行者 + 耗时，
  认领→完成口径；用量有记录才显示）。
- **红线审批**：命中发布 / 付款 / 删数据 / 明文凭据 / 危险命令的任务
  先进「等你拍板」，批准后才派发；审批卡带一句人话风险说明
  （会动什么、能否撤回）。
- **中途追加指令（steer）**：在办/阻塞卡展开即可追加。还没开工的并入
  需求；容器智能体步进前取走注入并回执「已送达」；其余执行者本轮无法
  中途注入，如实标「已记录，待执行者查看」，重派/续跑时自动带入——
  绝不假装送达。追加记录进任务事件日志，详情可见。
- **换执行者续跑**：在办/阻塞卡一键换人，自动拼交接上下文（原需求 +
  进度日志 + 已有产物 + 追加指令）建续跑任务真派发；原卡标记「已转交」
  并冻结，迟到回调不覆盖，防重复执行。红线未批过的续跑仍先审批。
- **Race 对抗模式（代码开发类可选，默认关）**：新建代码任务时可开——
  两个执行者独立出方案（并行）→ 互挑错 → 第三执行者合成（默认容器
  智能体，可改）→ 独立验收（机械检查非空/含代码或明确结论 + 验收
  执行者给通过/不通过）。父任务详情看各阶段状态与结果，合成结果汇总
  在父卡；任一阶段失败如实停在该阶段标阻塞，不假装完成。红线需求
  仍先进等你拍板，批准后才派阶段子任务。
- **Shadow 工作区快照**：代码类任务由容器智能体执行前，自动把其
  工作区 `task-<任务号>` 目录打包快照到 `data/shadow/`（仓外、不污染
  .git，保留最近 5 个）；任务详情可手动快照、一键回滚（二次确认，
  回滚前自动再快照当前状态）。范围硬限制：只动该任务目录，解包拒绝
  路径穿越与指向目录外的链接。需在 compose 里把容器智能体 workspace
  挂进本容器并设 `AGENT_WORKSPACE_DIR`（见 docker-compose.yml 注释），
  未配置时详情不显示快照区。
- **台账与例外收件箱**：聊天里派的活可用 `tools/pmo_ledger.py` 建卡回写；
  例外（红线 / 阻塞 / 额度 / 验收失败）统一进等你拍板列。
- **技能库与公司记忆**：任务完成自动沉淀，派单可带上下文。

不再有频道 / 清单 / OPC 管理界面和 PC / 安卓壳；频道与成员数据仍在库里、
API 仍可用，只是不再要求人去维护一堆界面。

## 快速开始

服务器上只需要三个文件：`docker-compose.yml`、`.env`、`data/`（+ 可选 `secrets/`）。

```bash
cp .env.example .env        # 填好各 secret_ref 对应的真实值
mkdir -p data secrets
docker compose up -d
```

- 镜像：`ghcr.io/<仓库所有者>/magnet-legion-workbench:latest`，`pull_policy: always`；
  离线时 `docker compose up -d --pull never`。
- 端口默认 `8930`（`.env` 里改 `LEGION_PORT`）；数据在 `./data`，备份就备这个目录。
- 健康检查：`GET /api/health`。

浏览器打开 `http://<服务器地址>:8930` 即积木派单页。首次部署先经 API 设置总领导
密码（`POST /api/auth/setup`），之后默认需要登录；内网部署可在 `.env` 设
`LEGION_OVERVIEW_PUBLIC=1` 开内网免登录模式（类型 / 成员列表 / 建任务 / 拍板
免登录，默认关闭，公网暴露时不要开）。

本地构建镜像：`docker compose -f deploy/docker-compose.build.yml up -d --build`。
根 `Dockerfile` 多阶段构建前端 + 后端（CI / GHCR 用）；`server/Dockerfile`
是后端单独调试镜像，两者端口与数据目录约定一致。

## 台账工具

协调者用 `tools/pmo_ledger.py` 建卡回写，鉴权走服务令牌
（部署机 `.env` 的 `LEGION_SERVICE_TOKEN`，自行生成随机值，未设置 = 关闭）
或 leader 登录 token：

```bash
export LEGION_BASE=http://127.0.0.1:8930
export LEGION_TOKEN=<服务令牌>          # 或 --token-file <path>
python3 tools/pmo_ledger.py create "任务标题" --body "背景"
python3 tools/pmo_ledger.py started <id> --log "开工"
python3 tools/pmo_ledger.py complete <id> --result "结果"
python3 tools/pmo_ledger.py overview    # 查台账
```

`create` 默认建台账卡（只记账不派发）；带 `--agent <id>` 真派发给该成员。
红线标题仍进待审批，不绕过。令牌只放环境变量或本地文件，绝不进仓库。

## 智能体接入

每个智能体在注册表（API）里定义：名称、角色、能力标签、并发、权重、适配器与配置。

| adapter | 适合接什么 | config 字段 |
| --- | --- | --- |
| `openai_compatible` | 一切 OpenAI 兼容接口，后端直连执行 | `base_url`、`model`、`secret_ref` |
| `openai_video` / `openai_image` | 视频 / 生图生成接口 | `base_url`、`model`、`secret_ref` |
| `code_render` | 模型写渲染代码、容器逐帧合成 MP4 | `base_url`、`model`、`secret_ref` |
| `container_agent` | 常开容器智能体（脚本 / 文件 / 服务器活） | `base_url`、`secret_ref` |
| `muse_network` | 互联工人（协调者网关转发） | `worker_name` |
| `muse_relay` | 中转站工人（长任务 / 文件活） | `relay_url`、`worker`、`scope`、`secret_ref` |
| `launcher_bridge` | PC 启动器账号（电脑在线时的窗口活） | `bridge_url`、`account`、`secret_ref` |
| `webhook_service` | 服务型成员 | `webhook_url`、`secret_ref` |
| `mock` | 联调、演示 | 无 |

### secret_ref 约定（重要）

- 配置里**只写引用名**，例如 `"secret_ref": "EXAMPLE_API_KEY"`，永不写真实密钥。
- 后端按引用名取值：先查容器环境变量，再读 `/secrets/<引用名>` 文件。
- 真实值只放在部署机 `.env` 或 `secrets/`，不进 git、不进数据库明文、
  不进日志、接口永不回显。智能体回调 token 只存哈希、只显示一次，
  回调时用请求头 `X-Agent-Token` 鉴权。

## 安全边界

- 默认只建议局域网 / 组网访问，不要把 8930 直接暴露公网；
  免登录总览只在内网开启。
- 总领导密码与回调 token 哈希存储；服务令牌未设置即关闭。
- 密钥只存引用名；不托管任何平台账号登录态。
- 红线动作必须过审批，智能体不能自行执行；访客只读角色后端硬拦截写操作。

## 仓库结构

```text
.
├── server/                  # FastAPI 后端（API、适配器、SQLite、durable 日志）
├── web/                     # 积木派单页（React + Vite）
├── tools/                   # pmo_ledger.py 台账工具
├── bridges/                 # 通用桥示例（容器智能体 / ACP）
├── docs/                    # 架构与 API 契约
├── deploy/                  # 本地构建版 compose
├── Dockerfile               # 全量镜像（前端+后端，CI/GHCR 用）
├── docker-compose.yml       # 部署（GHCR 预构建镜像）
└── .github/workflows/       # ci（隐私+pytest+前端）/ docker（GHCR）
```

## CI

- `ci.yml`：隐私检查（无个人数据）+ 后端 pytest + 前端 typecheck / build。
- `docker.yml`：构建根 Dockerfile 推 GHCR（`latest` + `sha-<短哈希>`）。

## License

[MIT](LICENSE)
