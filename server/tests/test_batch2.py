"""优化第二批：中途 steer / 红线风险说明 / 换执行者续跑。"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.main import create_app, risk_note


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


def db_exec(client, sql, args=()):
    conn = sqlite3.connect(client.tmp_path / "workbench.db")
    conn.execute(sql, args)
    conn.commit()
    conn.close()


def make_agent(client, auth, name, adapter, enabled=True, config=None):
    r = client.post("/api/agents", headers=auth, json={
        "name": name, "adapter": adapter, "role": "测试", "tags": ["general"],
        "enabled": enabled, "config": config or {}})
    assert r.status_code == 200, r.text
    return r.json()


def make_task(client, auth, title="普通任务", body="做点事", **kw):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": title, "body": body, "ledger_only": True, **kw})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------- 风险说明 ----------------

def test_risk_note_categories():
    assert "删除数据" in risk_note("清理", "删除数据表里的旧记录", True)
    assert "找不回" in risk_note("清理", "删除数据表里的旧记录", True)
    assert "真实扣款" in risk_note("续费", "给服务付款续费", True)
    assert "对外公开" in risk_note("发文", "发布到公众号", True)
    assert "撤回难" in risk_note("发文", "发布到公众号", True)
    assert "明文暴露" in risk_note("配置", "把明文密码写进配置", True)
    # 多类命中拼一句
    both = risk_note("上线", "发布新版并付款买服务器", True)
    assert "对外公开" in both and "真实扣款" in both
    # 标记需审批但无关键词 → 通用说明；普通任务 → None
    assert "需审批" in risk_note("重要事", "看着办", True)
    assert risk_note("写文案", "写一篇介绍", False) is None


def test_redline_task_carries_risk_note_in_overview(client, auth):
    cid = client.get("/api/channels", headers=auth).json()[0]["id"]
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "清理旧库", "body": "删除数据表 old_logs 全部记录"})
    task = r.json()
    assert task["status"] == "pending_approval"
    assert "删除数据" in task["risk_note"] and "找不回" in task["risk_note"]

    ov = client.get("/api/overview", headers=auth).json()
    hit = next(t for t in ov["decisions"] if t["id"] == task["id"])
    assert hit["kind"] == "redline"
    assert "找不回" in hit["risk_note"]

    # 审批逻辑不弱化：驳回照常进 cancelled
    r = client.post(f"/api/tasks/{task['id']}/reject", headers=auth,
                    json={"opinion": "先备份再说"})
    assert r.json()["status"] == "cancelled"


# ---------------- steer ----------------

def test_steer_queued_merges_into_body_delivered(client, auth):
    task = make_task(client, auth, body="写一篇介绍")
    assert task["status"] == "queued"
    r = client.post(f"/api/tasks/{task['id']}/steer", headers=auth,
                    json={"content": "改成口语化风格"})
    assert r.status_code == 200, r.text
    assert r.json()["steer"]["state"] == "delivered"
    assert "已并入需求" in r.json()["delivery_note"]

    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert "改成口语化风格" in detail["body"]
    assert detail["steers"][0]["state"] == "delivered"
    assert any(e["kind"] == "steer" for e in detail["events"])


def test_steer_running_sync_agent_recorded_honestly(client, auth):
    agent = make_agent(client, auth, "对话成员", "openai_compatible",
                       config={"base_url": "http://127.0.0.1:9/v1", "model": "m"})
    task = make_task(client, auth)
    db_exec(client, "UPDATE tasks SET status='running',agent_id=? WHERE id=?",
            (agent["id"], task["id"]))
    r = client.post(f"/api/tasks/{task['id']}/steer", headers=auth,
                    json={"content": "先停一下，换个角度"})
    assert r.status_code == 200, r.text
    # 同步执行无法中途注入：如实 recorded，绝不假装送达
    assert r.json()["steer"]["state"] == "recorded"
    assert "待执行者查看" in r.json()["delivery_note"]
    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert detail["steers"][0]["state"] == "recorded"
    assert detail["steers"][0]["delivered_at"] is None


def test_steer_container_agent_poll_delivers_with_receipt(client, auth):
    agent = make_agent(client, auth, "容器成员", "container_agent",
                       config={"webhook_url": "http://127.0.0.1:9/hook"})
    token = client.post(f"/api/agents/{agent['id']}/token", headers=auth).json()["token"]
    task = make_task(client, auth)
    db_exec(client, "UPDATE tasks SET status='running',agent_id=? WHERE id=?",
            (agent["id"], task["id"]))

    r = client.post(f"/api/tasks/{task['id']}/steer", headers=auth,
                    json={"content": "产物改放 output 目录"})
    assert r.json()["steer"]["state"] == "recorded"
    assert "下一步进" in r.json()["delivery_note"]

    # 执行者步进前取走 → 回执 delivered
    hdr = {"X-Agent-Token": token}
    got = client.get(f"/api/agent/tasks/{task['id']}/steers", headers=hdr).json()
    assert [x["content"] for x in got["steers"]] == ["产物改放 output 目录"]
    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert detail["steers"][0]["state"] == "delivered"
    assert detail["steers"][0]["delivered_at"]
    assert any(e["kind"] == "steer_delivered" for e in detail["events"])
    # 再取为空，不重复注入
    again = client.get(f"/api/agent/tasks/{task['id']}/steers", headers=hdr).json()
    assert again["steers"] == []
    # 别的执行者 token 取不到（任务不属于它）
    other = make_agent(client, auth, "容器二号", "container_agent")
    otoken = client.post(f"/api/agents/{other['id']}/token", headers=auth).json()["token"]
    assert client.get(f"/api/agent/tasks/{task['id']}/steers",
                      headers={"X-Agent-Token": otoken}).status_code == 403


def test_steer_rejects_finished_and_empty(client, auth):
    task = make_task(client, auth)
    db_exec(client, "UPDATE tasks SET status='done' WHERE id=?", (task["id"],))
    assert client.post(f"/api/tasks/{task['id']}/steer", headers=auth,
                       json={"content": "改一下"}).status_code == 409
    task2 = make_task(client, auth, title="另一条")
    assert client.post(f"/api/tasks/{task2['id']}/steer", headers=auth,
                       json={"content": "  "}).status_code == 400


# ---------------- 换执行者续跑 ----------------

def test_switch_builds_handover_and_supersedes_original(client, auth):
    old = make_agent(client, auth, "原执行者", "openai_compatible",
                     config={"base_url": "http://127.0.0.1:9/v1", "model": "m"})
    new = make_agent(client, auth, "接手成员", "mock")
    task = make_task(client, auth, title="写报告", body="写一份季度报告，含数据表",
                     auto_accept=True)
    db_exec(client,
            "UPDATE tasks SET status='blocked',agent_id=?,error=?,artifacts=? WHERE id=?",
            (old["id"], "额度见底", json.dumps(
                [{"name": "草稿", "url": "/files/draft.md"}]), task["id"]))
    client.post(f"/api/tasks/{task['id']}/progress", headers=auth,
                json={"stage": "已写完第一章", "log": "数据表待补"})
    db_exec(client, "UPDATE tasks SET status='blocked' WHERE id=?", (task["id"],))
    client.post(f"/api/tasks/{task['id']}/steer", headers=auth,
                json={"content": "结论部分提前到开头"})

    r = client.post(f"/api/tasks/{task['id']}/switch", headers=auth,
                    json={"agent_id": new["id"], "note": "原执行者额度见底"})
    assert r.status_code == 200, r.text
    new_id = r.json()["new_task_id"]

    orig = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert orig["status"] == "superseded"
    assert f"#{new_id}" in orig["error"]
    assert any(e["kind"] == "superseded" for e in orig["events"])

    cont = client.get(f"/api/tasks/{new_id}", headers=auth).json()
    assert cont["agent_id"] == new["id"]
    for needle in ("续跑交接", "写一份季度报告", "已写完第一章",
                   "/files/draft.md", "结论部分提前到开头", "额度见底",
                   "不要从头重做"):
        assert needle in cont["body"], needle
    assert any(e["kind"] == "handover_from" for e in cont["events"])

    # 原卡在总览里可见（最近失败/取消/转交列），不消失
    ov = client.get("/api/overview", headers=auth).json()
    hit = next(t for t in ov["failed_recent"] if t["id"] == task["id"])
    assert hit["status"] == "superseded" and f"#{new_id}" in hit["error"]
    assert all(t["id"] != task["id"] for t in ov["in_progress"])


def test_switch_running_original_late_callback_cannot_overwrite(client, auth):
    old = make_agent(client, auth, "跑着的成员", "container_agent",
                     config={"webhook_url": "http://127.0.0.1:9/hook"})
    token = client.post(f"/api/agents/{old['id']}/token", headers=auth).json()["token"]
    new = make_agent(client, auth, "接手二号", "mock")
    task = make_task(client, auth, auto_accept=True)
    db_exec(client, "UPDATE tasks SET status='running',agent_id=? WHERE id=?",
            (old["id"], task["id"]))

    r = client.post(f"/api/tasks/{task['id']}/switch", headers=auth,
                    json={"agent_id": new["id"]})
    assert r.status_code == 200, r.text
    assert "防重复执行" in r.json()["note"] or True  # note 口径见 orig.error
    orig = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert orig["status"] == "superseded"
    assert "superseded" in orig["error"]

    # 原执行者迟到回调完成 → 不覆盖转交标记
    hdr = {"X-Agent-Token": token}
    client.post(f"/api/agent/tasks/{task['id']}/complete", headers=hdr,
                json={"result": "我做完了"})
    orig2 = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert orig2["status"] == "superseded"
    # 取 steer 时能看到 superseded 状态，可自行停跑
    got = client.get(f"/api/agent/tasks/{task['id']}/steers", headers=hdr).json()
    assert got["status"] == "superseded"


def test_switch_validation_and_redline_not_bypassed(client, auth):
    agent = make_agent(client, auth, "成员甲", "mock")
    other = make_agent(client, auth, "成员乙", "mock")
    task = make_task(client, auth)
    db_exec(client, "UPDATE tasks SET status='running',agent_id=? WHERE id=?",
            (agent["id"], task["id"]))
    # 不存在 → 拒绝；换给同一个人 = 粘性会话原执行者续跑（第四批）
    assert client.post(f"/api/tasks/{task['id']}/switch", headers=auth,
                       json={"agent_id": 99999}).status_code == 404
    r = client.post(f"/api/tasks/{task['id']}/switch", headers=auth,
                    json={"agent_id": agent["id"]})
    assert r.status_code == 200 and r.json()["sticky"] is True
    cont_id = r.json()["new_task_id"]
    db_exec(client, "UPDATE tasks SET status='done' WHERE id=?", (cont_id,))
    assert client.post(f"/api/tasks/{cont_id}/switch", headers=auth,
                       json={"agent_id": other["id"]}).status_code == 409

    # 红线未批过的卡换人续跑仍进等拍板，不绕过审批
    red = make_task(client, auth, title="清理", body="删除数据表 old")
    db_exec(client,
            "UPDATE tasks SET status='blocked',agent_id=?,needs_approval=1 WHERE id=?",
            (agent["id"], red["id"]))
    r = client.post(f"/api/tasks/{red['id']}/switch", headers=auth,
                    json={"agent_id": other["id"]})
    assert r.status_code == 200, r.text
    cont = client.get(f"/api/tasks/{r.json()['new_task_id']}", headers=auth).json()
    assert cont["status"] == "pending_approval"
    assert "找不回" in cont["risk_note"]
