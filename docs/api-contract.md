# API 契约 v0.1（前后端/客户端共同遵守）

Base: `/api`，JSON。登录后用 `Authorization: Bearer <session_token>`。
智能体回调用 `X-Agent-Token: <token>`。实时事件 `GET /api/events`（SSE）。

## 积木派单 / Overview / 台账
- `GET /api/task-types` → [{id,name,icon,default_agent_id,default_agent_name,channel_id,sort,enabled}]
- `POST /api/task-types` {name,icon?,default_agent_id?,channel_id?}；`PATCH/DELETE /api/task-types/{id}`
  （default_agent_id 传 0 清除默认执行者；种子为通用类型、默认执行者为空）
- `POST /api/tasks` 带 `type_id` 积木派单：类型默认执行者自动带出（手工 agent_id 优先）、
  channel_id 可省略（类型归属频道或第一个频道）、真派发；红线仍进待审批
- `GET /api/overview` → {counts, agents（健康诊断瘦身版）, in_progress, decisions,
  delivered, failed_recent, quota}；任务摘要含成本账字段 duration_seconds /
  duration_basis（claimed_to_finished|created_to_finished）/ duration_final / usage
  （用量无记录为 null，不编造）
- `GET /api/agents` 每成员含 tier（main|backup，config.tier=backup 才备用，其余主力）、
  presence/presence_label、quota（worker-quota.json 匹配，无数据源为 null）、
  last_failure（最近 failed 任务摘要或 null）；`PATCH /api/agents/{id}/tier` {tier} 改分组
- 内网免登录模式 `LEGION_OVERVIEW_PUBLIC=1`（默认关，仅内网建议开）：overview、
  task-types、agents 列表（未带令牌时瘦身字段）、建任务、任务详情、approve/reject/cancel 免登录
- `POST /api/tasks` 带 `ledger_only:true` 建台账卡（只记账不派发，红线仍进待审批）
- `POST /api/tasks/{id}/progress|complete|fail|blocked` leader/服务令牌回写
- 服务令牌：部署机 `.env` 的 `LEGION_SERVICE_TOKEN` 以 Bearer 调用（默认未设置=关闭）

## Auth
- `POST /api/auth/setup` {password} 首次设置总领导密码（已设置则 409）
- `POST /api/auth/login` {password} → {token}
- `GET /api/auth/status` → {setup_done: bool}

## Channels
- `GET /api/channels` → [{id,name,icon,default_tags,sort}]
- `POST /api/channels` {name,icon?,default_tags?}
- `PATCH /api/channels/{id}` / `DELETE /api/channels/{id}`

## Agents
- `GET /api/agents` → [{id,name,adapter,role,tags,enabled,health,concurrency,
  running,weight,last_heartbeat,config_public}]（config_public 不含密钥值）
- `POST /api/agents` {name,adapter,role,tags,concurrency,weight,config}
- `PATCH /api/agents/{id}` / `DELETE /api/agents/{id}`
- `POST /api/agents/{id}/token` → {token}（只显示一次，存哈希）
- `POST /api/agents/{id}/ping` 适配器健康检查 → {ok,detail}

adapter 取值：`openai_compatible | muse_relay | launcher_bridge | webhook_service | mock`
config 示例：
- openai_compatible: {base_url, model, secret_ref}
- muse_relay: {relay_url, worker, scope, secret_ref}
- launcher_bridge: {bridge_url, account, secret_ref}
- webhook_service: {webhook_url, secret_ref}

## Tasks / Messages（群聊流）
- `GET /api/channels/{id}/feed?limit=100` → [{kind:"message"|"task", ...}]
  message: {id,channel_id,author_type:"leader"|"agent"|"system",author_id,
            author_name,body,created_at}
  task: 见下，含 events 摘要与 artifacts
- `POST /api/channels/{id}/messages` {body} 总领导发言
- `POST /api/tasks` {channel_id,title,body,tags?,priority?,
  assign_mode:"auto"|"mention"|"broadcast", agent_id?（mention 必填）,
  needs_approval?} → task（后端立即尝试认领/派发或进待审批）
- `GET /api/tasks?status=&channel_id=` / `GET /api/tasks/{id}`（含 events/artifacts）
- `POST /api/tasks/{id}/approve` {opinion?} / `POST /api/tasks/{id}/reject` {opinion}
- `POST /api/tasks/{id}/reroute` {agent_id?} 换人重派
- `POST /api/tasks/{id}/cancel`
- `POST /api/tasks/{id}/review` {action:"accept"|"return", opinion?}

task 字段：{id,channel_id,title,body,tags,priority,assign_mode,status,
agent_id,agent_name,result,error,created_at,updated_at,claimed_at,finished_at,
attempts,needs_approval}
status：pending_approval|queued|claimed|running|review|done|blocked|failed|cancelled

## 智能体回调（X-Agent-Token）
- `POST /api/agent/tasks/{id}/heartbeat` {stage?}
- `POST /api/agent/tasks/{id}/progress` {stage,log}
- `POST /api/agent/tasks/{id}/complete` {result,artifact_urls?}
- `POST /api/agent/tasks/{id}/fail` {reason}
- `POST /api/agent/tasks/{id}/blocked` {reason}

## SSE 事件
`GET /api/events` 事件类型：message.created、task.created、task.updated、
agent.updated、approval.requested。data 为对应对象 JSON。

## 系统
- `GET /api/health` → {ok,version,agents_online,tasks_running}
- `GET /api/stats` → {today_done,running,queued,pending_approval,agents:[...]}

## 第四批：分槽 / 交接包 / 审阅 / 穿透 / 大盘 / 脱敏红线
- 成员 `config.slot`：`video|code|writing|flex`（默认 flex）。
  `PATCH /api/agents/{id}/slot` {slot} 改槽位；积木标注槽位，
  任务类型→槽位映射（视频→video、代码开发→code、文章/自媒体→writing、
  其余 flex），派单推荐与自动认领优先对应槽位。
- 粘性会话：`POST /api/tasks/{id}/switch` 不传 agent_id 默认锁原执行者
  续跑；换人/续跑都生成标准交接包 `data/handoffs/task-<原id>/`
  （task.json+context.md+handoff.md+inputs/+artifacts/，包内脱敏无凭据），
  续跑需求引用包路径。`GET /api/tasks/{id}/handoff` 文件列表，
  `GET /api/tasks/{id}/handoff/files/{path}` 下载（防穿越）。
  `reroute` 不指定对象同样默认原执行者。
- 制品审阅：`POST /api/tasks/{id}/artifact-review`
  {action:"confirm"|"return"|"peer", opinion?, agent_id?}；
  confirm 标 reviewed_at，return 带意见建重做任务派原执行者，
  peer 选执行者建评审任务。详情含 `diff_summary`（有上一快照才给）。
- 原生穿透：任务详情 `native` 按执行者类型给真实入口信息
  （容器工作目录可复制/互联工人名/模型渠道），无深链不编造。
- 额度大盘：`GET /api/quota-board` 合并健康诊断——执行者水位/槽位/
  最近失败、工人额度池、视频账号池冷却倒计时、今日成功率与报错分布；
  无数据源的项为 null/空，前端不显示。
- 脱敏红线：需求含强敏感（私钥头/密钥样式/凭据赋值/私有路径/
  核心代码标记）禁止派备用执行者（建单/换人/改派/审阅转派均拦截并
  明示原因，自动认领排除备用）；弱密钥样式走备用前自动打码。
