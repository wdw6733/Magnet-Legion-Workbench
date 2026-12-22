"""Durable task foundation: log-as-truth + exception inbox.

Design: your_files/新架构设计-日志即真相与例外收件箱.md (2026-12-21)
Tables are prefixed durable_ to coexist with the existing tasks/task_events.
State is derived from append-only events; durable_tasks.state is a cache.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS durable_tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL, goal TEXT DEFAULT '', channel TEXT DEFAULT '',
  risk_tier INTEGER DEFAULT 0,
  state TEXT DEFAULT 'todo',
  acceptance TEXT DEFAULT '{}', budget TEXT DEFAULT '{}',
  idempotency_key TEXT UNIQUE NOT NULL,
  attempt INTEGER DEFAULT 0, max_attempts INTEGER DEFAULT 3,
  created_by TEXT DEFAULT '', created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS durable_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL, seq INTEGER NOT NULL,
  type TEXT NOT NULL, actor TEXT DEFAULT '', payload TEXT DEFAULT '{}',
  step_key TEXT, created_at REAL,
  UNIQUE(task_id, seq));
CREATE UNIQUE INDEX IF NOT EXISTS durable_events_step
  ON durable_events(task_id, step_key) WHERE step_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS durable_leases(
  task_id INTEGER PRIMARY KEY, worker_id TEXT NOT NULL,
  leased_at REAL, expires_at REAL, heartbeat_at REAL, attempt INTEGER);
CREATE TABLE IF NOT EXISTS durable_exceptions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL, kind TEXT NOT NULL,
  action_hash TEXT NOT NULL, summary TEXT DEFAULT '',
  options TEXT DEFAULT '[]', state TEXT DEFAULT 'pending',
  prev_state TEXT DEFAULT 'todo',
  created_at REAL, expires_at REAL, decided_at REAL, decided_by TEXT DEFAULT '');
"""

# event type -> resulting state (None = state unchanged)
EVENT_STATE = {
    "created": "todo", "planned": None, "leased": "leased",
    "heartbeat": "running", "checkpoint": "running",
    "artifact": "verifying", "verify_pass": "done",
    "verify_fail": "todo", "exception_raised": "waiting_human",
    "human_decided": None, "rerouted": "todo", "done": "done",
    "dead": "dead",
    # 互联任务镜像事件
    "awaiting_pmo": "waiting_human", "started": "running",
    "progress": "running", "completed": "done", "failed": "dead",
    "blocked": "waiting_human", "claimed": "leased",
}


def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class DurableStore:
    def __init__(self, data_dir: str):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self.path = str(Path(data_dir) / "workbench.db")
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # -- low level -----------------------------------------------------
    def _q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._q(sql, args)
        return rows[0] if rows else None

    def _event(self, task_id, type_, actor="", payload=None, step_key=None):
        """Append event; returns (seq, created). Duplicate step_key is a no-op."""
        with self.lock:
            if step_key:
                hit = self.conn.execute(
                    "SELECT seq FROM durable_events WHERE task_id=? AND step_key=?",
                    (task_id, step_key)).fetchone()
                if hit:
                    return hit[0], False
            seq = self.conn.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM durable_events WHERE task_id=?",
                (task_id,)).fetchone()[0]
            self.conn.execute(
                "INSERT INTO durable_events(task_id,seq,type,actor,payload,step_key,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (task_id, seq, type_, actor,
                 json.dumps(payload or {}, ensure_ascii=False), step_key, time.time()))
            state = EVENT_STATE.get(type_)
            if state:
                self.conn.execute(
                    "UPDATE durable_tasks SET state=?, updated_at=? WHERE id=?",
                    (state, time.time(), task_id))
            self.conn.commit()
            return seq, True

    # -- tasks ---------------------------------------------------------
    def create_task(self, title, goal="", channel="", risk_tier=0,
                    acceptance=None, budget=None, idempotency_key=None,
                    created_by="", max_attempts=3):
        key = idempotency_key or _hash(
            {"title": title, "goal": goal, "channel": channel})
        existing = self._one(
            "SELECT * FROM durable_tasks WHERE idempotency_key=?", (key,))
        if existing:
            return existing, False
        now = time.time()
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO durable_tasks(title,goal,channel,risk_tier,state,"
                "acceptance,budget,idempotency_key,max_attempts,created_by,"
                "created_at,updated_at) VALUES(?,?,?,?, 'todo',?,?,?,?,?,?,?)",
                (title, goal, channel, risk_tier,
                 json.dumps(acceptance or {}, ensure_ascii=False),
                 json.dumps(budget or {}, ensure_ascii=False),
                 key, max_attempts, created_by, now, now))
            tid = cur.lastrowid
            self.conn.commit()
        self._event(tid, "created", created_by, {"title": title})
        return self.get_task(tid), True

    def get_task(self, tid):
        return self._one("SELECT * FROM durable_tasks WHERE id=?", (tid,))

    def list_tasks(self, state=None):
        if state:
            return self._q("SELECT * FROM durable_tasks WHERE state=? ORDER BY id", (state,))
        return self._q("SELECT * FROM durable_tasks ORDER BY id")

    def events(self, tid):
        return self._q(
            "SELECT * FROM durable_events WHERE task_id=? ORDER BY seq", (tid,))

    def replay_state(self, tid):
        """Derive state purely from the event log (truth source)."""
        state = None
        for ev in self.events(tid):
            nxt = EVENT_STATE.get(ev["type"])
            if nxt:
                state = nxt
            elif ev["type"] == "human_decided":
                state = json.loads(ev["payload"] or "{}").get("resume_state", state)
        return state

    def mirror_event(self, wb_task_id, type_, actor="", payload=None):
        """Mirror a workbench task event into the durable log (idempotent task)."""
        task, _ = self.create_task(
            title=(payload or {}).get("title") or f"wb-task-{wb_task_id}",
            channel=str((payload or {}).get("channel_id") or ""),
            idempotency_key=f"wb-task-{wb_task_id}", created_by="workbench")
        return self._event(task["id"], type_, actor, payload or {})

    # -- lease / heartbeat / reclaim -----------------------------------
    def lease(self, tid, worker_id, ttl_seconds=1800):
        task = self.get_task(tid)
        if not task:
            return None, "not_found"
        if task["state"] not in ("todo",):
            return None, f"state={task['state']}"
        now = time.time()
        attempt = task["attempt"] + 1
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO durable_leases VALUES(?,?,?,?,?,?)",
                (tid, worker_id, now, now + ttl_seconds, now, attempt))
            self.conn.execute(
                "UPDATE durable_tasks SET attempt=? WHERE id=?", (attempt, tid))
            self.conn.commit()
        self._event(tid, "leased", worker_id, {"attempt": attempt})
        return self._one("SELECT * FROM durable_leases WHERE task_id=?", (tid,)), None

    def heartbeat(self, tid, worker_id, checkpoint=None, ttl_seconds=1800):
        lease = self._one("SELECT * FROM durable_leases WHERE task_id=?", (tid,))
        if not lease or lease["worker_id"] != worker_id:
            return False, "no_lease"
        now = time.time()
        with self.lock:
            self.conn.execute(
                "UPDATE durable_leases SET heartbeat_at=?, expires_at=? WHERE task_id=?",
                (now, now + ttl_seconds, tid))
            self.conn.commit()
        self._event(tid, "checkpoint" if checkpoint else "heartbeat",
                    worker_id, checkpoint or {})
        return True, None

    def reclaim_expired(self, now=None):
        """Expired leases -> reroute to todo, or dead+exception past max attempts."""
        now = now or time.time()
        reclaimed = []
        for lease in self._q("SELECT * FROM durable_leases WHERE expires_at<?", (now,)):
            tid = lease["task_id"]
            task = self.get_task(tid)
            with self.lock:
                self.conn.execute("DELETE FROM durable_leases WHERE task_id=?", (tid,))
                self.conn.commit()
            if task and task["attempt"] >= task["max_attempts"]:
                self._event(tid, "dead", "scheduler",
                            {"reason": "max_attempts", "attempt": task["attempt"]})
                self.raise_exception(tid, "blocked",
                                     f"任务《{task['title']}》重试{task['attempt']}次仍未完成",
                                     ["再试一次", "放弃"])
                reclaimed.append((tid, "dead"))
            else:
                self._event(tid, "rerouted", "scheduler",
                            {"from_worker": lease["worker_id"]})
                reclaimed.append((tid, "todo"))
        return reclaimed

    # -- artifact / verify ---------------------------------------------
    def submit_artifact(self, tid, worker_id, artifact, step_key=None):
        seq, created = self._event(
            tid, "artifact", worker_id, {"artifact": artifact},
            step_key=step_key or f"artifact:{_hash(artifact)[:16]}")
        return {"seq": seq, "created": created}

    def verify(self, tid, verifier, passed, detail=""):
        self._event(tid, "verify_pass" if passed else "verify_fail",
                    verifier, {"detail": detail})
        if passed:
            with self.lock:
                self.conn.execute("DELETE FROM durable_leases WHERE task_id=?", (tid,))
                self.conn.commit()
        return self.get_task(tid)

    # -- exception inbox ------------------------------------------------
    def raise_exception(self, tid, kind, summary, options=None, ttl_seconds=86400):
        task = self.get_task(tid)
        prev = task["state"] if task else "todo"
        if prev == "waiting_human":
            prev = "todo"
        now = time.time()
        action_hash = _hash({"task": tid, "kind": kind, "summary": summary})
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO durable_exceptions(task_id,kind,action_hash,summary,"
                "options,state,prev_state,created_at,expires_at)"
                " VALUES(?,?,?,?,?,'pending',?,?,?)",
                (tid, kind, action_hash, summary,
                 json.dumps(options or [], ensure_ascii=False),
                 prev, now, now + ttl_seconds))
            eid = cur.lastrowid
            self.conn.commit()
        self._event(tid, "exception_raised", "system",
                    {"exception_id": eid, "kind": kind})
        return self._one("SELECT * FROM durable_exceptions WHERE id=?", (eid,))

    def has_exception(self, tid, kind, summary):
        """同任务同类同摘要例外是否曾建过（任何状态），防巡检重复刷屏。"""
        return self._one(
            "SELECT id FROM durable_exceptions WHERE task_id=? AND kind=? AND summary=?",
            (tid, kind, summary)) is not None

    def list_exceptions(self, state="pending"):
        return self._q(
            "SELECT e.*, t.title AS task_title, t.state AS task_state"
            " FROM durable_exceptions e"
            " LEFT JOIN durable_tasks t ON t.id=e.task_id"
            " WHERE e.state=? ORDER BY e.id", (state,))

    def decide_exception(self, eid, decision, decided_by="owner"):
        """decision: approved|rejected. Expired -> no-op (fail closed)."""
        exc = self._one("SELECT * FROM durable_exceptions WHERE id=?", (eid,))
        if not exc or exc["state"] != "pending":
            return None, "not_pending"
        now = time.time()
        if exc["expires_at"] and now > exc["expires_at"]:
            with self.lock:
                self.conn.execute(
                    "UPDATE durable_exceptions SET state='expired' WHERE id=?", (eid,))
                self.conn.commit()
            return None, "expired"
        with self.lock:
            self.conn.execute(
                "UPDATE durable_exceptions SET state=?, decided_at=?, decided_by=?"
                " WHERE id=?", (decision, now, decided_by, eid))
            self.conn.commit()
        resume = exc["prev_state"] if decision == "approved" else "blocked"
        if resume == "dead":
            resume = "todo"  # approved retry of a dead task
            with self.lock:
                self.conn.execute(
                    "UPDATE durable_tasks SET attempt=0 WHERE id=?", (exc["task_id"],))
                self.conn.commit()
        self._event(exc["task_id"], "human_decided", decided_by,
                    {"exception_id": eid, "decision": decision,
                     "resume_state": resume})
        with self.lock:
            self.conn.execute(
                "UPDATE durable_tasks SET state=?, updated_at=? WHERE id=?",
                (resume, now, exc["task_id"]))
            self.conn.commit()
        return self._one("SELECT * FROM durable_exceptions WHERE id=?", (eid,)), None
