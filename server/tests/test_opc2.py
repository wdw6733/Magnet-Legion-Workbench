"""OPC 第2批：绩效/额度 + 定时任务 + 每日战报。"""
import json
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.main import (build_daily_report, compute_agent_stats, create_app,
                      next_run_at, schedule_due)

TZ = ZoneInfo("Asia/Shanghai")


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(str(tmp_path))) as c:
        yield c


@pytest.fixture()
def auth(client):
    client.post("/api/auth/setup", json={"password": "leader-pass"})
    token = client.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def first_channel(client, auth):
    return client.get("/api/channels", headers=auth).json()[0]["id"]


def mock_agent(client, auth):
    return next(a for a in client.get("/api/agents", headers=auth).json()
                if a["name"] == "Mock示例智能体")


# ---------------- 纯函数：到点判定 ----------------

def test_next_run_daily_weekly_once():
    # 2026-12-21 是周一
    after = datetime(2026, 12, 21, 8, 0, tzinfo=TZ)
    assert next_run_at("daily", time_of_day="09:30", after=after, tz=TZ) == \
        datetime(2026, 12, 21, 9, 30, tzinfo=TZ)
    assert next_run_at("daily", time_of_day="07:00", after=after, tz=TZ) == \
        datetime(2026, 12, 22, 7, 0, tzinfo=TZ)
    # 每周三 09:00：本周三
    assert next_run_at("weekly", time_of_day="09:00", weekday=2, after=after, tz=TZ) == \
        datetime(2026, 12, 23, 9, 0, tzinfo=TZ)
    # 每周一 07:00：今天已过，顺延下周一
    assert next_run_at("weekly", time_of_day="07:00", weekday=0, after=after, tz=TZ) == \
        datetime(2026, 12, 28, 7, 0, tzinfo=TZ)
    # once：无时区按本地时区；过期也原样返回（到点补跑）
    assert next_run_at("once", run_at="2026-12-20T10:00", after=after, tz=TZ) == \
        datetime(2026, 12, 20, 10, 0, tzinfo=TZ)
    assert next_run_at("daily", time_of_day="25:99", after=after, tz=TZ) is None
    assert next_run_at("weekly", time_of_day="09:00", weekday=7, after=after, tz=TZ) is None
    assert next_run_at("bogus", after=after, tz=TZ) is None


def test_schedule_due():
    now = datetime(2026, 12, 21, 9, 0, tzinfo=TZ)
    past = (now - timedelta(minutes=1)).astimezone(timezone.utc).isoformat()
    future = (now + timedelta(minutes=1)).astimezone(timezone.utc).isoformat()
    assert schedule_due({"enabled": 1, "next_run_at": past}, now, TZ)
    assert not schedule_due({"enabled": 1, "next_run_at": future}, now, TZ)
    assert not schedule_due({"enabled": 0, "next_run_at": past}, now, TZ)
    assert not schedule_due({"enabled": 1, "next_run_at": None}, now, TZ)


# ---------------- 纯函数：绩效计算 ----------------

def test_compute_agent_stats_and_quota_match():
    now = datetime(2026, 12, 23, 12, 0, tzinfo=TZ)  # 周三，本周一 12-21
    agents = [
        {"id": 1, "name": "甲", "adapter": "muse_relay", "enabled": 1,
         "config": json.dumps({"worker": "worker-2"})},
        {"id": 2, "name": "乙", "adapter": "mock", "enabled": 1, "config": "{}"},
    ]
    def t(aid, status, when=None):
        return {"agent_id": aid, "status": status,
                "finished_at": when, "updated_at": when}
    tasks = [
        t(1, "done", "2026-12-23T10:00:00+08:00"),   # 今日
        t(1, "done", "2026-12-21T10:00:00+08:00"),   # 本周一
        t(1, "done", "2026-12-20T10:00:00+08:00"),   # 上周日
        t(1, "failed", "2026-12-23T11:00:00+08:00"),
        t(1, "blocked"),
        t(1, "running"), t(1, "claimed"),
        t(2, "queued"),
    ]
    quota = {"workers": {
        "worker-2": {"quota_weekly": 50, "quota_extra": 9, "token": "should-not-leak"},
        "worker-9": {"quota_weekly": 3},
    }, "updated_at": 123}
    out = compute_agent_stats(agents, tasks, quota, now=now, tz=TZ)
    a1, a2 = out["agents"]
    assert (a1["today_done"], a1["week_done"], a1["done"]) == (1, 2, 3)
    assert a1["success_rate"] == round(3 / 5, 4)
    assert a1["in_hand"] == 2
    assert a1["quota"] == {"quota_weekly": 50, "quota_extra": 9}
    assert a1["quota_key"] == "worker-2"
    assert a2["success_rate"] is None and a2["quota"] is None
    # 没匹配上的额度原样附摘要（且不带密钥字段）
    assert out["quota_raw"]["workers"] == {"worker-9": {"quota_weekly": 3}}
    assert "should-not-leak" not in json.dumps(out)
    assert compute_agent_stats(agents, tasks, None, now=now, tz=TZ)["quota_raw"] is None


# ---------------- 纯函数：战报汇总 ----------------

def test_build_daily_report():
    tasks = [
        {"id": 1, "title": "昨日活", "status": "done", "agent_id": 7,
         "channel_id": 1, "finished_at": "2026-12-22T20:00:00+08:00",
         "updated_at": None, "error": None, "created_at": None},
        {"id": 2, "title": "前日活", "status": "done", "agent_id": 7,
         "channel_id": 1, "finished_at": "2026-12-21T20:00:00+08:00",
         "updated_at": None, "error": None, "created_at": None},
        {"id": 3, "title": "卡住的", "status": "blocked", "agent_id": None,
         "channel_id": 1, "finished_at": None, "updated_at": None,
         "error": "缺额度", "created_at": None},
        {"id": 4, "title": "排队活", "status": "queued", "agent_id": None,
         "channel_id": 1, "finished_at": None, "updated_at": None,
         "error": None, "created_at": None},
        {"id": 5, "title": "等批准", "status": "pending_approval", "agent_id": None,
         "channel_id": 1, "finished_at": None, "updated_at": None,
         "error": None, "created_at": None},
    ]
    checklist = [{"id": 1, "title": "清单待办", "status": "todo", "channel_id": 1},
                 {"id": 2, "title": "清单进行", "status": "doing", "channel_id": 1}]
    r = build_daily_report(tasks, checklist, {7: "甲"}, date(2026, 12, 23), TZ)
    assert r["yesterday"]["date"] == "2026-12-22"
    assert r["yesterday"]["count"] == 1
    assert r["yesterday"]["tasks"][0]["agent_name"] == "甲"
    assert [b["title"] for b in r["blocked"]] == ["卡住的"]
    assert r["today_todo"]["count"] == 2
    assert [c["title"] for c in r["today_todo"]["checklist"]] == ["清单待办"]
    assert [q["title"] for q in r["today_todo"]["queued"]] == ["排队活"]
    assert [p["title"] for p in r["pending_approval"]] == ["等批准"]
    assert "昨日完成 1" in r["text"] and "缺额度" in r["text"] and "清单待办" in r["text"]


# ---------------- API ----------------

def test_agents_stats_api(client, auth, tmp_path):
    assert client.get("/api/agents/stats").status_code == 401
    cid = first_channel(client, auth)
    mock = mock_agent(client, auth)
    client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "绩效任务", "body": "x",
        "assign_mode": "mention", "agent_id": mock["id"], "auto_accept": True})
    (tmp_path / "worker-quota.json").write_text(json.dumps(
        {"workers": {"worker-9": {"quota_weekly": 3}}}), encoding="utf-8")
    out = client.get("/api/agents/stats", headers=auth).json()
    row = next(a for a in out["agents"] if a["agent_id"] == mock["id"])
    assert row["today_done"] == 1 and row["week_done"] == 1
    assert row["success_rate"] == 1.0 and row["in_hand"] == 0
    assert out["quota_raw"]["workers"]["worker-9"]["quota_weekly"] == 3


def test_schedules_crud(client, auth):
    assert client.get("/api/schedules").status_code == 401
    cid = first_channel(client, auth)
    mock = mock_agent(client, auth)
    s = client.post("/api/schedules", headers=auth, json={
        "title": "每日巡检", "body": "查一遍", "channel_id": cid,
        "agent_id": mock["id"], "cron_kind": "daily", "time_of_day": "09:30"})
    assert s.status_code == 200, s.text
    s = s.json()
    assert s["enabled"] and s["next_run_at"] and s["agent_name"] == mock["name"]
    # 校验失败
    assert client.post("/api/schedules", headers=auth, json={
        "title": "x", "channel_id": cid, "cron_kind": "daily"}).status_code == 400
    assert client.post("/api/schedules", headers=auth, json={
        "title": "x", "channel_id": 99999, "cron_kind": "daily",
        "time_of_day": "09:00"}).status_code == 404
    assert client.post("/api/schedules", headers=auth, json={
        "title": "x", "channel_id": cid, "cron_kind": "weekly",
        "time_of_day": "09:00", "weekday": 9}).status_code == 400
    # 启停 + 改时间 + 清成员
    r = client.patch(f"/api/schedules/{s['id']}", headers=auth,
                     json={"enabled": False, "agent_id": None}).json()
    assert r["enabled"] is False and r["agent_id"] is None
    r = client.patch(f"/api/schedules/{s['id']}", headers=auth,
                     json={"enabled": True, "time": "08:15"}).json()
    assert r["enabled"] is True and r["time_of_day"] == "08:15" and r["next_run_at"]
    assert len(client.get("/api/schedules", headers=auth).json()) == 1
    assert client.delete(f"/api/schedules/{s['id']}", headers=auth).status_code == 200
    assert client.delete(f"/api/schedules/{s['id']}", headers=auth).status_code == 404
    assert client.get("/api/schedules", headers=auth).json() == []


def test_schedule_fires_and_creates_task(tmp_path, monkeypatch):
    monkeypatch.setenv("LEASE_CHECK_SECONDS", "1")
    with TestClient(create_app(str(tmp_path))) as client:
        client.post("/api/auth/setup", json={"password": "leader-pass"})
        token = client.post("/api/auth/login",
                            json={"password": "leader-pass"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        cid = first_channel(client, auth)
        mock = mock_agent(client, auth)
        past = (datetime.now(TZ) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
        s = client.post("/api/schedules", headers=auth, json={
            "title": "到点任务", "body": "定时派的", "channel_id": cid,
            "agent_id": mock["id"], "cron_kind": "once", "run_at": past}).json()
        deadline = time.time() + 8
        tasks = []
        while time.time() < deadline:
            tasks = [t for t in client.get("/api/tasks", headers=auth).json()
                     if t["title"] == "到点任务"]
            if tasks:
                break
            time.sleep(0.3)
        assert tasks and tasks[0]["agent_id"] == mock["id"]
        after = client.get("/api/schedules", headers=auth).json()[0]
        assert after["id"] == s["id"]
        assert after["enabled"] is False and after["last_run_at"]
        assert after["next_run_at"] is None


def test_daily_report_api(client, auth):
    assert client.get("/api/report/daily").status_code == 401
    cid = first_channel(client, auth)
    client.post("/api/checklist", headers=auth,
                json={"title": "战报清单项", "channel_id": cid})
    r = client.get("/api/report/daily", headers=auth).json()
    assert r["today_todo"]["count"] >= 1
    assert "战报清单项" in r["text"]
    assert r["yesterday"]["count"] == 0
    assert client.get("/api/report/daily?date=2026-13-40",
                      headers=auth).status_code == 400
    r2 = client.get("/api/report/daily?date=2026-12-23", headers=auth).json()
    assert r2["date"] == "2026-12-23" and r2["yesterday"]["date"] == "2026-12-22"


def test_checklist_dispatch_dedup(client, auth):
    cid = first_channel(client, auth)
    # 停用成员 mention -> 任务挂 queued，便于测防重
    idle = client.post("/api/agents", headers=auth, json={
        "name": "停用成员", "adapter": "mock", "enabled": False}).json()
    item = client.post("/api/checklist", headers=auth,
                       json={"title": "防重清单", "channel_id": cid}).json()
    payload = {"channel_id": cid, "title": "防重清单：做甲", "body": "做甲",
               "assign_mode": "mention", "agent_id": idle["id"],
               "checklist_id": item["id"]}
    t1 = client.post("/api/tasks", headers=auth, json=payload)
    assert t1.status_code == 200, t1.text
    assert t1.json()["checklist_id"] == item["id"]
    assert t1.json()["status"] == "queued"
    dup = client.post("/api/tasks", headers=auth, json=payload)
    assert dup.status_code == 409
    assert f"#{t1.json()['id']}" in dup.json()["detail"]
    # 同清单不同指令（标题不同）可下发
    other = client.post("/api/tasks", headers=auth,
                        json={**payload, "title": "防重清单：做乙", "body": "做乙"})
    assert other.status_code == 200, other.text
    # 取消后同指令可再下发
    client.post(f"/api/tasks/{t1.json()['id']}/cancel", headers=auth, json={})
    again = client.post("/api/tasks", headers=auth, json=payload)
    assert again.status_code == 200, again.text
    # 不带 checklist_id 的普通建卡不受防重影响
    plain = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "防重清单：做甲", "body": "做甲",
        "assign_mode": "mention", "agent_id": idle["id"]})
    assert plain.status_code == 200
    # 清单不存在
    assert client.post("/api/tasks", headers=auth, json={
        **payload, "checklist_id": 99999, "title": "x"}).status_code == 404


def test_checklist_doing_syncs_back_to_todo(client, auth):
    cid = first_channel(client, auth)
    idle = client.post("/api/agents", headers=auth, json={
        "name": "停用成员2", "adapter": "mock", "enabled": False}).json()
    item = client.post("/api/checklist", headers=auth,
                       json={"title": "联动清单", "channel_id": cid}).json()
    client.patch(f"/api/checklist/{item['id']}", headers=auth, json={"status": "doing"})
    t = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "联动清单：做甲", "body": "做甲",
        "assign_mode": "mention", "agent_id": idle["id"],
        "checklist_id": item["id"]}).json()
    # 任务未结束：清单保持 doing，卡片带最近任务
    items = client.get("/api/checklist", headers=auth).json()
    me = [c for c in items if c["id"] == item["id"]][0]
    assert me["status"] == "doing"
    assert me["last_task_id"] == t["id"] and me["last_task_status"] == "queued"
    # 取消任务 -> 清单自动回待办
    client.post(f"/api/tasks/{t['id']}/cancel", headers=auth, json={})
    items = client.get("/api/checklist", headers=auth).json()
    me = [c for c in items if c["id"] == item["id"]][0]
    assert me["status"] == "todo"
    assert me["last_task_status"] == "cancelled"
    # 存量卡住自愈：手动置 doing 且无未结束任务，列表即回待办
    client.patch(f"/api/checklist/{item['id']}", headers=auth, json={"status": "doing"})
    items = client.get("/api/checklist", headers=auth).json()
    me = [c for c in items if c["id"] == item["id"]][0]
    assert me["status"] == "todo"
