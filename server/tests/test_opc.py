"""OPC 第1批：幕僚长拆解 + 公司记忆。"""
import pytest
from fastapi.testclient import TestClient

from app.main import create_app, parse_plan_text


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


def test_memories_crud_and_search(client, auth):
    cid = first_channel(client, auth)
    assert client.get("/api/memories").status_code == 401
    m1 = client.post("/api/memories", headers=auth, json={
        "title": "定价规矩", "content": "补丁包优先于全量包", "channel_id": cid}).json()
    assert m1["id"] and m1["channel_id"] == cid and m1["source_task_id"] is None
    m2 = client.post("/api/memories", headers=auth, json={
        "title": "全局经验", "content": "先备份再改配置"}).json()
    assert m2["channel_id"] is None
    assert [m["id"] for m in client.get(
        f"/api/memories?channel_id={cid}", headers=auth).json()] == [m1["id"]]
    assert [m["id"] for m in client.get(
        "/api/memories", headers=auth, params={"q": "备份"}).json()] == [m2["id"]]
    assert len(client.get("/api/memories", headers=auth).json()) == 2
    assert client.post("/api/memories", headers=auth,
                       json={"title": "  "}).status_code == 400
    assert client.post("/api/memories", headers=auth, json={
        "title": "x", "channel_id": 99999}).status_code == 404
    assert client.delete(f"/api/memories/{m1['id']}", headers=auth).status_code == 200
    assert client.delete(f"/api/memories/{m1['id']}", headers=auth).status_code == 404
    assert [m["id"] for m in client.get("/api/memories", headers=auth).json()] == [m2["id"]]


def test_task_done_auto_memory_dedup(client, auth):
    cid = first_channel(client, auth)
    task = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "沉淀测试任务", "body": "做点事",
        "assign_mode": "auto"}).json()
    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert detail["status"] == "review"
    mems = client.get(f"/api/memories?channel_id={cid}", headers=auth).json()
    assert len(mems) == 1
    assert mems[0]["title"] == "沉淀测试任务"
    assert mems[0]["source_task_id"] == task["id"]
    assert "Mock" in mems[0]["content"] and len(mems[0]["content"]) <= 1000
    r = client.post(f"/api/tasks/{task['id']}/review", headers=auth,
                    json={"action": "accept", "opinion": "好"})
    assert r.json()["status"] == "done"
    mems = client.get(f"/api/memories?channel_id={cid}", headers=auth).json()
    assert len(mems) == 1 and mems[0]["source_task_id"] == task["id"]


def test_private_memory_in_config_public(client, auth):
    a = client.post("/api/agents", headers=auth, json={
        "name": "记忆成员", "adapter": "openai_compatible", "tags": ["text"],
        "config": {"base_url": "http://127.0.0.1:9/v1", "model": "m1",
                   "api_key": "sk-not-leak", "memory": "我负责文案，偏好简洁。"}}).json()
    assert a["config_public"]["memory"] == "我负责文案，偏好简洁。"
    assert "sk-not-leak" not in str(a)


def test_parse_plan_json_and_fenced():
    items = parse_plan_text(
        '[{"title":"调研","body":"看竞品","assignee_hint":"甲","acceptance":"出报告"},'
        '{"title":"落地","body":"写代码"}]')
    assert [i["title"] for i in items] == ["调研", "落地"]
    assert items[0]["assignee_hint"] == "甲" and items[0]["acceptance"] == "出报告"
    fenced = parse_plan_text('好的：\n```json\n{"items":[{"name":"一","description":"d"}]}\n```')
    assert fenced[0]["title"] == "一" and fenced[0]["body"] == "d"


def test_parse_plan_line_fallback():
    items = parse_plan_text("拆解如下\n1. 调研现状：摸清家底\n- 制定方案\n* [ ] 上线验证")
    titles = [i["title"] for i in items]
    assert "调研现状" in titles and "制定方案" in titles and "上线验证" in titles
    assert next(i for i in items if i["title"] == "调研现状")["body"] == "摸清家底"
    assert parse_plan_text("") == []


def test_plan_rejects_non_dialog_agent(client, auth):
    cid = first_channel(client, auth)
    mock = mock_agent(client, auth)
    r = client.post("/api/plan", headers=auth, json={
        "goal": "做个新产品", "channel_id": cid, "agent_id": mock["id"]})
    assert r.status_code == 400
    assert "换一个对话成员" in r.json()["detail"]
    assert client.post("/api/plan", headers=auth,
                       json={"goal": " "}).status_code == 400
    assert client.post("/api/plan", json={"goal": "x"}).status_code == 401


def test_plan_confirm_creates_tasks(client, auth):
    cid = first_channel(client, auth)
    mock = mock_agent(client, auth)
    r = client.post("/api/plan/confirm", headers=auth, json={
        "channel_id": cid, "goal": "上线新功能",
        "items": [
            {"title": "子任务甲", "body": "做甲", "acceptance": "甲可核查",
             "agent_id": mock["id"]},
            {"title": "子任务乙", "body": "做乙", "acceptance": "乙可核查"},
            {"title": "  ", "body": "空标题应被过滤"},
        ]})
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 2
    tasks = {t["title"]: t for t in client.get("/api/tasks", headers=auth).json()}
    assert tasks["子任务甲"]["agent_id"] == mock["id"]
    assert tasks["子任务甲"]["assign_mode"] == "mention"
    assert "【验收标准】\n甲可核查" in tasks["子任务甲"]["body"]
    assert "【所属目标】\n上线新功能" in tasks["子任务甲"]["body"]
    assert client.post("/api/plan/confirm", headers=auth, json={
        "channel_id": cid, "items": []}).status_code == 400
