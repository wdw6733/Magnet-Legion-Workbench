import time

import pytest
from fastapi.testclient import TestClient

from app.durable import DurableStore
from app.main import create_app


@pytest.fixture()
def store(tmp_path):
    return DurableStore(str(tmp_path))


def test_idempotent_create(store):
    t1, c1 = store.create_task("做视频", goal="EP18", channel="视频")
    t2, c2 = store.create_task("做视频", goal="EP18", channel="视频")
    assert c1 is True and c2 is False and t1["id"] == t2["id"]


def test_lease_heartbeat_artifact_verify(store):
    t, _ = store.create_task("任务A")
    lease, err = store.lease(t["id"], "worker-1")
    assert err is None and lease["worker_id"] == "worker-1"
    # second lease while running is refused
    _, err2 = store.lease(t["id"], "worker-2")
    assert err2 is not None
    ok, _ = store.heartbeat(t["id"], "worker-1", {"step": 1})
    assert ok
    r1 = store.submit_artifact(t["id"], "worker-1", {"path": "/nas/a.mp4"})
    r2 = store.submit_artifact(t["id"], "worker-1", {"path": "/nas/a.mp4"})
    assert r1["created"] is True and r2["created"] is False  # idempotent step
    done = store.verify(t["id"], "judge", True)
    assert done["state"] == "done"
    assert store.replay_state(t["id"]) == "done"


def test_reclaim_expired_and_dead(store):
    t, _ = store.create_task("会失联的任务", max_attempts=1)
    store.lease(t["id"], "worker-9", ttl_seconds=1)
    reclaimed = store.reclaim_expired(now=time.time() + 10)
    assert reclaimed == [(t["id"], "dead")]
    exc = store.list_exceptions()
    assert len(exc) == 1 and exc[0]["kind"] == "blocked"
    # approving the exception resurrects the task to todo with attempts reset
    decided, err = store.decide_exception(exc[0]["id"], "approved")
    assert err is None
    assert store.get_task(t["id"])["state"] == "todo"
    assert store.get_task(t["id"])["attempt"] == 0


def test_verify_fail_reroutes(store):
    t, _ = store.create_task("验收不过")
    store.lease(t["id"], "worker-1")
    store.submit_artifact(t["id"], "worker-1", {"path": "/x"})
    back = store.verify(t["id"], "judge", False, "画风漂移")
    assert back["state"] == "todo"
    assert store.replay_state(t["id"]) == "todo"


def test_api_roundtrip(tmp_path):
    with TestClient(create_app(str(tmp_path))) as c:
        assert c.post("/api/auth/setup", json={"password": "leader-pass"}).status_code == 200
        token = c.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        r = c.post("/api/durable/tasks", headers=h, json={"title": "API任务"})
        assert r.status_code == 200 and r.json()["created"] is True
        tid = r.json()["task"]["id"]
        r2 = c.post("/api/durable/tasks", headers=h, json={"title": "API任务"})
        assert r2.json()["created"] is False and r2.json()["task"]["id"] == tid
        assert c.post(f"/api/durable/tasks/{tid}/lease", headers=h,
                      json={"worker_id": "w1"}).status_code == 200
        detail = c.get(f"/api/durable/tasks/{tid}", headers=h).json()
        assert detail["replay_state"] == "leased"
        assert c.get("/api/durable/exceptions", headers=h).json() == []


def test_api_exception_inbox_flow(tmp_path):
    with TestClient(create_app(str(tmp_path))) as c:
        assert c.post("/api/auth/setup", json={"password": "leader-pass"}).status_code == 200
        token = c.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        tid = c.post("/api/durable/tasks", headers=h,
                     json={"title": "需拍板的任务"}).json()["task"]["id"]
        assert c.post(f"/api/durable/tasks/{tid}/lease", headers=h,
                      json={"worker_id": "w1"}).status_code == 200
        assert c.post(f"/api/durable/tasks/{tid}/heartbeat", headers=h,
                      json={"worker_id": "w1", "checkpoint": {"step": 1}}).status_code == 200
        # 抛例外 -> 任务进 waiting_human，收件箱可见且带任务标题
        r = c.post(f"/api/durable/tasks/{tid}/exception", headers=h,
                   json={"kind": "blocked", "summary": "缺素材，需要定夺",
                         "options": ["继续", "放弃"]})
        assert r.status_code == 200
        eid = r.json()["exception"]["id"]
        assert c.get(f"/api/durable/tasks/{tid}", headers=h).json()["task"]["state"] == "waiting_human"
        inbox = c.get("/api/durable/exceptions", headers=h).json()
        assert len(inbox) == 1 and inbox[0]["task_title"] == "需拍板的任务"
        assert inbox[0]["kind"] == "blocked"
        # 非法 kind / decision 直接 400，不动状态
        assert c.post(f"/api/durable/tasks/{tid}/exception", headers=h,
                      json={"kind": "nope", "summary": "x"}).status_code == 400
        assert c.post(f"/api/durable/exceptions/{eid}/decide", headers=h,
                      json={"decision": "maybe"}).status_code == 400
        assert len(c.get("/api/durable/exceptions", headers=h).json()) == 1
        # 批准 -> 原地续跑（回 running），收件箱清空
        assert c.post(f"/api/durable/exceptions/{eid}/decide", headers=h,
                      json={"decision": "approved"}).status_code == 200
        detail = c.get(f"/api/durable/tasks/{tid}", headers=h).json()
        assert detail["task"]["state"] == "running"
        assert detail["replay_state"] == "running"
        assert c.get("/api/durable/exceptions", headers=h).json() == []
        # 重复拍同一条 -> 409
        assert c.post(f"/api/durable/exceptions/{eid}/decide", headers=h,
                      json={"decision": "approved"}).status_code == 409


def test_api_exception_reject_blocks(tmp_path):
    with TestClient(create_app(str(tmp_path))) as c:
        assert c.post("/api/auth/setup", json={"password": "leader-pass"}).status_code == 200
        token = c.post("/api/auth/login", json={"password": "leader-pass"}).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        tid = c.post("/api/durable/tasks", headers=h,
                     json={"title": "会被拒的任务"}).json()["task"]["id"]
        eid = c.post(f"/api/durable/tasks/{tid}/exception", headers=h,
                     json={"kind": "redline", "summary": "红线动作"}).json()["exception"]["id"]
        assert c.post(f"/api/durable/exceptions/{eid}/decide", headers=h,
                      json={"decision": "rejected"}).status_code == 200
        assert c.get(f"/api/durable/tasks/{tid}", headers=h).json()["task"]["state"] == "blocked"
        # 不存在的任务抛例外 -> 404；无鉴权 -> 401
        assert c.post("/api/durable/tasks/9999/exception", headers=h,
                      json={"kind": "blocked", "summary": "x"}).status_code == 404
        assert c.get("/api/durable/exceptions").status_code == 401
