"""OPC 第3批：经营看板（账本）+ 对外通知（webhook）。"""
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.main import (build_notify_payload, compute_business_summary,
                      create_app, mask_webhook_url, normalize_notify_settings)

TZ = ZoneInfo("Asia/Shanghai")
THIS_MONTH = datetime.now(TZ).strftime("%Y-%m")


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


# ---------------- 纯函数：经营汇总 ----------------

def test_compute_business_summary():
    channels = [{"id": 1, "name": "甲线", "icon": "💬"},
                {"id": 2, "name": "乙线", "icon": "🎬"}]
    tasks = [
        {"channel_id": 1, "status": "queued"},
        {"channel_id": 1, "status": "pending_approval"},
        {"channel_id": 1, "status": "running"},
        {"channel_id": 1, "status": "review"},
        {"channel_id": 1, "status": "done"},
        {"channel_id": 1, "status": "blocked"},
        {"channel_id": 1, "status": "failed"},
        {"channel_id": 2, "status": "done"},
        {"channel_id": 99, "status": "done"},
    ]
    ledger = [
        {"channel_id": 1, "kind": "income", "amount": 1000, "entry_date": "2026-12-03"},
        {"channel_id": 1, "kind": "cost", "amount": 250.5, "entry_date": "2026-12-04"},
        {"channel_id": 2, "kind": "income", "amount": 500, "entry_date": "2026-12-05"},
        {"channel_id": None, "kind": "cost", "amount": 99, "entry_date": "2026-12-06"},
        {"channel_id": 1, "kind": "income", "amount": 7777, "entry_date": "2026-11-30"},
    ]
    out = compute_business_summary(channels, tasks, ledger, "2026-12")
    assert out["month"] == "2026-12"
    assert (out["income"], out["cost"], out["net"]) == (1500, 349.5, 1150.5)
    a, b = out["channels"]
    assert (a["income"], a["cost"], a["net"]) == (1000, 250.5, 749.5)
    assert a["tasks"] == {"todo": 2, "doing": 2, "done": 1, "blocked": 1}
    assert (b["income"], b["net"]) == (500, 500)
    assert b["tasks"] == {"todo": 0, "doing": 0, "done": 1, "blocked": 0}
    assert out["unassigned"] == {"income": 0.0, "cost": 99, "net": -99}


# ---------------- 纯函数：通知 payload / 设置归一 / 脱敏 ----------------

def test_build_notify_payload_formats():
    assert build_notify_payload("feishu", "done", "标题", "正文") == {
        "msg_type": "text", "content": {"text": "标题\n正文"}}
    assert build_notify_payload("wecom", "blocked", "标题", "正文") == {
        "msgtype": "text", "text": {"content": "标题\n正文"}}
    assert build_notify_payload("generic", "pending_approval", "标题", "正文") == {
        "event": "pending_approval", "title": "标题", "text": "正文"}
    # 无正文时飞书/企微只发标题，不带空行
    assert build_notify_payload("feishu", "done", "标题", "")["content"]["text"] == "标题"


def test_normalize_notify_settings_and_mask():
    cfg = normalize_notify_settings({"webhook_url": " https://example.com/hook/secret ",
                                     "format": "FEISHU", "events": ["done"]})
    assert cfg == {"webhook_url": "https://example.com/hook/secret",
                   "format": "feishu",
                   "events": {"done": True, "blocked": False,
                              "pending_approval": False}}
    cfg2 = normalize_notify_settings({"format": "bogus"})
    assert cfg2["format"] == "generic"
    assert all(cfg2["events"].values())  # 默认三事件全开
    assert mask_webhook_url("https://example.com/hook/secret?k=1") == "https://example.com/***"
    assert "secret" not in mask_webhook_url("https://example.com/hook/secret")
    assert mask_webhook_url("") == ""


# ---------------- API：账本 CRUD + 汇总 ----------------

def test_ledger_crud_and_summary(client, auth):
    assert client.get("/api/ledger").status_code == 401
    assert client.get("/api/business/summary").status_code == 401
    cid = first_channel(client, auth)
    day = f"{THIS_MONTH}-05"
    r = client.post("/api/ledger", headers=auth, json={
        "channel_id": cid, "kind": "income", "amount": 1200,
        "note": "佣金", "entry_date": day})
    assert r.status_code == 200, r.text
    entry = r.json()
    assert entry["channel_name"] and entry["amount"] == 1200
    client.post("/api/ledger", headers=auth, json={
        "kind": "cost", "amount": 300, "note": "服务器", "entry_date": day})
    # 上月条目不进本月汇总
    client.post("/api/ledger", headers=auth, json={
        "channel_id": cid, "kind": "income", "amount": 9999,
        "entry_date": "2020-01-15"})
    # 校验
    assert client.post("/api/ledger", headers=auth, json={
        "kind": "bogus", "amount": 1}).status_code == 400
    assert client.post("/api/ledger", headers=auth, json={
        "kind": "income", "amount": 0}).status_code == 400
    assert client.post("/api/ledger", headers=auth, json={
        "kind": "income", "amount": 1, "entry_date": "2026-13-40"}).status_code == 400
    assert client.post("/api/ledger", headers=auth, json={
        "channel_id": 99999, "kind": "income", "amount": 1}).status_code == 404

    rows = client.get(f"/api/ledger?month={THIS_MONTH}", headers=auth).json()
    assert len(rows) == 2
    summary = client.get("/api/business/summary", headers=auth).json()
    assert summary["month"] == THIS_MONTH
    assert (summary["income"], summary["cost"], summary["net"]) == (1200, 300, 900)
    ch = next(c for c in summary["channels"] if c["channel_id"] == cid)
    assert (ch["income"], ch["cost"], ch["net"]) == (1200, 0, 1200)
    assert set(ch["tasks"]) == {"todo", "doing", "done", "blocked"}
    assert summary["unassigned"]["cost"] == 300
    assert client.get("/api/business/summary?month=2026-13",
                      headers=auth).status_code == 400

    # 改 + 删
    patched = client.patch(f"/api/ledger/{entry['id']}", headers=auth,
                           json={"amount": 1500, "note": "佣金修正"}).json()
    assert patched["amount"] == 1500 and patched["note"] == "佣金修正"
    assert client.delete(f"/api/ledger/{entry['id']}", headers=auth).status_code == 200
    assert client.delete(f"/api/ledger/{entry['id']}", headers=auth).status_code == 404
    after = client.get("/api/business/summary", headers=auth).json()
    assert after["income"] == 0 and after["net"] == -300


# ---------------- API：通知设置存取 + 测试发送 ----------------

def test_notify_settings_roundtrip_masked(client, auth, monkeypatch):
    assert client.get("/api/settings/notify").status_code == 401
    assert client.put("/api/settings/notify", json={}).status_code == 401
    cfg = client.get("/api/settings/notify", headers=auth).json()
    assert cfg["configured"] is False and cfg["webhook_url_masked"] == ""
    assert client.post("/api/settings/notify/test", headers=auth).status_code == 400

    saved = client.put("/api/settings/notify", headers=auth, json={
        "webhook_url": "https://example.com/hook/topsecret",
        "format": "feishu",
        "events": {"done": True, "blocked": False, "pending_approval": True}}).json()
    assert saved["configured"] is True
    assert saved["webhook_url_masked"] == "https://example.com/***"
    assert "topsecret" not in str(saved)  # URL 不回显全量
    assert saved["format"] == "feishu" and saved["events"]["blocked"] is False

    # 省略 webhook_url 只改格式/事件，已配置地址保留
    saved2 = client.put("/api/settings/notify", headers=auth, json={
        "format": "wecom", "events": ["done", "blocked", "pending_approval"]}).json()
    assert saved2["configured"] is True and saved2["format"] == "wecom"
    assert all(saved2["events"].values())
    assert client.put("/api/settings/notify", headers=auth, json={
        "format": "bogus"}).status_code == 400
    assert client.put("/api/settings/notify", headers=auth, json={
        "webhook_url": "ftp://example.com/x"}).status_code == 400

    sent = []
    monkeypatch.setattr(main, "post_webhook",
                        lambda url, payload: sent.append((url, payload)) or 200)
    r = client.post("/api/settings/notify/test", headers=auth)
    assert r.status_code == 200 and r.json()["ok"] is True
    url, payload = sent[0]
    assert url == "https://example.com/hook/topsecret"
    assert payload["msgtype"] == "text" and "测试" in payload["text"]["content"]

    # 发送失败报 502，不带 URL
    def boom(url, payload):
        raise ConnectionError("down")
    monkeypatch.setattr(main, "post_webhook", boom)
    r = client.post("/api/settings/notify/test", headers=auth)
    assert r.status_code == 502 and "topsecret" not in r.text

    # 空串清除
    cleared = client.put("/api/settings/notify", headers=auth,
                         json={"webhook_url": ""}).json()
    assert cleared["configured"] is False


def test_task_status_pushes_notify(client, auth, monkeypatch):
    sent = []
    monkeypatch.setattr(main, "post_webhook",
                        lambda url, payload: sent.append((url, payload)) or 200)
    client.put("/api/settings/notify", headers=auth, json={
        "webhook_url": "https://example.com/hook/x", "format": "generic",
        "events": {"done": True, "blocked": True, "pending_approval": True}})
    cid = first_channel(client, auth)
    mock = mock_agent(client, auth)

    def wait_sent(n):
        deadline = time.time() + 5
        while time.time() < deadline and len(sent) < n:
            time.sleep(0.05)
        return len(sent)

    # done：mock + auto_accept 直接完成
    t = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "通知完成任务", "body": "x",
        "assign_mode": "mention", "agent_id": mock["id"], "auto_accept": True})
    assert t.status_code == 200, t.text
    assert wait_sent(1) >= 1
    done_payloads = [p for _, p in sent if p.get("event") == "done"]
    assert done_payloads and "通知完成任务" in done_payloads[0]["title"]

    # pending_approval：命中红线建卡即推
    sent.clear()
    t2 = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "对外发布公告", "body": "发布到公众号",
        "assign_mode": "auto"})
    assert t2.json()["status"] == "pending_approval"
    assert wait_sent(1) >= 1
    assert any(p.get("event") == "pending_approval" for _, p in sent)

    # 事件未勾选不推：关掉 done 后再完成一条
    client.put("/api/settings/notify", headers=auth, json={
        "events": {"done": False, "blocked": True, "pending_approval": True}})
    sent.clear()
    client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "静默完成任务", "body": "x",
        "assign_mode": "mention", "agent_id": mock["id"], "auto_accept": True})
    time.sleep(0.6)
    assert not [p for _, p in sent if p.get("event") == "done"]
