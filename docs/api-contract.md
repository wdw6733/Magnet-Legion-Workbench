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
