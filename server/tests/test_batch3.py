"""优化第三批：Race 对抗模式编排 + Shadow 工作区快照回滚。"""
import io
import tarfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import shadow as shadow_mod
from app.main import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("LEGION_OVERVIEW_PUBLIC", raising=False)
    monkeypatch.delenv("LEGION_SERVICE_TOKEN", raising=False)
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


def make_agent(client, auth, name, adapter="muse_network", config=None):
    r = client.post("/api/agents", headers=auth, json={
        "name": name, "adapter": adapter, "role": "测试", "tags": ["general"],
        "enabled": True, "config": config or {}})
    assert r.status_code == 200, r.text
    return r.json()


def code_type_id(client, auth):
    types = client.get("/api/task-types", headers=auth).json()
    return next(t["id"] for t in types if t["name"] == "代码开发")


def make_race(client, auth, agents, body="写一个小函数 add(a,b) 两种实现取最优",
              **kw):
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": code_type_id(client, auth), "title": "Race 小题",
        "body": body, "auto_accept": True, "race": True,
        "race_agent_ids": [agents[0]["id"], agents[1]["id"]],
        "race_synth_agent_id": agents[2]["id"],
        "race_verify_agent_id": agents[3]["id"], **kw})
    assert r.status_code == 200, r.text
    return r.json()


def detail(client, auth, tid):
    return client.get(f"/api/tasks/{tid}", headers=auth).json()


def stages(client, auth, tid):
    return {s["stage"]: s for s in detail(client, auth, tid)["race"]["stages"]}


def wait_stage(client, auth, tid, stage, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = stages(client, auth, tid)
        if stage in st:
            return st[stage]
        time.sleep(0.1)
    raise AssertionError(f"stage {stage} never appeared: {stages(client, auth, tid)}")


def complete(client, auth, tid, result):
    r = client.post(f"/api/tasks/{tid}/complete", headers=auth,
                    json={"result": result})
    assert r.status_code == 200, r.text


@pytest.fixture()
def race_agents(client, auth):
    return [make_agent(client, auth, n)
            for n in ("方案甲", "方案乙", "合成者", "验收者")]


# ---------------- Race 编排 ----------------

def test_race_full_flow(client, auth, race_agents):
    parent = make_race(client, auth, race_agents)
    assert parent["race"]["stage"] == "plan"
    pa = wait_stage(client, auth, parent["id"], "plan_a")
    pb = wait_stage(client, auth, parent["id"], "plan_b")
    assert pa["agent_name"] == "方案甲" and pb["agent_name"] == "方案乙"

    # 总览只见父任务，阶段子任务不刷屏三列
    ov = client.get("/api/overview", headers=auth).json()
    ids = [t["id"] for t in ov["in_progress"]]
    assert parent["id"] in ids
    assert pa["task_id"] not in ids and pb["task_id"] not in ids
    hit = next(t for t in ov["in_progress"] if t["id"] == parent["id"])
    assert hit["race"]["stage"] == "plan"

    complete(client, auth, pa["task_id"], "方案A：```python\ndef add(a,b): return a+b\n```")
    complete(client, auth, pb["task_id"], "方案B：```python\ndef add(a,b): return sum((a,b))\n```")
    ca = wait_stage(client, auth, parent["id"], "critique_a")
    cb = wait_stage(client, auth, parent["id"], "critique_b")
    # 互挑错：A 评 B 的方案（子任务正文含对方方案）
    ca_body = detail(client, auth, ca["task_id"])["body"]
    assert "sum((a,b))" in ca_body
    complete(client, auth, ca["task_id"], "B 的 sum 写法可读性差")
    complete(client, auth, cb["task_id"], "A 没处理类型边界")

    synth = wait_stage(client, auth, parent["id"], "synth")
    assert synth["agent_name"] == "合成者"
    complete(client, auth, synth["task_id"],
             "结论：采用 A 并补类型说明。\n```python\ndef add(a: float, b: float) -> float:\n    return a + b\n```")

    verify = wait_stage(client, auth, parent["id"], "verify")
    assert verify["agent_name"] == "验收者"
    d = detail(client, auth, parent["id"])
    assert d["race"]["mechanical"]["ok"] is True
    complete(client, auth, verify["task_id"], "验收：通过\n逐条核对无误。")

    d = detail(client, auth, parent["id"])
    assert d["status"] == "done"
    assert d["race"]["stage"] == "done" and d["race"]["verdict"] == "pass"
    assert "def add" in d["result"] and "独立验收：通过" in d["result"]
    assert len(d["race"]["stages"]) == 6
    assert all(s["status"] == "done" for s in d["race"]["stages"])


def test_race_stage_failure_stops_honestly(client, auth, race_agents):
    parent = make_race(client, auth, race_agents)
    pa = wait_stage(client, auth, parent["id"], "plan_a")
    pb = wait_stage(client, auth, parent["id"], "plan_b")
    complete(client, auth, pa["task_id"], "方案A ```python\ndef add(a,b): return a+b\n```")
    r = client.post(f"/api/tasks/{pb['task_id']}/fail", headers=auth,
                    json={"reason": "额度不足"})
    assert r.status_code == 200
    d = detail(client, auth, parent["id"])
    assert d["status"] == "blocked"
    assert d["race"]["stage"] == "failed"
    assert d["race"]["failed_stage"] == "plan"
    assert "额度不足" in d["error"]
    # 停在失败阶段：不继续派互挑错
    assert "critique_a" not in stages(client, auth, parent["id"])


def _drive_to_synth(client, auth, parent):
    pa = wait_stage(client, auth, parent["id"], "plan_a")
    pb = wait_stage(client, auth, parent["id"], "plan_b")
    complete(client, auth, pa["task_id"], "方案A ```python\ndef f(): return 1\n```")
    complete(client, auth, pb["task_id"], "方案B ```python\ndef f(): return 2\n```")
    ca = wait_stage(client, auth, parent["id"], "critique_a")
    cb = wait_stage(client, auth, parent["id"], "critique_b")
    complete(client, auth, ca["task_id"], "挑错A")
    complete(client, auth, cb["task_id"], "挑错B")
    return wait_stage(client, auth, parent["id"], "synth")


def test_race_mechanical_check_blocks_empty_synth(client, auth, race_agents):
    parent = make_race(client, auth, race_agents)
    synth = _drive_to_synth(client, auth, parent)
    complete(client, auth, synth["task_id"], "好的")
    d = detail(client, auth, parent["id"])
    assert d["status"] == "blocked"
    assert d["race"]["failed_stage"] == "verify"
    assert "机械检查不通过" in d["error"]
    assert "verify" not in stages(client, auth, parent["id"])


def test_race_verify_reject_blocks(client, auth, race_agents):
    parent = make_race(client, auth, race_agents)
    synth = _drive_to_synth(client, auth, parent)
    complete(client, auth, synth["task_id"],
             "结论如下\n```python\ndef add(a,b): return a-b\n```")
    verify = wait_stage(client, auth, parent["id"], "verify")
    complete(client, auth, verify["task_id"], "验收：不通过\n把加法写成减法。")
    d = detail(client, auth, parent["id"])
    assert d["status"] == "blocked" and d["race"]["verdict"] == "fail"
    assert "验收不通过" in d["error"]
    assert "a-b" in d["result"]  # 合成结果保留可见，不假装交付


def test_race_redline_waits_approval(client, auth, race_agents):
    parent = make_race(client, auth, race_agents,
                       body="写个脚本并发布到线上")
    assert parent["status"] == "pending_approval"
    assert stages(client, auth, parent["id"]) == {}
    r = client.post(f"/api/tasks/{parent['id']}/approve", headers=auth,
                    json={"opinion": "批准"})
    assert r.status_code == 200, r.text
    wait_stage(client, auth, parent["id"], "plan_a")


def test_race_validation(client, auth, race_agents):
    types = client.get("/api/task-types", headers=auth).json()
    text_type = next(t["id"] for t in types if t["name"] == "文章文字")
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": text_type, "title": "x", "body": "y", "race": True,
        "race_agent_ids": [race_agents[0]["id"], race_agents[1]["id"]]})
    assert r.status_code == 400 and "仅代码开发类" in r.json()["detail"]
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": code_type_id(client, auth), "title": "x", "body": "y",
        "race": True,
        "race_agent_ids": [race_agents[0]["id"], race_agents[0]["id"]]})
    assert r.status_code == 400
    # 默认合成=容器智能体（若有）、验收尽量独立
    ca = make_agent(client, auth, "容器执行者", adapter="container_agent",
                    config={"webhook_url": "http://127.0.0.1:9/hook"})
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": code_type_id(client, auth), "title": "默认阵容",
        "body": "写函数", "race": True,
        "race_agent_ids": [race_agents[0]["id"], race_agents[1]["id"]]})
    assert r.status_code == 200, r.text
    d = detail(client, auth, r.json()["id"])
    assert d["race"]["agents"]["synth"] == ca["id"]
    assert d["race"]["agents"]["verify"] != ca["id"]


def test_race_parent_no_reroute_switch(client, auth, race_agents):
    parent = make_race(client, auth, race_agents)
    wait_stage(client, auth, parent["id"], "plan_a")
    r = client.post(f"/api/tasks/{parent['id']}/reroute", headers=auth, json={})
    assert r.status_code == 409
    r = client.post(f"/api/tasks/{parent['id']}/switch", headers=auth,
                    json={"agent_id": race_agents[0]["id"]})
    assert r.status_code == 409
    # 取消父任务连带取消阶段子任务
    r = client.post(f"/api/tasks/{parent['id']}/cancel", headers=auth)
    assert r.status_code == 200
    assert all(s["status"] in ("cancelled", "done")
               for s in stages(client, auth, parent["id"]).values())


# ---------------- Shadow 快照 ----------------

def test_shadow_roundtrip_and_pre_rollback(tmp_path):
    ws, data = tmp_path / "ws", tmp_path / "data"
    task_dir = ws / "task-7"
    task_dir.mkdir(parents=True)
    (task_dir / "a.py").write_text("v1", encoding="utf-8")
    (task_dir / "sub").mkdir()
    (task_dir / "sub" / "b.py").write_text("b1", encoding="utf-8")
    snap = shadow_mod.create_snapshot(str(ws), str(data), 7, "第一轮")
    assert snap["files"] == 2
    (task_dir / "a.py").write_text("v2-改坏了", encoding="utf-8")
    (task_dir / "extra.py").write_text("new", encoding="utf-8")
    out = shadow_mod.rollback(str(ws), str(data), 7, snap["id"])
    assert (task_dir / "a.py").read_text(encoding="utf-8") == "v1"
    assert not (task_dir / "extra.py").exists()  # 回滚后新增文件清掉
    assert (task_dir / "sub" / "b.py").read_text(encoding="utf-8") == "b1"
    # 回滚前自动快照在列表里，可再滚回去
    snaps = shadow_mod.list_snapshots(str(data), 7)
    assert any(s["id"] == out["pre_rollback_snapshot"]["id"] for s in snaps)
    shadow_mod.rollback(str(ws), str(data), 7,
                        out["pre_rollback_snapshot"]["id"])
    assert (task_dir / "a.py").read_text(encoding="utf-8") == "v2-改坏了"


def test_shadow_scope_hard_limits(tmp_path):
    ws, data = tmp_path / "ws", tmp_path / "data"
    ws.mkdir()
    for bad in ("../1", "1/2", 0, -3, "abc", "1.5"):
        with pytest.raises(shadow_mod.ShadowError):
            shadow_mod.task_dir_for(str(ws), bad)
    with pytest.raises(shadow_mod.ShadowError):
        shadow_mod.rollback(str(ws), str(data), 7, "../../etc/passwd")
    with pytest.raises(shadow_mod.ShadowError):
        shadow_mod.create_snapshot("", str(data), 7)
    # 伪造含穿越成员的快照包：回滚拒绝且目标目录原样不动
    task_dir = ws / "task-7"
    task_dir.mkdir()
    (task_dir / "keep.py").write_text("keep", encoding="utf-8")
    store = shadow_mod.store_dir(str(data), 7)
    store.mkdir(parents=True)
    with tarfile.open(store / "evil.tar.gz", "w:gz") as tar:
        payload = b"pwned"
        info = tarfile.TarInfo("../evil.py")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    (store / "evil.json").write_text(
        '{"id": "evil", "task_id": 7, "created_at": "2026-01-01"}',
        encoding="utf-8")
    with pytest.raises(shadow_mod.ShadowError):
        shadow_mod.rollback(str(ws), str(data), 7, "evil")
    assert (task_dir / "keep.py").read_text(encoding="utf-8") == "keep"
    assert not (ws / "evil.py").exists()
    # 指向目录外的软链不进快照
    outside = tmp_path / "outside.txt"
    outside.write_text("secret-ish", encoding="utf-8")
    (task_dir / "link.txt").symlink_to(outside)
    snap = shadow_mod.create_snapshot(str(ws), str(data), 7, "带外链")
    with tarfile.open(store / f"{snap['id']}.tar.gz") as tar:
        assert "link.txt" not in tar.getnames()


def test_shadow_retention_keep_5(tmp_path):
    ws, data = tmp_path / "ws", tmp_path / "data"
    (ws / "task-3").mkdir(parents=True)
    (ws / "task-3" / "a.txt").write_text("x", encoding="utf-8")
    for i in range(8):
        shadow_mod.create_snapshot(str(ws), str(data), 3, f"第{i}轮")
        time.sleep(0.01)
    snaps = shadow_mod.list_snapshots(str(data), 3)
    assert len(snaps) == 5
    assert snaps[0]["label"] == "第7轮"


def test_shadow_api_code_only(client, auth, tmp_path, monkeypatch):
    ws = tmp_path / "agent-ws"
    ws.mkdir()
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(ws))
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": code_type_id(client, auth), "title": "改代码",
        "body": "写 a.py", "ledger_only": True})
    task = r.json()
    task_dir = ws / f"task-{task['id']}"
    task_dir.mkdir()
    (task_dir / "a.py").write_text("v1", encoding="utf-8")

    d = detail(client, auth, task["id"])
    assert d["shadow"]["available"] is True
    r = client.post(f"/api/tasks/{task['id']}/snapshots", headers=auth,
                    json={"label": "改前"})
    assert r.status_code == 200, r.text
    snap_id = r.json()["snapshot"]["id"]
    (task_dir / "a.py").write_text("v2", encoding="utf-8")
    r = client.post(f"/api/tasks/{task['id']}/snapshots/{snap_id}/rollback",
                    headers=auth)
    assert r.status_code == 200, r.text
    assert (task_dir / "a.py").read_text(encoding="utf-8") == "v1"

    # 非代码类：不显示、不能快照
    types = client.get("/api/task-types", headers=auth).json()
    text_type = next(t["id"] for t in types if t["name"] == "文章文字")
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": text_type, "title": "写文", "body": "x",
        "ledger_only": True})
    tid2 = r.json()["id"]
    assert detail(client, auth, tid2)["shadow"]["available"] is False
    assert client.get(f"/api/tasks/{tid2}/snapshots",
                      headers=auth).json()["available"] is False
    assert client.post(f"/api/tasks/{tid2}/snapshots", headers=auth,
                       json={}).status_code == 409


def test_shadow_snapshot_before_container_execution(
        client, auth, tmp_path, monkeypatch):
    ws = tmp_path / "agent-ws"
    ws.mkdir()
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(ws))
    agent = make_agent(client, auth, "容器执行者", adapter="container_agent",
                       config={"webhook_url": "http://127.0.0.1:9/hook"})
    r = client.post("/api/tasks", headers=auth, json={
        "type_id": code_type_id(client, auth), "title": "容器改代码",
        "body": "写文件", "assign_mode": "mention",
        "agent_id": agent["id"], "auto_accept": True})
    task = r.json()
    # 执行前快照已建（webhook 连不上导致任务失败，但快照先行且如实记录）
    deadline = time.time() + 10
    snaps = []
    while time.time() < deadline:
        snaps = client.get(f"/api/tasks/{task['id']}/snapshots",
                           headers=auth).json()["snapshots"]
        if snaps:
            break
        time.sleep(0.1)
    assert snaps and "执行前快照" in snaps[0]["label"]
    d = detail(client, auth, task["id"])
    assert any(e["kind"] == "shadow_snapshot" for e in d["events"])
