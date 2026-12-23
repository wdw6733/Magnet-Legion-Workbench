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


def test_overview_requires_auth_by_default(client, auth):
    assert client.get("/api/overview").status_code == 401
    r = client.get("/api/overview", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert set(body) >= {"in_progress", "decisions", "delivered", "quota", "counts"}


def test_overview_public_env(client, auth, monkeypatch):
    monkeypatch.setenv("LEGION_OVERVIEW_PUBLIC", "1")
    r = client.get("/api/overview")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_ledger_card_lifecycle(client, auth):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "台账测试卡", "body": "聊天里派的活",
        "ledger_only": True})
    assert r.status_code == 200, r.text
    task = r.json()
    assert task["status"] == "queued"  # 只记账不派发
    tid = task["id"]

    ov = client.get("/api/overview", headers=auth).json()
    assert any(t["id"] == tid for t in ov["in_progress"])

    r = client.post(f"/api/tasks/{tid}/progress", headers=auth,
                    json={"stage": "started", "log": "开工"})
    assert r.json()["status"] == "running"

    r = client.post(f"/api/tasks/{tid}/complete", headers=auth,
                    json={"result": "做完了", "artifact_urls": []})
    assert r.json()["status"] == "done"

    ov = client.get("/api/overview", headers=auth).json()
    assert any(t["id"] == tid for t in ov["delivered"])
    assert not any(t["id"] == tid for t in ov["in_progress"])


def test_ledger_redline_still_needs_approval(client, auth):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "删除数据测试", "ledger_only": True})
    assert r.json()["status"] == "pending_approval"
    ov = client.get("/api/overview", headers=auth).json()
    assert any(t["title"] == "删除数据测试" and t["kind"] == "redline"
               for t in ov["decisions"])


def test_service_token(client, auth, monkeypatch):
    monkeypatch.setenv("LEGION_SERVICE_TOKEN", "test-service-token")
    hdr = {"Authorization": "Bearer test-service-token"}
    assert client.get("/api/overview", headers=hdr).status_code == 200
    assert client.get("/api/tasks", headers=hdr).status_code == 200
    bad = {"Authorization": "Bearer wrong"}
    assert client.get("/api/overview", headers=bad).status_code == 401


def test_overview_delivered_all_summaries_for_pagination(client, auth):
    """分页要翻到全部已交付：overview 回全部摘要（无正文），详情单独取。"""
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    ids = []
    for i in range(23):
        r = client.post("/api/tasks", headers=auth, json={
            "channel_id": cid, "title": f"分页测试{i}", "body": "需求正文",
            "ledger_only": True})
        tid = r.json()["id"]
        client.post(f"/api/tasks/{tid}/complete", headers=auth,
                    json={"result": f"结果{i}", "artifact_urls": []})
        ids.append(tid)
    ov = client.get("/api/overview", headers=auth).json()
    assert ov["counts"]["delivered"] == 23
    assert len(ov["delivered"]) == 23  # 不再截断到 20
    first = ov["delivered"][0]
    assert first["result"] is None and first["body"] is None
    assert first["has_detail"] is True
    detail = client.get(f"/api/tasks/{first['id']}", headers=auth).json()
    assert detail["body"] == "需求正文"
    assert detail["result"].startswith("结果")
