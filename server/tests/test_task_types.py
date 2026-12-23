import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("LEGION_OVERVIEW_PUBLIC", raising=False)
    monkeypatch.delenv("LEGION_SERVICE_TOKEN", raising=False)
    with TestClient(create_app(str(tmp_path))) as c:
        yield c


@pytest.fixture()
def auth(client):
    assert client.post("/api/auth/setup", json={"password": "leader-pass"}).status_code == 200
    token = client.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_seed_types_generic_no_default_agent(client, auth):
    types = client.get("/api/task-types", headers=auth).json()
    names = [t["name"] for t in types]
    assert names == ["视频", "文章文字", "自媒体文章", "代码开发", "服务器维护", "资金", "其他"]
    assert all(t["default_agent_id"] is None for t in types)
    assert all(t["icon"] for t in types)


def test_task_types_require_auth_by_default(client):
    assert client.get("/api/task-types").status_code == 401
    assert client.get("/api/agents").status_code == 401
    assert client.post("/api/tasks", json={"title": "x"}).status_code == 401


def test_type_crud_and_default_agent(client, auth):
    agents = client.get("/api/agents", headers=auth).json()
    mock = next(a for a in agents if a["adapter"] == "mock")
    r = client.post("/api/task-types", headers=auth, json={
        "name": "短视频脚本", "icon": "🎞️", "default_agent_id": mock["id"]})
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["default_agent_id"] == mock["id"]
    assert t["default_agent_name"] == mock["name"]

    r = client.patch(f"/api/task-types/{t['id']}", headers=auth,
                     json={"default_agent_id": 0})
    assert r.json()["default_agent_id"] is None

    r = client.patch(f"/api/task-types/{t['id']}", headers=auth,
                     json={"default_agent_id": 99999})
    assert r.status_code == 400

    assert client.delete(f"/api/task-types/{t['id']}", headers=auth).status_code == 200
    assert all(x["id"] != t["id"]
               for x in client.get("/api/task-types", headers=auth).json())


def test_brick_dispatch_uses_type_default_and_executes(client, auth):
    agents = client.get("/api/agents", headers=auth).json()
    mock = next(a for a in agents if a["adapter"] == "mock")
    types = client.get("/api/task-types", headers=auth).json()
    dev = next(t for t in types if t["name"] == "代码开发")
    client.patch(f"/api/task-types/{dev['id']}", headers=auth,
                 json={"default_agent_id": mock["id"]})

    # 不传 channel_id/agent_id：类型带出默认执行者，真派发（mock 立即完成）
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": dev["id"], "title": "积木测试", "body": "只回复：积木派单测试通过",
        "auto_accept": True})
    assert r.status_code == 200, r.text
    task = r.json()
    assert task["type_id"] == dev["id"]
    assert task["type_name"] == "代码开发"
    assert task["agent_id"] == mock["id"]
    assert task["status"] in ("claimed", "running", "done", "review")

    ov = client.get("/api/overview", headers=auth).json()
    pool = ov["in_progress"] + ov["delivered"] + ov["decisions"]
    hit = next(t for t in pool if t["id"] == task["id"])
    assert hit["type_name"] == "代码开发"


def test_brick_manual_agent_overrides_default(client, auth):
    agents = client.get("/api/agents", headers=auth).json()
    mock = next(a for a in agents if a["adapter"] == "mock")
    types = client.get("/api/task-types", headers=auth).json()
    video = next(t for t in types if t["name"] == "视频")
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": video["id"], "title": "手工改选", "body": "做个短片",
        "assign_mode": "mention", "agent_id": mock["id"], "auto_accept": True})
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == mock["id"]


def test_public_lan_mode_brick_flow(client, auth, monkeypatch):
    monkeypatch.setenv("LEGION_OVERVIEW_PUBLIC", "1")
    # 免登录读类型/成员（成员瘦身，无配置回显）
    types = client.get("/api/task-types").json()
    assert len(types) == 7
    agents = client.get("/api/agents").json()
    assert agents and all("config_public" not in a for a in agents)
    mock = next(a for a in agents if a["adapter"] == "mock")

    # 免登录配默认分工 + 建任务真派发
    dev = next(t for t in types if t["name"] == "代码开发")
    assert client.patch(f"/api/task-types/{dev['id']}",
                        json={"default_agent_id": mock["id"]}).status_code == 200
    r = client.post("/api/tasks", json={
        "type_id": dev["id"], "title": "内网免登录积木", "body": "只回复 OK",
        "auto_accept": True})
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == mock["id"]

    # 红线仍进待审批，免登录可在总览看到并拍板
    r = client.post("/api/tasks", json={
        "type_id": dev["id"], "title": "删除数据并发布", "body": "危险操作"})
    assert r.json()["status"] == "pending_approval"
    ov = client.get("/api/overview").json()
    assert any(t["id"] == r.json()["id"] and t["kind"] == "redline"
               for t in ov["decisions"])
    assert client.post(f"/api/tasks/{r.json()['id']}/reject",
                       json={"opinion": "不做"}).status_code == 200
