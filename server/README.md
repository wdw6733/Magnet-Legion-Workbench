# Agent 军团工作台 — 容器后端（server/）

FastAPI + SQLite(WAL)，单容器可跑。API 契约见 `../docs/api-contract.md`，
架构见 `../docs/architecture.md`。

## 启动

本地开发：

```bash
cd server
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
DATA_DIR=./data PORT=8930 .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8930
```

Docker：

```bash
docker build -t magnet-legion-workbench server/
docker run -d --name mlw -p 8930:8930 -v mlw-data:/data \
  -e API_GATEWAY_KEY=... -e RELAY_TOKEN=... \
  magnet-legion-workbench
```

首次打开 Web 后走 `POST /api/auth/setup` 设置总领导密码，再登录。
空库首次启动自动种子 7 个频道 + 智能体模板（默认禁用待配置，
另有一个启用的 Mock 示例智能体方便联调，正式使用请禁用/删除）。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` | `8930` | 监听端口 |
| `DATA_DIR` | `/data` | SQLite 数据目录（容器卷挂载点） |
| `LEASE_SECONDS` | `1800` | 认领租约：claimed/running 超此时长无心跳则释放改派（尝试上限 3） |
| `LEASE_CHECK_SECONDS` | `30` | 租约巡检间隔 |
| `STATIC_DIR` | `/app/static` | 前端静态目录；存在 `index.html` 时托管 SPA（fallback 到 index.html） |
| 任意 `secret_ref` 引用的变量 | — | 智能体配置只存引用名（如 `API_GATEWAY_KEY`），真实密钥从环境变量读，永不进 DB/日志/响应 |

## 智能体接入要点

- `openai_compatible`：后端直连 `{base_url}/chat/completions`（Bearer 密钥、120s 超时），
  结果进 `review` 待总领导验收；失败自动改派一次未试成员。
- `muse_relay` / `launcher_bridge` / `webhook_service`：入队式，POST 任务到配置的
  `relay_url` / `bridge_url` / `webhook_url`（Bearer 密钥），成功后状态 `running`，
  等对方用智能体 token 回调 `/api/agent/tasks/{id}/heartbeat|progress|complete|fail|blocked`
  （请求头 `X-Agent-Token`，token 在智能体管理里生成、只显示一次、存哈希）。
  配置缺失时任务进 `blocked` 并说明缺什么。
- `mock`：延时 1 秒返回模拟结果进 `review`，仅联调。

## 红线审批

任务 `needs_approval=true`，或标题/正文命中发布/付款/删除数据/明文密码/危险命令等
关键词时，先进 `pending_approval`，总领导 approve 后才派发。

## 测试

```bash
cd server
.venv/bin/python -m pytest tests/ -q
```
