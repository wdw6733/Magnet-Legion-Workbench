"""优化第四批：分槽 / 粘性交接包 / 制品审阅 / 原生穿透 /
额度大盘 / 备用脱敏红线。敏感串一律用假字符串。"""
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import batch4 as b4
from app.main import create_app

FAKE_KEY = "sk-fake1234567890abcdef"  # 假密钥，仅测试拦截


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("LEGION_OVERVIEW_PUBLIC", raising=False)
    monkeypatch.delenv("LEGION_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("AGENT_WORKSPACE_DIR", raising=False)
    with TestClient(create_app(str(tmp_path))) as c:
        c.tmp_path = tmp_path
        yield c


@pytest.fixture()
def auth(client):
    assert client.post("/api/auth/setup",
                       json={"password": "leader-pass"}).status_code == 200
    token = client.post("/api/auth/login",
                        json={"password": "leader-pass"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def make_agent(client, auth, name, adapter="mock", config=None, tags=None):
    r = client.post("/api/agents", headers=auth, json={
        "name": name, "adapter": adapter, "role": "测试",
        "tags": tags if tags is not None else ["general"],
        "enabled": True, "config": config or {}})
    assert r.status_code == 200, r.text
    return r.json()


def type_id(client, auth, name):
    types = client.get("/api/task-types", headers=auth).json()
    return next(t["id"] for t in types if t["name"] == name)


def wait_status(client, auth, tid, statuses, timeout=8):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = client.get(f"/api/tasks/{tid}", headers=auth).json()
        if last["status"] in statuses:
            return last
        time.sleep(0.1)
    raise AssertionError(f"task {tid} stuck: {last and last['status']}")


# ---------------------------------------------------------------- 1 分槽
def test_slot_pure_mapping():
    assert b4.type_slot("视频") == "video"
    assert b4.type_slot("代码开发") == "code"
    assert b4.type_slot("文章文字") == "writing"
    assert b4.type_slot("自媒体文章") == "writing"
    assert b4.type_slot("资金") == "flex"
    assert b4.agent_slot({"slot": "video"}) == "video"
    assert b4.agent_slot({"slot": "bogus"}) == "flex"
    assert b4.agent_slot({}) == "flex"
    assert b4.slot_bonus("code", "code") > b4.slot_bonus("code", "flex") > 0


def test_slot_patch_and_chip_fields(client, auth):
    a = make_agent(client, auth, "槽位员")
    r = client.patch(f"/api/agents/{a['id']}/slot", headers=auth,
                     json={"slot": "writing"})
    assert r.status_code == 200 and r.json()["slot_label"] == "写作槽"
    assert client.patch(f"/api/agents/{a['id']}/slot", headers=auth,
                        json={"slot": "nope"}).status_code == 400
    agents = client.get("/api/agents", headers=auth).json()
    mine = next(x for x in agents if x["id"] == a["id"])
    assert mine["slot"] == "writing"


def test_auto_claim_prefers_matching_slot(client, auth):
    # 机动槽权重拉满、标签全中；代码槽标签不中——分槽优先仍选代码槽
    flex = make_agent(client, auth, "机动全能", tags=["代码开发", "general"])
    code = make_agent(client, auth, "代码专员",
                      config={"slot": "code"}, tags=["unrelated"])
    client.patch(f"/api/agents/{flex['id']}", headers=auth,
                 json={"weight": 5.0})
    # 关掉种子 Mock，免得抢单
    for a in client.get("/api/agents", headers=auth).json():
        if a["name"].startswith("Mock"):
            client.patch(f"/api/agents/{a['id']}", headers=auth,
                         json={"enabled": False})
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": type_id(client, auth, "代码开发"),
        "title": "分槽推荐测试", "body": "写个小函数", "auto_accept": True})
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == code["id"]


# ------------------------------------------------------- 6 脱敏红线（纯函数）
def test_sensitive_pure():
    assert "密钥样式" in b4.sensitive_hits(f"key 是 {FAKE_KEY}")
    assert "私钥" in b4.sensitive_hits("-----BEGIN RSA PRIVATE KEY-----")
    assert "私有路径" in b4.sensitive_hits("看 /home/someone/.ssh/config")
    assert "核心代码标记" in b4.sensitive_hits("这是【核心代码】别外发")
    assert b4.sensitive_hits("写一篇普通文章，讲讲 token 经济") == []
    masked, changed = b4.mask_sensitive(f"a {FAKE_KEY} b token=abc12345")
    assert changed and FAKE_KEY not in masked and "abc12345" not in masked


def test_backup_blocked_at_create(client, auth):
    backup = make_agent(client, auth, "备用员",
                        config={"tier": "backup"})
    r = client.post("/api/tasks", headers=auth, json={
        "title": "敏感活", "body": f"用这个 {FAKE_KEY} 调接口",
        "assign_mode": "mention", "agent_id": backup["id"]})
    assert r.status_code == 400
    assert "备用" in r.json()["detail"] and "主力" in r.json()["detail"]


def test_backup_soft_secret_masked_before_dispatch(client, auth):
    backup = make_agent(client, auth, "备用员2",
                        config={"tier": "backup"})
    r = client.post("/api/tasks", headers=auth, json={
        "title": "弱样式活", "body": "参考 Bearer abcdefgh12345678 的格式写说明",
        "assign_mode": "mention", "agent_id": backup["id"],
        "auto_accept": True})
    assert r.status_code == 200, r.text
    detail = wait_status(client, auth, r.json()["id"], ("done", "review"))
    assert "abcdefgh12345678" not in (detail["body"] or "")
    assert "***" in detail["body"]


def test_auto_claim_excludes_backup_when_sensitive(client, auth):
    backup = make_agent(client, auth, "备用抢单", tags=["general"],
                        config={"tier": "backup"})
    main = make_agent(client, auth, "主力接单", tags=["general"])
    for a in client.get("/api/agents", headers=auth).json():
        if a["name"].startswith("Mock"):
            client.patch(f"/api/agents/{a['id']}", headers=auth,
                         json={"enabled": False})
    client.patch(f"/api/agents/{backup['id']}", headers=auth,
                 json={"weight": 9.0})
    r = client.post("/api/tasks", headers=auth, json={
        "title": "敏感自动单", "body": f"含 {FAKE_KEY} 的活",
        "tags": ["general"], "auto_accept": True})
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == main["id"]


# ------------------------------------------------- 2 粘性会话 + 交接包
def _awaiting_task(client, auth, agent, title="长任务"):
    r = client.post("/api/tasks", headers=auth, json={
        "title": title, "body": "做到一半的活，含附件说明",
        "assign_mode": "mention", "agent_id": agent["id"],
        "auto_accept": True})
    assert r.status_code == 200, r.text
    wait_status(client, auth, r.json()["id"], ("awaiting_pmo",))
    return r.json()["id"]


def test_switch_generates_handoff_pack(client, auth):
    w1 = make_agent(client, auth, "工人甲", adapter="muse_network",
                    config={"worker_name": "worker-a"})
    w2 = make_agent(client, auth, "工人乙", adapter="mock")
    tid = _awaiting_task(client, auth, w1)
    r = client.post(f"/api/tasks/{tid}/switch", headers=auth,
                    json={"agent_id": w2["id"], "note": "甲额度满"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["sticky"] is False
    assert out["handoff"]["path"] == f"data/handoffs/task-{tid}/"
    pack = Path(client.tmp_path) / "handoffs" / f"task-{tid}"
    for name in ("task.json", "context.md", "handoff.md"):
        assert (pack / name).is_file(), name
    assert (pack / "inputs").is_dir() and (pack / "artifacts").is_dir()
    meta = json.loads((pack / "task.json").read_text(encoding="utf-8"))
    assert meta["from_agent"] == "工人甲" and meta["to_agent"] == "工人乙"
    # 续跑任务需求引用交接包路径，且真跑完（读包续跑的派发侧）
    new_detail = wait_status(client, auth, out["new_task_id"], ("done",))
    assert f"data/handoffs/task-{tid}/" in new_detail["body"]
    assert new_detail["handoff_path"] == f"data/handoffs/task-{tid}/"
    # 详情可看文件列表 + 下载
    d = client.get(f"/api/tasks/{tid}", headers=auth).json()
    assert d["handoff"]["files"]
    lst = client.get(f"/api/tasks/{tid}/handoff", headers=auth).json()
    assert {f["path"] for f in lst["files"]} >= {
        "task.json", "context.md", "handoff.md"}
    dl = client.get(f"/api/tasks/{tid}/handoff/files/context.md",
                    headers=auth)
    assert dl.status_code == 200 and "原需求" in dl.text
    # 穿越拒绝
    assert client.get(f"/api/tasks/{tid}/handoff/files/..%2Fworkbench.db",
                      headers=auth).status_code == 404


def test_sticky_switch_defaults_to_original(client, auth):
    w1 = make_agent(client, auth, "原执行者", adapter="muse_network",
                    config={"worker_name": "worker-a"})
    tid = _awaiting_task(client, auth, w1, title="粘性长任务")
    r = client.post(f"/api/tasks/{tid}/switch", headers=auth, json={})
    assert r.status_code == 200, r.text
    assert r.json()["sticky"] is True
    assert r.json()["task"]["agent_id"] == w1["id"]


def test_handoff_pack_masks_secrets(client, auth):
    w1 = make_agent(client, auth, "工人甲2", adapter="muse_network",
                    config={"worker_name": "worker-a"})
    w2 = make_agent(client, auth, "工人乙2", adapter="mock")
    r = client.post("/api/tasks", headers=auth, json={
        "title": "带假密钥的活", "body": f"正文里有 {FAKE_KEY}",
        "assign_mode": "mention", "agent_id": w1["id"]})
    tid = r.json()["id"]
    wait_status(client, auth, tid, ("awaiting_pmo",))
    assert client.post(f"/api/tasks/{tid}/switch", headers=auth,
                       json={"agent_id": w2["id"]}).status_code == 200
    pack = Path(client.tmp_path) / "handoffs" / f"task-{tid}"
    for f in pack.rglob("*"):
        if f.is_file():
            assert FAKE_KEY not in f.read_text(encoding="utf-8",
                                               errors="ignore")


# ------------------------------------------------------- 3 制品审阅区
def _done_task(client, auth, agent, title="已交付活"):
    r = client.post("/api/tasks", headers=auth, json={
        "title": title, "body": "做个东西", "assign_mode": "mention",
        "agent_id": agent["id"], "auto_accept": True})
    tid = r.json()["id"]
    wait_status(client, auth, tid, ("done",))
    return tid


def test_artifact_review_confirm_return_peer(client, auth):
    worker = make_agent(client, auth, "交付员")
    peer = make_agent(client, auth, "评审员")
    tid = _done_task(client, auth, worker)
    # 打回重做：带意见建新任务派原执行者
    r = client.post(f"/api/tasks/{tid}/artifact-review", headers=auth,
                    json={"action": "return", "opinion": "结论太空，重写"})
    assert r.status_code == 200, r.text
    assert r.json()["task"]["agent_id"] == worker["id"]
    redo = wait_status(client, auth, r.json()["new_task_id"], ("done",))
    assert "结论太空" in redo["body"]
    # 转交评审
    r = client.post(f"/api/tasks/{tid}/artifact-review", headers=auth,
                    json={"action": "peer", "agent_id": peer["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["task"]["agent_id"] == peer["id"]
    wait_status(client, auth, r.json()["new_task_id"], ("done",))
    # 确认交付标 reviewed
    r = client.post(f"/api/tasks/{tid}/artifact-review", headers=auth,
                    json={"action": "confirm", "opinion": "可以发"})
    assert r.status_code == 200, r.text
    assert r.json()["task"]["reviewed_at"]
    # 打回无意见拒绝
    assert client.post(f"/api/tasks/{tid}/artifact-review", headers=auth,
                       json={"action": "return"}).status_code == 400


def test_snapshot_diff_summary_pure(tmp_path):
    import tarfile as tf_mod
    store = tmp_path / "shadow" / "task-9"
    store.mkdir(parents=True)

    def pack(sid, files):
        with tf_mod.open(store / f"{sid}.tar.gz", "w:gz") as tf:
            for name, content in files.items():
                p = tmp_path / name
                p.write_text(content, encoding="utf-8")
                tf.add(p, arcname=name)

    pack("s1", {"a.txt": "1", "b.txt": "22"})
    pack("s2", {"a.txt": "111", "c.txt": "3"})
    snaps = [{"id": "s2", "label": "新"}, {"id": "s1", "label": "旧"}]
    diff = b4.snapshot_diff_summary(str(tmp_path), 9, snaps)
    assert diff["added"] == ["c.txt"] and diff["removed"] == ["b.txt"]
    assert diff["changed"] == ["a.txt"]
    assert b4.snapshot_diff_summary(str(tmp_path), 9, snaps[:1]) is None


# ------------------------------------------------------- 4 原生穿透
def test_native_entry_pure():
    n = b4.native_entry({"name": "容器", "adapter": "container_agent",
                         "config": {}}, 42, "/agent-workspace")
    assert n["lines"][0]["value"] == "/agent-workspace/task-42"
    assert n["lines"][0]["copy"] is True
    n = b4.native_entry({"name": "工人", "adapter": "muse_network",
                         "config": {"worker_name": "worker-x"}}, 1)
    assert any("worker-x" in ln["value"] for ln in n["lines"])
    assert all(not ln["value"].startswith("http") for ln in n["lines"])
    n = b4.native_entry({"name": "对话", "adapter": "openai_compatible",
                         "config": {"model": "m-1",
                                    "base_url": "https://api.example.com/v1"}}, 1)
    vals = [ln["value"] for ln in n["lines"]]
    assert "m-1" in vals and "api.example.com" in vals
    assert b4.native_entry(None, 1) is None


def test_detail_native_and_slots(client, auth):
    w = make_agent(client, auth, "互联工人", adapter="muse_network",
                   config={"worker_name": "worker-z", "slot": "flex"})
    tid = _awaiting_task(client, auth, w, title="穿透测试")
    d = client.get(f"/api/tasks/{tid}", headers=auth).json()
    assert d["native"]["kind"] == "network"
    assert d["agent_slot"] == "flex"


# ------------------------------------------------------- 5 额度大盘
def test_quota_board(client, auth):
    worker = make_agent(client, auth, "大盘员", config={"slot": "code"})
    _done_task(client, auth, worker, title="大盘完成单")
    # 工人额度数据源
    (Path(client.tmp_path) / "worker-quota.json").write_text(
        json.dumps({"workers": {"大盘员": {"quota_weekly": 88}}}),
        encoding="utf-8")
    r = client.get("/api/quota-board", headers=auth)
    assert r.status_code == 200, r.text
    board = r.json()
    mine = next(a for a in board["agents"] if a["id"] == worker["id"])
    assert mine["slot"] == "code"
    assert mine["quota"] == {"quota_weekly": 88}
    assert mine["today_done"] == 1
    assert board["today"]["done"] >= 1
    assert board["today"]["success_rate"] is not None
    assert board["video"] is None  # 未配置视频额度源就不显示，不编造
    assert board["worker_quota"]["workers"]["大盘员"]["quota_weekly"] == 88


def test_today_stats_pure():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 12, 23, 21, 0, tzinfo=tz)
    tasks = [
        {"status": "done", "finished_at": "2026-12-23T10:00:00+08:00"},
        {"status": "failed", "error": "额度已达上限",
         "finished_at": "2026-12-23T11:00:00+08:00"},
        {"status": "done", "finished_at": "2026-12-22T10:00:00+08:00"},
    ]
    st = b4.today_task_stats(tasks, now, tz)
    assert st["done"] == 1 and st["failed"] == 1
    assert st["success_rate"] == 0.5
    assert st["error_distribution"] == [{"category": "额度不足", "count": 1}]


def test_mask_account_label():
    assert b4.mask_account_label("acct-a:someone@example.com") == "acct-a"
    assert b4.mask_account_label("plain") == "plain"
