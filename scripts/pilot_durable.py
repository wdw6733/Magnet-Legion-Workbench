#!/usr/bin/env python3
"""试点验证：durable 任务全链路（日志即真相 + 例外收件箱）。

用 FastAPI TestClient 在临时目录起真实后端（不连任何线上服务），
端到端跑两条链，每步打印结果，任一步失败以非零码退出：

  链 A（正常交付）：幂等建单（重复建返回同一单）→ 领单租约 →
                    心跳续租 → 提交产物（重复提交幂等）→ 验收通过 → done
  链 B（例外续跑）：建单 → 领单 → 心跳 → 抛例外进收件箱 →
                    收件箱批准 → 原地续跑 → 交产物 → 验收通过 → done
  附带：拒绝一条例外 → 任务进 blocked；非法 decision 被 400 拦下。

运行（仓库根目录）：
  pip install -r server/requirements-dev.txt
  python3 scripts/pilot_durable.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402

STEP = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global STEP
    STEP += 1
    mark = "PASS" if cond else "FAIL"
    print(f"[{STEP:02d}] {mark} {name}" + (f" — {detail}" if detail else ""))
    if not cond:
        raise SystemExit(f"试点失败：第 {STEP} 步「{name}」未通过 {detail}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="durable-pilot-") as data_dir:
        with TestClient(create_app(data_dir)) as c:
            r = c.post("/api/auth/setup", json={"password": "pilot-pass"})
            check("初始化账号", r.status_code == 200, f"HTTP {r.status_code}")
            token = c.post("/api/auth/login",
                           json={"password": "pilot-pass"}).json()["token"]
            h = {"Authorization": f"Bearer {token}"}
            check("登录拿 token", bool(token))
            check("无鉴权访问例外收件箱被拦",
                  c.get("/api/durable/exceptions").status_code == 401)

            # ---------- 链 A：正常交付 ----------
            body = {"title": "试点任务A", "goal": "验证正常交付链",
                    "channel": "试点", "idempotency_key": "pilot-a-1"}
            r1 = c.post("/api/durable/tasks", headers=h, json=body)
            r2 = c.post("/api/durable/tasks", headers=h, json=body)
            tid_a = r1.json()["task"]["id"]
            check("幂等建单：首次 created=true",
                  r1.status_code == 200 and r1.json()["created"] is True,
                  f"task #{tid_a}")
            check("幂等建单：重复建返回同一单 created=false",
                  r2.json()["created"] is False
                  and r2.json()["task"]["id"] == tid_a)

            r = c.post(f"/api/durable/tasks/{tid_a}/lease", headers=h,
                       json={"worker_id": "pilot-worker"})
            check("领单租约", r.status_code == 200
                  and r.json()["lease"]["worker_id"] == "pilot-worker",
                  f"attempt={r.json()['lease']['attempt']}")
            r = c.post(f"/api/durable/tasks/{tid_a}/lease", headers=h,
                       json={"worker_id": "other-worker"})
            check("运行中重复领单被拒", r.status_code == 409,
                  f"HTTP {r.status_code}")

            r = c.post(f"/api/durable/tasks/{tid_a}/heartbeat", headers=h,
                       json={"worker_id": "pilot-worker",
                             "checkpoint": {"step": 1, "note": "开工"}})
            check("心跳续租 + checkpoint", r.status_code == 200)

            art = {"worker_id": "pilot-worker",
                   "artifact": {"path": "pilot/a.txt", "sha": "demo"}}
            r1 = c.post(f"/api/durable/tasks/{tid_a}/artifact", headers=h, json=art)
            r2 = c.post(f"/api/durable/tasks/{tid_a}/artifact", headers=h, json=art)
            check("提交产物", r1.status_code == 200 and r1.json()["created"] is True,
                  f"seq={r1.json()['seq']}")
            check("重复提交同一产物幂等（不重复记账）",
                  r2.json()["created"] is False and r2.json()["seq"] == r1.json()["seq"])

            r = c.post(f"/api/durable/tasks/{tid_a}/verify", headers=h,
                       json={"verifier": "judge", "passed": True,
                             "detail": "判据全过"})
            check("验收通过 → done", r.json()["task"]["state"] == "done")
            detail = c.get(f"/api/durable/tasks/{tid_a}", headers=h).json()
            check("事件日志可还原状态（日志即真相）",
                  detail["replay_state"] == "done",
                  "事件链: " + "→".join(e["type"] for e in detail["events"]))

            # ---------- 链 B：抛例外 → 批准 → 原地续跑 ----------
            tid_b = c.post("/api/durable/tasks", headers=h, json={
                "title": "试点任务B", "goal": "验证例外续跑链",
                "channel": "试点",
                "idempotency_key": "pilot-b-1"}).json()["task"]["id"]
            c.post(f"/api/durable/tasks/{tid_b}/lease", headers=h,
                   json={"worker_id": "pilot-worker"})
            c.post(f"/api/durable/tasks/{tid_b}/heartbeat", headers=h,
                   json={"worker_id": "pilot-worker",
                         "checkpoint": {"step": 1}})
            check("链B 建单+领单+心跳", True, f"task #{tid_b}")

            r = c.post(f"/api/durable/tasks/{tid_b}/exception", headers=h, json={
                "kind": "blocked", "summary": "试点：缺输入，需要拍板是否继续",
                "options": ["继续", "放弃"]})
            check("抛例外进收件箱", r.status_code == 200,
                  f"exception #{r.json()['exception']['id']}")
            eid = r.json()["exception"]["id"]
            state = c.get(f"/api/durable/tasks/{tid_b}",
                          headers=h).json()["task"]["state"]
            check("抛例外后任务进 waiting_human", state == "waiting_human")

            inbox = c.get("/api/durable/exceptions", headers=h).json()
            check("收件箱可见该例外（带任务标题/类型/原因）",
                  len(inbox) == 1 and inbox[0]["id"] == eid
                  and inbox[0]["task_title"] == "试点任务B"
                  and inbox[0]["kind"] == "blocked"
                  and "缺输入" in inbox[0]["summary"])

            r = c.post(f"/api/durable/exceptions/{eid}/decide", headers=h,
                       json={"decision": "maybe"})
            check("非法 decision 被 400 拦下、状态不动",
                  r.status_code == 400
                  and len(c.get("/api/durable/exceptions", headers=h).json()) == 1)

            r = c.post(f"/api/durable/exceptions/{eid}/decide", headers=h,
                       json={"decision": "approved"})
            check("收件箱批准", r.status_code == 200
                  and r.json()["exception"]["state"] == "approved")
            detail = c.get(f"/api/durable/tasks/{tid_b}", headers=h).json()
            check("批准后原地续跑（回 running，日志一致）",
                  detail["task"]["state"] == "running"
                  and detail["replay_state"] == "running")
            check("收件箱已清空",
                  c.get("/api/durable/exceptions", headers=h).json() == [])

            r = c.post(f"/api/durable/tasks/{tid_b}/heartbeat", headers=h,
                       json={"worker_id": "pilot-worker",
                             "checkpoint": {"step": 2, "note": "续跑"}})
            check("续跑后心跳正常（租约仍在）", r.status_code == 200)
            c.post(f"/api/durable/tasks/{tid_b}/artifact", headers=h, json={
                "worker_id": "pilot-worker",
                "artifact": {"path": "pilot/b.txt", "sha": "demo"}})
            r = c.post(f"/api/durable/tasks/{tid_b}/verify", headers=h,
                       json={"verifier": "judge", "passed": True})
            check("链B 交产物+验收通过 → done",
                  r.json()["task"]["state"] == "done")

            # ---------- 附带：拒绝例外 → blocked ----------
            tid_c = c.post("/api/durable/tasks", headers=h, json={
                "title": "试点任务C", "idempotency_key": "pilot-c-1"}
            ).json()["task"]["id"]
            eid_c = c.post(f"/api/durable/tasks/{tid_c}/exception", headers=h,
                           json={"kind": "redline",
                                 "summary": "试点：红线动作申请"}
                           ).json()["exception"]["id"]
            c.post(f"/api/durable/exceptions/{eid_c}/decide", headers=h,
                   json={"decision": "rejected"})
            state = c.get(f"/api/durable/tasks/{tid_c}",
                          headers=h).json()["task"]["state"]
            check("拒绝例外 → 任务进 blocked（不执行）", state == "blocked")

    print(f"\n试点全部通过：{STEP} 步（链A 正常交付 + 链B 例外批准续跑 + 拒绝拦截）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
