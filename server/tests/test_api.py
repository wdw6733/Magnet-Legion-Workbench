import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(str(tmp_path))) as c:
        yield c


@pytest.fixture()
def auth(client):
    assert client.get("/api/auth/status").json() == {"setup_done": False}
    assert client.post("/api/auth/setup", json={"password": "leader-pass"}).status_code == 200
    token = client.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def channel_id(client, auth, name):
    for ch in client.get("/api/channels", headers=auth).json():
        if ch["name"] == name:
            return ch["id"]
    r = client.post("/api/channels", headers=auth, json={"name": name, "icon": "💬", "default_tags": []})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def agent_by_name(client, auth, name):
    for a in client.get("/api/agents", headers=auth).json():
        if a["name"] == name:
            return a
    raise AssertionError(name)


def test_auth_flow(client, auth):
    assert client.get("/api/auth/status").json() == {"setup_done": True}
    assert client.post("/api/auth/setup", json={"password": "again-pass"}).status_code == 409
    assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
    assert client.get("/api/channels").status_code == 401
    assert client.get("/api/health").json()["ok"] is True


def test_seed_channels_and_agents(client, auth):
    channels = client.get("/api/channels", headers=auth).json()
    # 频道由使用者自定义，空库只种子一个总指挥频道
    assert [c["name"] for c in channels] == ["总指挥"]

    agents = client.get("/api/agents", headers=auth).json()
    names = {a["name"] for a in agents}
    # 默认只有通用示例模板，不预置任何个人账号/服务
    assert names == {"API智能体示例", "中转站工人示例", "PC桥账号示例",
                     "Webhook服务示例", "Mock示例智能体"}
    mock = agent_by_name(client, auth, "Mock示例智能体")
    assert mock["enabled"] is True
    assert all(a["enabled"] is False for a in agents if a["name"] != "Mock示例智能体")
    # config_public 不回显密钥值
    magpie = agent_by_name(client, auth, "API智能体示例")
    r = client.patch(f"/api/agents/{magpie['id']}", headers=auth,
                     json={"config": {"api_key": "should-not-leak", "secret_ref": "API_GATEWAY_KEY"}})
    assert "should-not-leak" not in r.text
    assert r.json()["config_public"]["secret_ref"] == "API_GATEWAY_KEY"


def test_mock_auto_claim_to_review_and_accept(client, auth):
    cid = channel_id(client, auth, "视频创作")
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "做一条山海经短视频脚本", "body": "梼杌主题",
        "assign_mode": "auto"})
    assert r.status_code == 200
    task = r.json()
    assert task["agent_name"] == "Mock示例智能体"
    # BackgroundTasks 在 TestClient 中同步跑完 mock（延时 1s）
    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert detail["status"] == "review"
    assert "Mock" in detail["result"]
    feed = client.get(f"/api/channels/{cid}/feed", headers=auth).json()
    kinds = [i["kind"] for i in feed]
    assert "task" in kinds and "message" in kinds
    assert any("接单" in i.get("body", "") for i in feed if i["kind"] == "message")
    r = client.post(f"/api/tasks/{task['id']}/review", headers=auth,
                    json={"action": "accept", "opinion": "不错"})
    assert r.json()["status"] == "done"
    stats = client.get("/api/stats", headers=auth).json()
    assert stats["today_done"] == 1


def test_mention_assign_and_agent_callback(client, auth):
    # 新建一个 webhook 智能体（禁用 -> mention 挂起排队，但已指派，可回调）
    r = client.post("/api/agents", headers=auth, json={
        "name": "测试服务", "adapter": "webhook_service", "role": "测试",
        "tags": ["ops"], "enabled": False, "config": {"webhook_url": "", "secret_ref": ""}})
    agent = r.json()
    token = client.post(f"/api/agents/{agent['id']}/token", headers=auth).json()["token"]
    cid = channel_id(client, auth, "服务器运维")
    task = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "检查容器健康", "body": "看一眼",
        "assign_mode": "mention", "agent_id": agent["id"]}).json()
    assert task["agent_id"] == agent["id"]
    assert task["status"] == "queued"  # 未启用挂起

    hdr = {"X-Agent-Token": token}
    assert client.post(f"/api/agent/tasks/{task['id']}/heartbeat",
                       json={"stage": "started"}, headers=hdr).status_code == 200
    assert client.post(f"/api/agent/tasks/{task['id']}/progress",
                       json={"stage": "checking", "log": "容器 healthy"}, headers=hdr).status_code == 200
    r = client.post(f"/api/agent/tasks/{task['id']}/complete", headers=hdr, json={
        "result": "全部 healthy", "artifact_urls": ["http://example.local/report"]})
    assert r.json()["status"] == "review"
    detail = client.get(f"/api/tasks/{task['id']}", headers=auth).json()
    assert detail["result"] == "全部 healthy"
    assert detail["artifacts"][0]["url"] == "http://example.local/report"
    # 错误 token 被拒
    assert client.post(f"/api/agent/tasks/{task['id']}/heartbeat", json={},
                       headers={"X-Agent-Token": "bad"}).status_code == 401


def test_approval_flow(client, auth):
    cid = channel_id(client, auth, "自媒体")
    task = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "发布公众号文章", "body": "正文已备好",
        "assign_mode": "auto"}).json()
    assert task["status"] == "pending_approval"
    assert task["needs_approval"] is True
    r = client.post(f"/api/tasks/{task['id']}/approve", headers=auth, json={"opinion": "可以发"})
    assert r.json()["agent_name"] == "Mock示例智能体"
    assert client.get(f"/api/tasks/{task['id']}", headers=auth).json()["status"] == "review"

    task2 = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "付款买素材", "body": "x", "assign_mode": "auto"}).json()
    assert task2["status"] == "pending_approval"
    r = client.post(f"/api/tasks/{task2['id']}/reject", headers=auth, json={"opinion": "先不买"})
    assert r.json()["status"] == "cancelled"


def test_reroute_to_another_agent(client, auth):
    other = client.post("/api/agents", headers=auth, json={
        "name": "Mock二号", "adapter": "mock", "role": "联调", "tags": ["dev"],
        "enabled": True, "config": {}}).json()
    cid = channel_id(client, auth, "软件开发")
    task = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "修一个 bug", "body": "空指针", "assign_mode": "auto"}).json()
    first_agent = task["agent_id"]
    r = client.post(f"/api/tasks/{task['id']}/reroute", headers=auth,
                    json={"agent_id": other["id"]})
    assert r.json()["agent_id"] == other["id"]
    assert r.json()["agent_id"] != first_agent or first_agent == other["id"]
    assert client.get(f"/api/tasks/{task['id']}", headers=auth).json()["status"] == "review"


def test_broadcast_creates_children(client, auth):
    cid = channel_id(client, auth, "总指挥")
    task = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "各出一版方案", "body": "比一比",
        "assign_mode": "broadcast"}).json()
    children = [t for t in client.get("/api/tasks", headers=auth).json()
                if t["parent_id"] == task["id"]]
    assert len(children) >= 1
    assert all(c["status"] == "review" for c in children)


def test_message_and_no_eligible_queued(client, auth):
    cid = channel_id(client, auth, "总指挥")
    msg = client.post(f"/api/channels/{cid}/messages", headers=auth,
                      json={"body": "开工"}).json()
    assert msg["author_type"] == "leader"
    # 无人具备的标签 -> queued + system 说明
    task = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "量子计算任务", "body": "x",
        "tags": ["quantum"], "assign_mode": "auto"}).json()
    assert task["status"] == "queued"
    feed = client.get(f"/api/channels/{cid}/feed", headers=auth).json()
    assert any("暂无合格成员" in i.get("body", "") for i in feed if i["kind"] == "message")


def test_channel_custom_crud(client, auth):
    r = client.post("/api/channels", headers=auth,
                    json={"name": "我的频道", "icon": "🚀", "default_tags": ["video", "dev"]})
    assert r.status_code == 200, r.text
    ch = r.json()
    assert ch["name"] == "我的频道" and ch["default_tags"] == ["video", "dev"]
    r = client.patch(f"/api/channels/{ch['id']}", headers=auth,
                     json={"name": "改名频道", "default_tags": ["ops"]})
    assert r.status_code == 200 and r.json()["name"] == "改名频道"
    assert client.delete(f"/api/channels/{ch['id']}", headers=auth).status_code == 200
    names = [c["name"] for c in client.get("/api/channels", headers=auth).json()]
    assert "改名频道" not in names
    # 最后一个频道不许删
    last = client.get("/api/channels", headers=auth).json()
    if len(last) == 1:
        assert client.delete(f"/api/channels/{last[0]['id']}", headers=auth).status_code == 400


def test_agent_api_key_not_echoed(client, auth):
    r = client.post("/api/agents", headers=auth, json={
        "name": "三段式测试", "adapter": "openai_compatible", "role": "x", "tags": ["text"],
        "config": {"base_url": "http://127.0.0.1:9/v1", "model": "m1", "api_key": "sk-test-secret"}})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["has_api_key"] is True
    assert "api_key" not in a["config_public"]
    assert "sk-test-secret" not in r.text
    listed = client.get("/api/agents", headers=auth).text
    assert "sk-test-secret" not in listed


def test_typed_mention_assigns_named_agent(client, auth):
    # 手打 @成员名（assign_mode=auto）也必须派给被 @ 的成员，不被别人抢单
    cid = channel_id(client, auth, "总指挥")
    mock = agent_by_name(client, auth, "Mock示例智能体")
    client.patch(f"/api/agents/{mock['id']}", headers=auth, json={"enabled": True})
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "@Mock示例智能体 做个测试", "body": "x",
        "tags": [], "assign_mode": "auto"})
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["assign_mode"] == "mention" and t["agent_id"] == mock["id"]


def test_delete_task(client, auth):
    cid = channel_id(client, auth, "总指挥")
    r = client.post("/api/tasks", headers=auth, json={
        "channel_id": cid, "title": "待删任务", "body": "x", "tags": ["不存在的标签xyz"],
        "assign_mode": "auto"})
    tid = r.json()["id"]
    assert client.delete(f"/api/tasks/{tid}", headers=auth).status_code == 200
    assert client.get(f"/api/tasks/{tid}", headers=auth).status_code == 404


def test_import_markdown_with_context(client, auth):
    text = "## 任务甲\n背景：第一行\n状态：进行中\n\n## 任务乙\n- 要点一\n"
    r = client.post("/api/import", headers=auth,
                    json={"text": text, "target": "checklist", "source": "测试"})
    assert r.status_code == 200 and r.json()["created"] == 2
    items = client.get("/api/checklist", headers=auth).json()
    by_title = {i["title"]: i for i in items}
    assert "背景：第一行" in by_title["任务甲"]["note"]
    assert "要点一" in by_title["任务乙"]["note"]


def test_relay_gate_and_sign(monkeypatch):
    from app.main import relay_gate_hits, relay_sign_payload
    assert relay_gate_hits("请删除本地数据文件") == ["delete-local-data"]
    assert relay_gate_hits("写一篇调研报告") == []
    monkeypatch.setenv("RELAY_SECRET_WORKER_2", "test-secret")
    payload = relay_sign_payload("worker-2", "general", "标题", "正文")
    assert payload["auth"]["v"] == 2 and len(payload["auth"]["code"]) == 64


def test_code_render_html_extract_and_validate():
    from app.code_render import extract_html, validate_html
    html = ('<!DOCTYPE html><html><body><canvas id="film" width="1280" height="720"></canvas>'
            '<script>window.renderFrame=function(p){var c=document.getElementById("film")'
            '.getContext("2d");c.fillStyle="#000";c.fillRect(0,0,1280,720);};</script></body></html>')
    assert extract_html(f"好的，这是脚本：\n```html\n{html}\n```\n完成") == html
    assert extract_html(html) == html
    assert validate_html(html) == []
    assert validate_html("<html><body>hi</body></html>")
    bad = html.replace("</body>", '<script src="https://example.com/x.js"></script></body>')
    assert any("外部资源" in p for p in validate_html(bad))


def test_code_render_agent_create_and_ping_missing(client, auth):
    r = client.post("/api/agents", headers=auth, json={
        "name": "渲染组", "adapter": "code_render", "tags": ["video"],
        "config": {"base_url": "http://127.0.0.1:9/v1", "model": "example-model", "duration": 15}})
    assert r.status_code == 200, r.text
    aid = r.json()["id"]
    r = client.post(f"/api/agents/{aid}/ping", headers=auth)
    assert r.status_code == 200 and r.json()["ok"] is False


def test_channel_default_agent_routing(client, auth):
    mock = agent_by_name(client, auth, "Mock示例智能体")
    other = client.post("/api/agents", headers=auth, json={
        "name": "另一成员", "adapter": "mock", "enabled": True, "tags": ["text"]}).json()
    ch = client.post("/api/channels", headers=auth, json={
        "name": "视频频道", "icon": "🎬", "default_tags": [],
        "default_agent_id": mock["id"]}).json()
    assert ch["default_agent_id"] == mock["id"]
    # auto 任务走频道默认成员
    t = client.post("/api/tasks", headers=auth, json={
        "channel_id": ch["id"], "title": "普通任务", "body": "x",
        "assign_mode": "auto"}).json()
    assert t["agent_id"] == mock["id"] and t["assign_mode"] == "mention"
    detail = client.get(f"/api/tasks/{t['id']}", headers=auth).json()
    assert any("频道默认成员" in (e.get("detail") or "") for e in detail.get("events", []))
    # @指定优先于频道默认
    t2 = client.post("/api/tasks", headers=auth, json={
        "channel_id": ch["id"], "title": "@另一成员 干活", "body": "@另一成员 干活",
        "assign_mode": "auto"}).json()
    assert t2["agent_id"] == other["id"]
    # use_channel_default=False 时不走默认（自动认领不指定 mock 亦可，只验不强制 mention）
    t3 = client.post("/api/tasks", headers=auth, json={
        "channel_id": ch["id"], "title": "量子任务", "body": "x", "tags": ["quantum"],
        "assign_mode": "auto", "use_channel_default": False}).json()
    assert t3["assign_mode"] == "auto"
    # 清除默认成员
    ch2 = client.patch(f"/api/channels/{ch['id']}", headers=auth,
                       json={"default_agent_id": 0}).json()
    assert ch2["default_agent_id"] is None


def test_pick_bridge_account():
    import time
    from app.main import pick_bridge_account
    now = time.time()
    data = {"workers": {
        "worker-2": {"quota_weekly": 50, "quota_extra": 9, "last_seen": now, "enabled": 1},
        "worker-3": {"quota_weekly": 90, "quota_extra": 1, "last_seen": now, "enabled": 1},
        "worker-4": {"quota_weekly": 99, "quota_extra": 9, "last_seen": now - 9999, "enabled": 1},
        "worker-6": {"quota_weekly": 100, "quota_extra": 9, "last_seen": now, "enabled": 0},
    }, "load": {"worker-3": 2}}
    acct, why = pick_bridge_account(data, now)
    assert acct == "acct-" + "2"  # 空闲优先于周额度；心跳过期与停用排除
    data["load"] = {}
    acct, _ = pick_bridge_account(data, now)
    assert acct == "acct-" + "3"  # 都空闲时周额度剩余多优先
    assert pick_bridge_account({}, now)[0] == ""


def test_checklist_channel_ownership(client, auth):
    cid = channel_id(client, auth, "总指挥")
    other = channel_id(client, auth, "视频创作")
    a = client.post("/api/checklist", headers=auth,
                    json={"title": "归总指挥", "channel_id": cid}).json()
    b = client.post("/api/checklist", headers=auth, json={"title": "未归属项"}).json()
    c = client.post("/api/checklist", headers=auth,
                    json={"title": "归视频", "channel_id": other}).json()
    assert a["channel_id"] == cid and b["channel_id"] is None
    # 过滤：本频道 + 未归属，不含其他频道
    titles = {i["title"] for i in client.get(
        f"/api/checklist?channel_id={cid}", headers=auth).json()}
    assert titles == {"归总指挥", "未归属项"}
    # 不传返回全部
    assert len(client.get("/api/checklist", headers=auth).json()) == 3
    # 手动改归属 + 部分更新不冲掉 note
    client.patch(f"/api/checklist/{b['id']}", headers=auth, json={"note": "上下文"})
    r = client.patch(f"/api/checklist/{b['id']}", headers=auth,
                     json={"channel_id": other}).json()
    assert r["channel_id"] == other and r["note"] == "上下文"
    # 改回未归属
    r = client.patch(f"/api/checklist/{b['id']}", headers=auth,
                     json={"channel_id": None}).json()
    assert r["channel_id"] is None
    # 导入带归属
    client.post("/api/import", headers=auth,
                json={"text": "- 导入项", "target": "checklist", "channel_id": cid})
    items = client.get(f"/api/checklist?channel_id={cid}", headers=auth).json()
    assert any(i["title"] == "导入项" and i["channel_id"] == cid for i in items)


def test_guest_readonly_login_and_revoke(client, auth):
    # 总领导生成访客只读临时密码
    r = client.post("/api/auth/guest", headers=auth, json={"ttl_hours": 24})
    assert r.status_code == 200, r.text
    guest_pw = r.json()["password"]
    assert r.json()["read_only"] is True and r.json()["expires_at"]
    # 访客登录：能看不能改
    login = client.post("/api/auth/login", json={"password": guest_pw})
    assert login.status_code == 200 and login.json()["role"] == "guest"
    g = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get("/api/channels", headers=g).status_code == 200
    assert client.get("/api/agents", headers=g).status_code == 200
    assert client.post("/api/channels", headers=g, json={"name": "x"}).status_code == 403
    assert client.delete("/api/tasks/1", headers=g).status_code == 403
    assert client.patch("/api/agents/1", headers=g, json={"enabled": False}).status_code == 403
    # 访客不能生成/撤销访客密码
    assert client.post("/api/auth/guest", headers=g, json={}).status_code == 403
    assert client.delete("/api/auth/guest", headers=g).status_code == 403
    # 总领导撤销后访客 session 与密码立即失效
    assert client.delete("/api/auth/guest", headers=auth).status_code == 200
    assert client.get("/api/channels", headers=g).status_code == 401
    assert client.post("/api/auth/login", json={"password": guest_pw}).status_code == 401
