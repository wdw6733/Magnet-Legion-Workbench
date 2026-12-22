import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(str(tmp_path))) as c:
        yield c


@pytest.fixture()
def auth(client):
    client.post("/api/auth/setup", json={"password": "leader-pass"})
    r = client.post("/api/auth/login", json={"password": "leader-pass"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_muse_network_awaiting_pmo_and_callback_writeback(client, auth):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/agents", headers=auth, json={
        "name": "worker-x", "adapter": "muse_network", "role": "互联工人",
        "tags": ["dev", "code", "research", "video", "text"],
        "enabled": True, "concurrency": 2,
        "config": {"connection_id": "conn-secret-id", "worker_name": "worker-x",
                   "auto_accept": True}})
    assert r.status_code == 200, r.text
    agent = r.json()
    assert "conn-secret-id" not in r.text  # connection_id 不回显
    assert agent["config_public"]["worker_name"] == "worker-x"

    # 自动认领不抢单（mock 仍在时也不会被互联成员抢走由 mention 验证）
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "互联试点", "body": "只回复：互联试点通过",
        "assign_mode": "mention", "agent_id": agent["id"]})
    assert r.status_code == 200, r.text
    task = r.json()
    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert detail["status"] == "awaiting_pmo"
    kinds = [e["kind"] for e in detail["events"]]
    assert "awaiting_pmo" in kinds

    # PMO 回写：回调 token
    token = client.post(f"/api/agents/{agent['id']}/token", headers=auth).json()["token"]
    hdr = {"X-Agent-Token": token}
    r = client.post(f"/api/agent/tasks/{task['id']}/progress", headers=hdr,
                    json={"stage": "started", "log": "PMO 已转发，工人开工"})
    assert r.status_code == 200
    assert client.get(f"/api/tasks/{task['id']}", headers=auth).json()["status"] == "running"

    r = client.post(f"/api/agent/tasks/{task['id']}/complete", headers=hdr,
                    json={"result": "互联试点通过", "artifact_urls": []})
    assert r.status_code == 200
    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert detail["status"] == "done"  # auto_accept
    assert detail["result"] == "互联试点通过"

    # durable 日志已镜像
    durable = client.get("/api/durable/tasks", headers=auth).json()
    mine = [d for d in durable if d["idempotency_key"] == f"wb-task-{task['id']}"]
    assert mine and mine[0]["state"] == "done"
    ev = client.get(f"/api/durable/tasks/{mine[0]['id']}", headers=auth).json()["events"]
    assert "awaiting_pmo" in [e["type"] for e in ev]


def test_muse_network_not_auto_claimed(client, auth):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    # 停用 mock，只剩互联成员时 auto 任务应排队而不是被互联成员抢走
    for a in client.get("/api/agents", headers=auth).json():
        client.patch(f"/api/agents/{a['id']}", headers=auth, json={"enabled": False})
    client.post("/api/agents", headers=auth, json={
        "name": "worker-y", "adapter": "muse_network", "tags": ["dev"],
        "enabled": True, "concurrency": 2,
        "config": {"connection_id": "c1", "worker_name": "worker-y"}})
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "普通任务", "body": "x",
        "assign_mode": "auto", "tags": ["dev"]})
    assert r.json()["status"] == "queued"


def test_honest_presence_and_awaiting_counts(client, auth):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/agents", headers=auth, json={
        "name": "worker-z", "adapter": "muse_network", "tags": ["dev"],
        "enabled": True, "concurrency": 2,
        "config": {"connection_id": "c2", "worker_name": "worker-z"}})
    agent = r.json()
    # 互联成员不显示 online，而是互联待命
    assert agent["presence"] == "network_standby"
    assert agent["presence_label"] == "互联待命"
    # 无心跳的普通成员不显示在线
    for a in client.get("/api/agents", headers=auth).json():
        if a["adapter"] != "muse_network" and a["enabled"]:
            assert a["presence"] != "online" or (a["heartbeat_age_seconds"] or 10**9) <= 900
    client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "等转发", "body": "x",
        "assign_mode": "mention", "agent_id": agent["id"]})
    stats = client.get("/api/stats", headers=auth).json()
    assert stats["awaiting_pmo"] == 1
    assert stats["running"] == 0  # awaiting 不算运行中
    health = client.get("/api/health").json()
    assert health["tasks_awaiting_pmo"] == 1
    assert health["tasks_running"] == 0
    assert health["agents_network_standby"] >= 1
    task = [t for t in client.get("/api/tasks", headers=auth).json()
            if t["status"] == "awaiting_pmo"][0]
    assert task["waiting_seconds"] is not None
    assert task["waiting_overdue"] is False
