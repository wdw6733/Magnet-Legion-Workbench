"""优化第一批：执行者分组 / 自媒体文章类型 / 健康诊断 / 每任务成本账。"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.main import agent_tier, create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("LEGION_OVERVIEW_PUBLIC", raising=False)
    monkeypatch.delenv("LEGION_SERVICE_TOKEN", raising=False)
    with TestClient(create_app(str(tmp_path))) as c:
        c.tmp_path = tmp_path
        yield c


@pytest.fixture()
def auth(client):
    assert client.post("/api/auth/setup", json={"password": "leader-pass"}).status_code == 200
    token = client.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_agent_tier_conservative():
    # 无 tier / 非法值 / main 一律主力，只有 backup 进备用（不按 adapter 猜）
    assert agent_tier({"config": "{}"}) == "main"
    assert agent_tier({"config": json.dumps({"tier": "backup"})}) == "backup"
    assert agent_tier({"config": json.dumps({"tier": "main"})}) == "main"
    assert agent_tier({"config": json.dumps({"tier": "vip"})}) == "main"
    assert agent_tier({"config": None}) == "main"


def test_tier_patch_endpoint_and_grouping_fields(client, auth):
    agents = client.get("/api/agents", headers=auth).json()
    assert all(a["tier"] == "main" for a in agents)
    mock = next(a for a in agents if a["adapter"] == "mock")

    r = client.patch(f"/api/agents/{mock['id']}/tier", headers=auth,
                     json={"tier": "backup"})
    assert r.status_code == 200 and r.json()["tier"] == "backup"
    agents = client.get("/api/agents", headers=auth).json()
    assert next(a for a in agents if a["id"] == mock["id"])["tier"] == "backup"

    assert client.patch(f"/api/agents/{mock['id']}/tier", headers=auth,
                        json={"tier": "vip"}).status_code == 400
    assert client.patch("/api/agents/99999/tier", headers=auth,
                        json={"tier": "main"}).status_code == 404
    # 未登录不能改分组
    assert client.patch(f"/api/agents/{mock['id']}/tier",
                        json={"tier": "main"}).status_code == 401


def test_self_media_type_seeded_and_legacy_migration(tmp_path, monkeypatch):
    monkeypatch.delenv("LEGION_OVERVIEW_PUBLIC", raising=False)
    # 模拟旧库：已有类型（含文章文字配了默认执行者）、无自媒体文章、无 meta 标记
    with TestClient(create_app(str(tmp_path))) as c:
        assert c.post("/api/auth/setup", json={"password": "leader-pass"}).status_code == 200
        token = c.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
        hdr = {"Authorization": f"Bearer {token}"}
        types = c.get("/api/task-types", headers=hdr).json()
        sm = next(t for t in types if t["name"] == "自媒体文章")
        assert c.delete(f"/api/task-types/{sm['id']}", headers=hdr).status_code == 200
        mock = next(a for a in c.get("/api/agents", headers=hdr).json()
                    if a["adapter"] == "mock")
        art = next(t for t in types if t["name"] == "文章文字")
        c.patch(f"/api/task-types/{art['id']}", headers=hdr,
                json={"default_agent_id": mock["id"]})
    # 抹掉一次性标记，模拟从未迁移过的旧库
    conn = sqlite3.connect(tmp_path / "workbench.db")
    conn.execute("DELETE FROM meta WHERE key='seeded_type_self_media_v1'")
    conn.commit(); conn.close()

    with TestClient(create_app(str(tmp_path))) as c:
        token = c.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
        hdr = {"Authorization": f"Bearer {token}"}
        types = c.get("/api/task-types", headers=hdr).json()
        names = [t["name"] for t in types]
        sm = next(t for t in types if t["name"] == "自媒体文章")
        # 紧随文章文字之后，默认执行者参照文章文字预配
        assert names.index("自媒体文章") == names.index("文章文字") + 1
        assert sm["default_agent_id"] == mock["id"]
        # 用户删掉后重启不再复活
        assert c.delete(f"/api/task-types/{sm['id']}", headers=hdr).status_code == 200
    with TestClient(create_app(str(tmp_path))) as c:
        token = c.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
        hdr = {"Authorization": f"Bearer {token}"}
        names = [t["name"] for t in c.get("/api/task-types", headers=hdr).json()]
        assert "自媒体文章" not in names


def test_health_fields_quota_and_last_failure(client, auth):
    agents = client.get("/api/agents", headers=auth).json()
    mock = next(a for a in agents if a["adapter"] == "mock")
    # 无额度数据源：quota=None 不编造；无失败记录：last_failure=None
    assert mock["quota"] is None and mock["last_failure"] is None
    assert "presence_label" in mock and "heartbeat_age_seconds" in mock

    # 写 worker-quota.json 后按成员名匹配
    (client.tmp_path / "worker-quota.json").write_text(json.dumps(
        {"workers": {mock["name"]: {"quota_weekly": 42, "quota_extra": 3}},
         "updated_at": "2026-12-23T00:00:00+08:00"}), encoding="utf-8")
    mock2 = next(a for a in client.get("/api/agents", headers=auth).json()
                 if a["id"] == mock["id"])
    assert mock2["quota"]["quota_weekly"] == 42

    # 造一条 failed 任务 → last_failure 带摘要
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "会失败的活", "body": "x", "ledger_only": True})
    tid = r.json()["id"]
    conn = sqlite3.connect(client.tmp_path / "workbench.db")
    conn.execute("UPDATE tasks SET agent_id=?,status='failed',error=? WHERE id=?",
                 (mock["id"], "上游 403 额度已达上限", tid))
    conn.commit(); conn.close()
    mock3 = next(a for a in client.get("/api/agents", headers=auth).json()
                 if a["id"] == mock["id"])
    assert mock3["last_failure"]["task_id"] == tid
    assert "403" in mock3["last_failure"]["error"]

    # overview 带同一口径的 agents 健康摘要
    ov = client.get("/api/overview", headers=auth).json()
    hit = next(a for a in ov["agents"] if a["id"] == mock["id"])
    assert hit["tier"] == "main" and hit["quota"]["quota_weekly"] == 42
    assert hit["last_failure"]["task_id"] == tid


def test_task_cost_duration_and_usage(client, auth):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "成本账测试", "body": "x", "ledger_only": True})
    tid = r.json()["id"]
    conn = sqlite3.connect(client.tmp_path / "workbench.db")
    conn.execute(
        "UPDATE tasks SET status='done',"
        "created_at='2026-12-23T10:00:00+08:00',"
        "claimed_at='2026-12-23T10:01:00+08:00',"
        "finished_at='2026-12-23T10:03:30+08:00',"
        "artifacts=? WHERE id=?",
        (json.dumps([{"type": "text", "usage": {"total_tokens": 1234}}]), tid))
    conn.commit(); conn.close()

    detail = client.get(f"/api/tasks/{tid}", headers=auth).json()
    assert detail["duration_seconds"] == 150  # 认领→完成
    assert detail["duration_basis"] == "claimed_to_finished"
    assert detail["duration_final"] is True
    assert detail["usage"] == {"total_tokens": 1234}

    ov = client.get("/api/overview", headers=auth).json()
    hit = next(t for t in ov["delivered"] if t["id"] == tid)
    assert hit["duration_seconds"] == 150 and hit["usage"]["total_tokens"] == 1234

    # 无 claimed_at 按创建→完成；无 usage 记录不编造
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "成本账测试2", "body": "x", "ledger_only": True})
    tid2 = r.json()["id"]
    conn = sqlite3.connect(client.tmp_path / "workbench.db")
    conn.execute(
        "UPDATE tasks SET status='done',claimed_at=NULL,"
        "created_at='2026-12-23T10:00:00+08:00',"
        "finished_at='2026-12-23T10:00:45+08:00' WHERE id=?", (tid2,))
    conn.commit(); conn.close()
    d2 = client.get(f"/api/tasks/{tid2}", headers=auth).json()
    assert d2["duration_seconds"] == 45
    assert d2["duration_basis"] == "created_to_finished"
    assert d2["usage"] is None
