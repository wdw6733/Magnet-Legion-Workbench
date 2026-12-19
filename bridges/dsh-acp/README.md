# DSH ACP 桥接服务

把本机 DSH（DeepSeek Harness）接入 Agent军团工作台：工作台以 `webhook_service`
适配器把任务 POST 到本服务，本服务用官方 ACP 协议（`dsh --profile acp`，stdio
JSON-RPC）驱动 DSH 执行，再用回调 Token 把结果送回工作台。

## 配置（.env，600 权限）

```
BRIDGE_PORT=8931
BRIDGE_SECRET=<与工作台成员配置一致的共享密钥>
WORKBENCH_URL=http://<工作台服务器地址>:8930
AGENT_TOKEN=<工作台里该成员生成的回调 Token>
DSH_BIN=<dsh 可执行文件路径>
ACP_AUTO_APPROVE=0
DSH_MODEL=["provider","model"]  # 可选，指定会话模型路由
```

`ACP_AUTO_APPROVE=1` 时自动批准 DSH 的工具权限请求；默认拒绝（安全优先，
纯问答类任务不受影响，需要 DSH 动手改文件/跑命令时再打开）。

## 运行

以能运行 `dsh` 的同一用户运行（DSH 会话数据在该用户 home 下）：

```
set -a; . ./.env; set +a; python3 bridge.py
```

健康检查：`GET /health`。任务入口：`POST /hook`（Authorization: Bearer BRIDGE_SECRET）。
