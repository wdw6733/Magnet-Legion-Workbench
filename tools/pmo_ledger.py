#!/usr/bin/env python3
"""PMO 台账工具（聊天优先）：聊天里派活后建卡记账，进度/结果回写，台账可查。

鉴权：服务令牌（部署机 .env 的 LEGION_SERVICE_TOKEN）或 leader 登录 token。
令牌从环境变量 LEGION_TOKEN 或 --token-file 读取，绝不写进仓库/聊天。

用法：
  export LEGION_BASE=http://127.0.0.1:8930        # 工作台地址
  export LEGION_TOKEN=...                          # 或 --token-file <path>
  pmo_ledger.py create "任务标题" [--body "背景"] [--channel 1] [--agent 14]
  pmo_ledger.py started <id> [--log "开工说明"]
  pmo_ledger.py complete <id> --result "结果" [--artifact <url>]...
  pmo_ledger.py fail <id> --reason "原因"
  pmo_ledger.py blocked <id> --reason "卡点"
  pmo_ledger.py list [--status running]
  pmo_ledger.py show <id>
  pmo_ledger.py overview

create 默认建台账卡（ledger_only，只记账不派发）；带 --agent 时按 mention
真派发给该成员。红线标题仍进待审批，不绕过。
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def call(base: str, token: str, method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw[:300]}


def main() -> int:
    ap = argparse.ArgumentParser(description="PMO 台账工具")
    ap.add_argument("--base", default=os.environ.get("LEGION_BASE", "http://127.0.0.1:8930"))
    ap.add_argument("--token-file", default=os.environ.get("LEGION_TOKEN_FILE", ""))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("create")
    p.add_argument("title")
    p.add_argument("--body", default="")
    p.add_argument("--channel", type=int, default=None)
    p.add_argument("--agent", type=int, default=None, help="真派发给该成员 id")
    p.add_argument("--tags", default="", help="逗号分隔")

    p = sub.add_parser("started")
    p.add_argument("id", type=int)
    p.add_argument("--log", default="")

    p = sub.add_parser("complete")
    p.add_argument("id", type=int)
    p.add_argument("--result", default="")
    p.add_argument("--artifact", action="append", default=[])

    for name in ("fail", "blocked"):
        p = sub.add_parser(name)
        p.add_argument("id", type=int)
        p.add_argument("--reason", default="")

    p = sub.add_parser("cancel")
    p.add_argument("id", type=int)

    p = sub.add_parser("list")
    p.add_argument("--status", default="")

    p = sub.add_parser("show")
    p.add_argument("id", type=int)

    sub.add_parser("overview")
    args = ap.parse_args()

    token = os.environ.get("LEGION_TOKEN", "").strip()
    if not token and args.token_file:
        with open(os.path.expanduser(args.token_file), encoding="utf-8") as fh:
            token = fh.read().strip()
    if not token:
        print("缺令牌：设置 LEGION_TOKEN 或 --token-file", file=sys.stderr)
        return 2

    if args.cmd == "create":
        channel = args.channel
        if channel is None:
            status, chans = call(args.base, token, "GET", "/api/channels")
            if status != 200 or not chans:
                print(f"取频道失败 HTTP {status}: {chans}", file=sys.stderr)
                return 1
            channel = chans[0]["id"]
        body = {"channel_id": channel, "title": args.title, "body": args.body,
                "tags": [t.strip() for t in args.tags.split(",") if t.strip()]}
        if args.agent:
            body.update({"assign_mode": "mention", "agent_id": args.agent})
        else:
            body.update({"assign_mode": "auto", "ledger_only": True,
                         "use_channel_default": False})
        status, out = call(args.base, token, "POST", "/api/tasks", body)
    elif args.cmd == "started":
        status, out = call(args.base, token, "POST",
                           f"/api/tasks/{args.id}/progress",
                           {"stage": "started", "log": args.log})
    elif args.cmd == "complete":
        status, out = call(args.base, token, "POST",
                           f"/api/tasks/{args.id}/complete",
                           {"result": args.result, "artifact_urls": args.artifact})
    elif args.cmd in ("fail", "blocked"):
        status, out = call(args.base, token, "POST",
                           f"/api/tasks/{args.id}/{args.cmd}",
                           {"reason": args.reason})
    elif args.cmd == "cancel":
        status, out = call(args.base, token, "POST",
                           f"/api/tasks/{args.id}/cancel", {})
    elif args.cmd == "list":
        q = f"?status={args.status}" if args.status else ""
        status, out = call(args.base, token, "GET", f"/api/tasks{q}")
        if status == 200 and isinstance(out, list):
            out = [{"id": t["id"], "title": t["title"], "status": t["status"],
                    "agent_name": t.get("agent_name"),
                    "updated_at": t.get("updated_at")} for t in out[:50]]
    elif args.cmd == "show":
        status, out = call(args.base, token, "GET", f"/api/tasks/{args.id}")
    else:  # overview
        status, out = call(args.base, token, "GET", "/api/overview")

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
