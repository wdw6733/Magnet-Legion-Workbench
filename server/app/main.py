"""Agent 军团工作台 v0.1 容器后端。

FastAPI + SQLite(WAL)。契约见 docs/api-contract.md。
密钥只存 secret_ref 引用名，真实值从环境变量读，永不进 DB/日志/响应。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import pathlib
import secrets
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import File, UploadFile, BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .durable import DurableStore
from . import shadow as shadow_mod
from . import batch4 as batch4_mod

logger = logging.getLogger(__name__)

ADAPTERS = {"openai_compatible", "openai_video", "openai_image", "code_render", "muse_relay", "launcher_bridge", "webhook_service", "container_agent", "muse_network", "mock"}
# 红线关键词：命中进 pending_approval（对外发布/付款/删数据/明文凭据/危险命令）
REDLINE_KEYWORDS = [
    "发布", "付款", "支付", "下单", "转账", "删除数据", "删数据", "清空数据库",
    "明文密码", "明文凭据", "明文密钥", "危险命令", "rm -rf", "drop table",
    "格式化磁盘", "删库",
]
# 红线人话风险说明：按命中类别生成一句「动什么 / 能否撤」，审批卡直接显示。
# 只做说明，不改变审批判定（判定仍走 REDLINE_KEYWORDS / needs_approval 标记）。
RISK_RULES = [
    ("delete", ["删除", "删数据", "删库", "清空", "格式化", "drop table", "rm -rf"],
     "会删除数据，删了找不回（除非另有备份）"),
    ("pay", ["付款", "支付", "下单", "转账", "扣款", "充值", "购买"],
     "会产生真实扣款，花出去的钱退回难"),
    ("publish", ["发布", "对外公开", "上架", "发帖", "群发"],
     "会对外公开，发出后撤回难"),
    ("credential", ["明文密码", "明文凭据", "明文密钥", "明文令牌", "明文 token"],
     "会把密码/密钥明文暴露，泄露后必须轮换"),
    ("dangerous", ["危险命令", "格式化磁盘"],
     "含危险命令，可能直接损坏系统或数据"),
]

def risk_note(title: str, body: str, needs_approval: bool = False):
    """命中类别拼一句人话；未命中但被标记需审批时给通用说明；否则 None。"""
    text = f"{title or ''}\n{body or ''}".lower()
    hits = [note for _kind, kws, note in RISK_RULES
            if any(k.lower() in text for k in kws)]
    # 删除与危险命令常同时命中（rm -rf/格式化），去重保序
    seen, uniq = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h); uniq.append(h)
    if uniq:
        return "；".join(uniq) + "。批准后才会真实执行。"
    if needs_approval:
        return "已标记需审批：批准后会真实执行，请先确认影响范围、能否撤回。"
    return None

MAX_ATTEMPTS = 3
# 中转站预授权六类 scope 与 route 池（通用示例顺序，部署方可按需调整）
RELAY_SCOPES = {"media-gen", "workspace-files", "research", "general", "run-pack", "skills-sync"}
RELAY_POOLS = {
    "media-gen": ["worker-5", "worker-2", "worker-7", "worker-8", "worker-3", "worker-4"],
    "workspace-files": ["worker-2", "worker-5", "worker-7", "worker-8", "worker-3", "worker-4"],
    "research": ["worker-2", "worker-5", "worker-7", "worker-8", "worker-3", "worker-4"],
    "general": ["worker-2", "worker-5", "worker-7", "worker-8", "worker-3", "worker-4"],
    "run-pack": ["worker-2", "worker-5", "worker-7", "worker-8", "worker-3", "worker-4"],
    "skills-sync": ["worker-2", "worker-5", "worker-7", "worker-8", "worker-3", "worker-4"],
}
# 红线门：命中不签名不派发（等效 gate.py 五类）
import re as _re_mod
RELAY_GATE_RULES = [
    ("delete-local-data", [r"rm\s+-rf\s+[/~]", r"\bshred\b|\bmkfs\b|>\s*/dev/sd",
        r"删除[^。；\n]{0,12}(本地|NAS|服务器)?[^。；\n]{0,4}(数据|文件|目录|数据库|备份)",
        r"(清空|格式化)[^。；\n]{0,8}(磁盘|硬盘|目录|数据库)"]),
    ("delete-vps-data", [r"\b(destroy|terminate|delete)\s+(the\s+)?(vps|server|instance|vm|droplet)\b",
        r"(删除|销毁|释放)[^。；\n]{0,8}(VPS|服务器|实例|云主机)",
        r"删除[^。；\n]{0,12}(VPS|甲骨文|Oracle)[^。；\n]{0,6}(数据|文件|目录)"]),
    ("credential-plaintext", [r"明文[^。；\n]{0,12}(密码|密钥|令牌|token|cookie|凭证|secret)",
        r"(密码|密钥|令牌|token|cookie|凭证|secret|password)[^。；\n]{0,12}(明文|写进|写入|存入|保存到|记录到|贴到|发到|打印|回显|输出到)",
        r"(把|将)[^。；\n]{0,16}(密码|密钥|令牌|token|cookie|凭证)[^。；\n]{0,12}(写|存|贴|发|打印|输出)",
        r"\b(echo|cat|print)\b[^\n|;&]{0,40}\b(password|secret|token|api[_-]?key)\b"]),
    ("credential-exfil", [r"\b(curl|wget|scp|rsync|nc)\b[^\n|;&]{0,60}\b(password|secret|token|api[_-]?key|cookie|\.env)\b",
        r"(凭证|密钥|令牌|token|cookie)[^。；\n]{0,12}(上传|外发|发送到外部|传送到)"]),
    ("shell-dangerous", [r":\(\)\s*\{", r"dd\s+if=.*of=/dev/", r"chmod\s+-R\s+777\s+/", r"\bfork\s*bomb\b"]),
]

def relay_gate_hits(text: str) -> list:
    hits = []
    for rule_id, patterns in RELAY_GATE_RULES:
        if any(_re_mod.search(pat, text, _re_mod.IGNORECASE) for pat in patterns):
            hits.append(rule_id)
    return hits

def relay_secret(worker: str) -> str:
    """工人签名密钥：环境变量 RELAY_SECRET_<WORKER> 或 /secrets/<worker>.secret。"""
    env_name = "RELAY_SECRET_" + worker.upper().replace("-", "_")
    if os.environ.get(env_name):
        return os.environ[env_name].strip()
    secrets_dir = os.environ.get("SECRETS_DIR", "/secrets")
    f = Path(secrets_dir) / f"{worker}.secret"
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    return ""

def relay_leader_token(config: dict) -> str:
    if os.environ.get("RELAY_LEADER_TOKEN"):
        return os.environ["RELAY_LEADER_TOKEN"].strip()
    f = Path(os.environ.get("SECRETS_DIR", "/secrets")) / "relay-leader-token"
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    return ""

def relay_sign_payload(worker: str, scope: str, title: str, ask: str) -> dict:
    """v2 签名：canon = v2\nworker\nscope\ntitle\ndate(Asia/Shanghai)\nsha256(ask)。"""
    import zoneinfo
    secret = relay_secret(worker)
    if not secret:
        raise RuntimeError(f"缺 {worker} 签名密钥（环境变量或 secrets/{worker}.secret）")
    date = datetime.now(zoneinfo.ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    body_hash = hashlib.sha256(ask.encode("utf-8")).hexdigest()
    canon = f"v2\n{worker}\n{scope}\n{title}\n{date}\n{body_hash}"
    code = hmac.new(secret.encode(), canon.encode(), hashlib.sha256).hexdigest()
    return {"ask": ask, "auth": {"by": "owner-via-pmo", "v": 2, "scope": scope,
                                  "date": date, "code": code}}



def pick_bridge_account(data: dict, now_ts: float) -> tuple[str, str]:
    """桥自动分配：心跳新鲜(15分钟内) → 空闲(在手任务少) → 周额度剩余多 → 永久额度剩余多。
    data: {"workers": {name: {quota_weekly, quota_extra, last_seen, enabled}}, "load": {name: n}}
    返回 (acct-N, 依据说明)；无可用数据返回 ("", 原因)。worker-6 等 enabled=0 排除。"""
    workers = (data or {}).get("workers") or {}
    load = (data or {}).get("load") or {}
    cands = []
    for name, w in workers.items():
        if not name.startswith("worker-") or not (w or {}).get("enabled", 1):
            continue
        seen = (w or {}).get("last_seen") or 0
        stale = 1 if (not seen or now_ts - seen > 900) else 0
        weekly = (w or {}).get("quota_weekly")
        extra = (w or {}).get("quota_extra")
        cands.append((stale, load.get(name, 0),
                      -(weekly if weekly is not None else 0),
                      -(extra if extra is not None else 0), name, weekly, extra))
    if not cands:
        return "", "无额度数据"
    cands.sort()
    stale, ld, _nw, _ne, name, weekly, extra = cands[0]
    acct = "acct-" + name.split("-", 1)[1]
    why = (f"自动分配 {acct}（{name}）：心跳{'新鲜' if not stale else '过期'}、"
           f"在手任务 {ld}、周额度剩余 {weekly}、永久额度剩余 {extra}")
    return acct, why


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- DB layer
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, created_at TEXT,
  role TEXT DEFAULT 'leader', expires_at TEXT);
CREATE TABLE IF NOT EXISTS channels(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, icon TEXT DEFAULT '',
  default_tags TEXT DEFAULT '[]', sort INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS agents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, adapter TEXT NOT NULL,
  role TEXT DEFAULT '', tags TEXT DEFAULT '[]', enabled INTEGER DEFAULT 0,
  health TEXT DEFAULT 'unknown', concurrency INTEGER DEFAULT 1, weight REAL DEFAULT 1.0,
  last_heartbeat TEXT, config TEXT DEFAULT '{}', token_hash TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL,
  author_type TEXT NOT NULL, author_id INTEGER, author_name TEXT DEFAULT '',
  body TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL,
  title TEXT NOT NULL, body TEXT DEFAULT '', tags TEXT DEFAULT '[]',
  priority INTEGER DEFAULT 0, assign_mode TEXT DEFAULT 'auto',
  status TEXT DEFAULT 'queued', agent_id INTEGER, parent_id INTEGER,
  result TEXT, error TEXT, needs_approval INTEGER DEFAULT 0,
  attempts INTEGER DEFAULT 0, attempted TEXT DEFAULT '[]',
  artifacts TEXT DEFAULT '[]', created_at TEXT, updated_at TEXT,
  claimed_at TEXT, last_heartbeat TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS skills(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT DEFAULT '',
  content TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS checklist(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, note TEXT DEFAULT '',
  status TEXT DEFAULT 'todo', source TEXT DEFAULT '', sort INTEGER DEFAULT 0,
  channel_id INTEGER, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS task_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL,
  kind TEXT NOT NULL, detail TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS task_steers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL,
  content TEXT NOT NULL, state TEXT DEFAULT 'recorded',
  channel TEXT DEFAULT '', note TEXT DEFAULT '',
  created_at TEXT, delivered_at TEXT);
CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT DEFAULT '',
  source_task_id INTEGER, channel_id INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER,
  kind TEXT NOT NULL, amount REAL NOT NULL, note TEXT DEFAULT '',
  entry_date TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS task_types(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, icon TEXT DEFAULT '',
  default_agent_id INTEGER, channel_id INTEGER, sort INTEGER DEFAULT 0,
  enabled INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS schedules(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT DEFAULT '',
  channel_id INTEGER NOT NULL, agent_id INTEGER,
  cron_kind TEXT NOT NULL DEFAULT 'daily', run_at TEXT, time_of_day TEXT,
  weekday INTEGER, enabled INTEGER DEFAULT 1,
  last_run_at TEXT, next_run_at TEXT, created_at TEXT, updated_at TEXT);
"""


def norm_base(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    for suf in ("/chat/completions", "/images/generations", "/videos", "/models"):
        if u.endswith(suf):
            u = u[: -len(suf)].rstrip("/")
    return u


def tls_verify(url: str) -> bool:
    """内网/自签名地址跳过证书校验，公网地址正常校验。"""
    import ipaddress
    from urllib.parse import urlparse
    host = urlparse(url).hostname or ""
    if host in ("localhost",) or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        return True


class DB:
    def __init__(self, data_dir: str):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self.path = str(Path(data_dir) / "workbench.db")
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> Optional[dict]:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid


def jload(v: Any, default: Any) -> Any:
    if v is None:
        return default
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v)
    except Exception:
        return default


# ---------------------------------------------------------------- seeds
# 频道完全由使用者自定义：空库只建一个总指挥频道起步，
# 其余频道（名称/图标/默认能力标签）在界面「频道管理」里增删改。
SEED_CHANNELS = [
    ("总指挥", "🎯", []),
]


def seed(db: DB) -> None:
    """只在空库时写入种子频道与智能体模板。"""
    if db.one("SELECT id FROM channels LIMIT 1"):
        return
    ts = now_iso()
    for i, (name, icon, tags) in enumerate(SEED_CHANNELS):
        db.x("INSERT INTO channels(name,icon,default_tags,sort,created_at) VALUES(?,?,?,?,?)",
             (name, icon, json.dumps(tags), i, ts))
    # 默认只放通用示例模板，不预置任何个人账号/服务信息；真实成员由使用者自行添加
    agents: list[tuple] = [
        ("API智能体示例", "openai_compatible", "OpenAI 兼容接口示例：填 base_url/model 后启用",
         ["text", "dev", "code"], 0, "unknown", 2, 1.0,
         {"base_url": "", "model": "", "secret_ref": ""}),
        ("中转站工人示例", "muse_relay", "中转站工人示例：填 relay_url/worker 后启用",
         ["video", "long-task", "files"], 0, "unknown", 1, 1.0,
         {"relay_url": "", "worker": "", "scope": "", "secret_ref": ""}),
        ("PC桥账号示例", "launcher_bridge", "PC 拉取桥账号示例：填 bridge_url/account 后启用",
         ["window", "files", "long-task"], 0, "unknown", 1, 1.0,
         {"bridge_url": "", "account": "", "secret_ref": ""}),
        ("Webhook服务示例", "webhook_service", "Webhook 服务示例：填 webhook_url 后启用",
         ["ops", "server"], 0, "unknown", 1, 1.0, {"webhook_url": "", "secret_ref": ""}),
        ("Mock示例智能体", "mock", "联调示例：自动认领并返回模拟结果，正式使用请禁用",
         ["general", "video", "dev", "code", "media", "writing", "text", "ops",
          "community", "commerce", "server", "long-task", "files"],
         1, "online", 5, 0.5, {}),
    ]
    for name, adapter, role, tags, enabled, health, conc, weight, config in agents:
        db.x("INSERT INTO agents(name,adapter,role,tags,enabled,health,concurrency,weight,config,created_at)"
             " VALUES(?,?,?,?,?,?,?,?,?,?)",
             (name, adapter, role, json.dumps(tags), enabled, health, conc, weight,
              json.dumps(config), ts))


# 积木派单任务类型种子：只放通用类型，默认执行者留空由使用者在界面配置
SEED_TASK_TYPES = [
    ("视频", "🎬"), ("文章文字", "✍️"), ("自媒体文章", "📰"), ("代码开发", "💻"),
    ("服务器维护", "🛠️"), ("资金", "💰"), ("其他", "📦"),
]


def seed_task_types(db: DB) -> None:
    """task_types 为空时写入通用类型（新库与旧库迁移都走这里）。"""
    if db.one("SELECT id FROM task_types LIMIT 1"):
        ensure_self_media_type(db)
        return
    ts = now_iso()
    for i, (name, icon) in enumerate(SEED_TASK_TYPES):
        db.x("INSERT INTO task_types(name,icon,default_agent_id,channel_id,sort,enabled,"
             "created_at,updated_at) VALUES(?,?,NULL,NULL,?,1,?,?)",
             (name, icon, i, ts, ts))
    db.x("INSERT OR IGNORE INTO meta(key,value) VALUES('seeded_type_self_media_v1',?)",
         (ts,))


def ensure_self_media_type(db: DB) -> None:
    """旧库一次性补「自媒体文章」独立类（meta 标记防复活：用户删掉后不再补）。
    默认执行者参照「文章文字」类的现配置预配，没有则留空自动认领。"""
    if db.one("SELECT value FROM meta WHERE key='seeded_type_self_media_v1'"):
        return
    ts = now_iso()
    if not db.one("SELECT id FROM task_types WHERE name='自媒体文章'"):
        ref = db.one("SELECT default_agent_id,sort FROM task_types"
                     " WHERE name='文章文字' ORDER BY sort,id LIMIT 1")
        if ref:
            sort, default_agent = ref["sort"], ref["default_agent_id"]
        else:
            sort = db.one("SELECT COALESCE(MAX(sort),-1)+1 s FROM task_types")["s"]
            default_agent = None
        # sort 与「文章文字」相同、id 更大 → 排序紧随其后，不动其它类型顺序
        db.x("INSERT INTO task_types(name,icon,default_agent_id,channel_id,sort,enabled,"
             "created_at,updated_at) VALUES('自媒体文章','📰',?,NULL,?,1,?,?)",
             (default_agent, sort, ts, ts))
    db.x("INSERT OR IGNORE INTO meta(key,value) VALUES('seeded_type_self_media_v1',?)",
         (ts,))


# ---------------------------------------------------------------- serializers
def pub_channel(r: dict) -> dict:
    return {"id": r["id"], "name": r["name"], "icon": r["icon"],
            "default_tags": jload(r["default_tags"], []), "sort": r["sort"],
            "skill_ids": jload(r.get("skill_ids"), []),
            "default_agent_id": r.get("default_agent_id")}


def pub_config(config: dict) -> dict:
    """config_public：保留 secret_ref 引用名与 memory 私有记忆（非密钥），剔除任何疑似密钥值字段。"""
    out = {}
    for k, v in (config or {}).items():
        lk = k.lower()
        if lk == "connection_id":
            continue  # 互联连接 ID 只存 DB，不回显
        if lk == "secret_ref" and isinstance(v, str) and (v.startswith("sk-") or len(v) > 40):
            continue
        if lk != "secret_ref" and (lk == "key" or lk.endswith("_key") or
                any(s in lk for s in ("secret", "password", "token", "api_key", "apikey"))):
            continue
        out[k] = v
    return out


HEARTBEAT_FRESH_SECONDS = int(os.environ.get("HEARTBEAT_FRESH_SECONDS", "900"))
AWAITING_ALERT_SECONDS = int(os.environ.get("AWAITING_PMO_ALERT_SECONDS", "1800"))


def _age_seconds(iso) -> Optional[int]:
    if not iso:
        return None
    try:
        ts = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None
    return max(0, int(time.time() - ts))


def agent_presence(r: dict) -> tuple[str, str, Optional[int]]:
    """诚实状态：online 只认新鲜心跳；互联成员无心跳概念，叫互联待命。"""
    age = _age_seconds(r.get("last_heartbeat"))
    if not r.get("enabled"):
        return "disabled", "已停用", age
    if r.get("adapter") == "muse_network":
        return "network_standby", "互联待命", age
    health = str(r.get("health") or "").lower()
    if health in ("offline", "down", "error"):
        return "offline", "离线", age
    if age is None:
        return "unknown", "无心跳", age
    if age <= HEARTBEAT_FRESH_SECONDS:
        return "online", "在线", age
    return "stale", "心跳过期", age


def agent_tier(r: dict) -> str:
    """执行者分组：config.tier=backup 才进备用折叠区，其余一律主力。
    保守推断——不按 adapter 猜（同为 openai_compatible 既有主力也有公益站备用）。"""
    cfg = jload(r.get("config"), {})
    return "backup" if str(cfg.get("tier") or "").lower() == "backup" else "main"


def match_agent_quota(r: dict, quota_data: Any) -> Optional[Any]:
    """额度匹配：成员名 / config.worker 与 worker-quota.json 键相等或互相包含。
    无数据源或没匹配上返回 None，前端不显示、不编造。"""
    if not quota_data:
        return None
    cfg = jload(r.get("config"), {})
    cands = [str(r.get("name") or ""), str(cfg.get("worker") or "")]
    for key, val in quota_entries(quota_data).items():
        if any(c and (c == key or key in c or c in key) for c in cands):
            return val
    return None


def last_failure_of(db: DB, agent_id: int) -> Optional[dict]:
    """该成员最近一条 failed 任务的错误摘要（健康诊断用）。"""
    row = db.one("SELECT id,error,finished_at,updated_at FROM tasks"
                 " WHERE agent_id=? AND status='failed' ORDER BY id DESC LIMIT 1",
                 (agent_id,))
    if not row:
        return None
    return {"task_id": row["id"],
            "error": (row.get("error") or "")[:160] or None,
            "at": row.get("finished_at") or row.get("updated_at")}


def pub_agent(db: DB, r: dict, quota_data: Any = None) -> dict:
    running = db.one("SELECT COUNT(*) c FROM tasks WHERE agent_id=? AND status IN ('claimed','running')",
                     (r["id"],))["c"]
    awaiting = db.one("SELECT COUNT(*) c FROM tasks WHERE agent_id=? AND status='awaiting_pmo'",
                      (r["id"],))["c"]
    presence, presence_label, hb_age = agent_presence(r)
    return {"id": r["id"], "name": r["name"], "adapter": r["adapter"], "role": r["role"],
            "tags": jload(r["tags"], []), "enabled": bool(r["enabled"]), "health": r["health"],
            "tier": agent_tier(r),
            "slot": batch4_mod.agent_slot(jload(r["config"], {})),
            "slot_label": batch4_mod.SLOT_LABELS[
                batch4_mod.agent_slot(jload(r["config"], {}))],
            "presence": presence, "presence_label": presence_label,
            "heartbeat_age_seconds": hb_age,
            "quota": match_agent_quota(r, quota_data),
            "last_failure": last_failure_of(db, r["id"]),
            "concurrency": r["concurrency"], "running": running, "awaiting": awaiting,
            "weight": r["weight"],
            "last_heartbeat": r["last_heartbeat"],
            "has_api_key": bool(jload(r["config"], {}).get("api_key")),
            "config_public": pub_config(jload(r["config"], {}))}


def att_note(task) -> str:
    atts = jload(task.get("attachments"), [])
    if not atts:
        return ""
    lines = ["\n\n【任务附件】文件在工作台 NAS 的 data/uploads/ 下（桥/工人按此路径取，勿让用户重发）："]
    for a in atts:
        fname = str(a.get("url", "")).rsplit("/", 1)[-1]
        lines.append(f"- {a.get('name')} -> uploads/{fname}（{a.get('size', 0)} 字节）")
    return "\n".join(lines)


def skill_text(db: "DB", task: dict, agent: dict) -> str:
    """成员挂载 + 频道挂载 + 任务临时勾选的技能正文，拼进系统提示。"""
    ids: list[int] = []
    cfg = agent.get("config") or {}
    if isinstance(cfg, str):
        cfg = jload(cfg, {})
    ids += [int(i) for i in (cfg.get("skill_ids") or [])]
    ch = db.one("SELECT skill_ids FROM channels WHERE id=?", (task["channel_id"],))
    if ch:
        ids += [int(i) for i in jload(ch.get("skill_ids"), [])]
    ids += [int(i) for i in jload(task.get("skill_ids"), [])]
    seen, parts = set(), []
    for sid in ids:
        if sid in seen:
            continue
        seen.add(sid)
        r = db.one("SELECT name,content FROM skills WHERE id=?", (sid,))
        if r and (r["content"] or "").strip():
            parts.append(f"\n\n【技能：{r['name']}】\n{r['content'].strip()}")
    # 员工私有记忆（config.memory）：只注入该成员自己的提示词
    private = str(cfg.get("memory") or "").strip()
    if private:
        parts.append(f"\n\n【你的私有记忆】\n{private}")
    # 公司记忆：本频道最近 5 条摘要，派单时自动带上
    parts.append(memory_context_text(db, task["channel_id"]))
    return "".join(parts)


def memory_context_text(db: "DB", channel_id: Optional[int], limit: int = 5) -> str:
    """本频道最近 limit 条公司记忆摘要，拼进派单 prompt；无记忆返回空串。"""
    if channel_id is None:
        return ""
    try:
        rows = db.q("SELECT title,content FROM memories WHERE channel_id=? ORDER BY id DESC LIMIT ?",
                    (channel_id, limit))
    except Exception:
        return ""
    if not rows:
        return ""
    lines = ["\n\n【公司记忆（本频道最近，供参考，勿与本任务要求冲突）】"]
    for r in reversed(rows):
        body = (r["content"] or "").strip().replace("\n", " ")[:300]
        lines.append(f"- {r['title']}：{body}" if body else f"- {r['title']}")
    return "\n".join(lines)


def record_task_memory(db: "DB", task: dict) -> Optional[int]:
    """任务进入 done/review 时自动沉淀一条公司记忆（结果截断 1000 字）。

    以 source_task_id 去重：同一任务重复进入 done/review 只更新同一条，不重复写。
    """
    result = (task.get("result") or "").strip()
    if not result:
        return None
    content = result[:1000]
    existing = db.one("SELECT id FROM memories WHERE source_task_id=?", (task["id"],))
    if existing:
        db.x("UPDATE memories SET title=?,content=?,channel_id=? WHERE id=?",
             (task["title"], content, task["channel_id"], existing["id"]))
        return existing["id"]
    return db.x("INSERT INTO memories(title,content,source_task_id,channel_id,created_at)"
                " VALUES(?,?,?,?,?)",
                (task["title"], content, task["id"], task["channel_id"], now_iso()))


def pub_memory(r: dict) -> dict:
    return {"id": r["id"], "title": r["title"], "content": r["content"],
            "source_task_id": r.get("source_task_id"), "channel_id": r.get("channel_id"),
            "created_at": r["created_at"]}


def _plan_item(raw: Any) -> Optional[dict]:
    if isinstance(raw, str):
        title = raw.strip()
        return {"title": title[:80], "body": "", "assignee_hint": "", "acceptance": ""} if title else None
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or raw.get("name") or "").strip()
    if not title:
        return None
    return {
        "title": title[:80],
        "body": str(raw.get("body") or raw.get("description") or raw.get("detail") or "").strip(),
        "assignee_hint": str(raw.get("assignee_hint") or raw.get("assignee") or raw.get("agent") or "").strip(),
        "acceptance": str(raw.get("acceptance") or raw.get("criteria") or "").strip(),
    }


def parse_plan_text(text: str) -> list[dict]:
    """解析幕僚长拆解结果：优先 JSON 数组/对象，解析失败降级为按行拆。"""
    raw = (text or "").strip()
    if not raw:
        return []
    # 去掉 markdown 代码块围栏
    fenced = _re_mod.search(r"```(?:json)?\s*(.*?)```", raw, _re_mod.DOTALL)
    candidate = fenced.group(1).strip() if fenced else raw
    for blob in (candidate, raw):
        start = min([i for i in (blob.find("["), blob.find("{")) if i >= 0], default=-1)
        if start < 0:
            continue
        end = max(blob.rfind("]"), blob.rfind("}"))
        if end <= start:
            continue
        try:
            data = json.loads(blob[start:end + 1])
        except Exception:
            continue
        if isinstance(data, dict):
            data = data.get("items") or data.get("tasks") or data.get("subtasks") or []
        if isinstance(data, list):
            items = [it for it in (_plan_item(x) for x in data) if it]
            if items:
                return items[:20]
    # 降级：按行拆（去列表符号/编号/标题行）
    items = []
    for line in raw.splitlines():
        s = line.strip().strip("`")
        s = _re_mod.sub(r"^#{1,6}\s+", "", s)
        s = _re_mod.sub(r"^(?:[-*•·]|\d+[.)、])\s*", "", s)
        s = _re_mod.sub(r"^\[[ xX]\]\s*", "", s).strip()
        if not s or s in ("[", "]", "{", "}"):
            continue
        head, sep, rest = s.partition("：") if "：" in s else s.partition(":")
        if sep and 0 < len(head.strip()) <= 30 and rest.strip():
            items.append({"title": head.strip()[:80], "body": rest.strip(),
                          "assignee_hint": "", "acceptance": ""})
        else:
            items.append({"title": s[:80], "body": s if len(s) > 80 else "",
                          "assignee_hint": "", "acceptance": ""})
    return items[:20]

# ---------------------------------------------------------------- OPC 第2批纯函数
def workbench_tz():
    """绩效/定时/战报的本地时区：环境变量 WORKBENCH_TZ，默认 Asia/Shanghai。"""
    import zoneinfo
    name = os.environ.get("WORKBENCH_TZ", "Asia/Shanghai")
    try:
        return zoneinfo.ZoneInfo(name)
    except Exception:
        return timezone.utc


def parse_iso(value: Any, tz=None) -> Optional[datetime]:
    """解析 ISO 时间；无时区按本地时区理解，带 Z/偏移按其本身。失败返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz or workbench_tz())
    return dt


def _quota_summary(value: Any) -> Any:
    """额度条目摘要：只留标量字段，剔除疑似密钥字段，避免把凭据带进响应。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            lk = str(k).lower()
            if any(s in lk for s in ("secret", "password", "token", "api_key", "apikey", "cookie")):
                continue
            if isinstance(v, (int, float, bool)) or v is None:
                out[k] = v
            elif isinstance(v, str) and len(v) <= 80:
                out[k] = v
        return out
    if isinstance(value, (int, float, bool, str)):
        return value
    return None


def quota_entries(quota_data: Any) -> dict:
    """把 worker-quota.json 归一成 {键: 摘要}。支持 {workers:{...}} 与平铺映射/列表。"""
    if not isinstance(quota_data, dict):
        return {}
    raw = quota_data.get("workers") if isinstance(quota_data.get("workers"), dict) else quota_data
    out = {}
    for k, v in (raw or {}).items():
        if k in ("load", "updated_at", "generated_at"):
            continue
        s = _quota_summary(v)
        if s is not None:
            out[str(k)] = s
    return out


def compute_agent_stats(agents: list[dict], tasks: list[dict], quota_data: Any = None,
                        now: Optional[datetime] = None, tz=None) -> dict:
    """每成员今日/本周完成、成功率、在手任务；额度按成员名/config.worker 匹配。"""
    tz = tz or workbench_tz()
    now = (now or datetime.now(tz)).astimezone(tz)
    today = now.date()
    week_start = today - timedelta(days=today.weekday())  # 本周一
    entries = quota_entries(quota_data)
    matched_keys: set[str] = set()
    rows = []
    for a in agents:
        cfg = jload(a.get("config"), {})
        mine = [t for t in tasks if t.get("agent_id") == a["id"]]
        done = [t for t in mine if t.get("status") == "done"]
        failed = sum(1 for t in mine if t.get("status") == "failed")
        blocked = sum(1 for t in mine if t.get("status") == "blocked")
        today_done = week_done = 0
        for t in done:
            dt = parse_iso(t.get("finished_at") or t.get("updated_at"), tz)
            if dt is None:
                continue
            d = dt.astimezone(tz).date()
            if d == today:
                today_done += 1
            if week_start <= d <= today:
                week_done += 1
        denom = len(done) + failed + blocked
        in_hand = sum(1 for t in mine if t.get("status") in ("claimed", "awaiting_pmo", "running"))
        # 额度匹配：成员名 / config.worker，与额度键相等或互相包含
        cands = [str(a.get("name") or ""), str(cfg.get("worker") or "")]
        quota, quota_key = None, None
        for key, val in entries.items():
            if any(c and (c == key or key in c or c in key) for c in cands):
                quota, quota_key = val, key
                matched_keys.add(key)
                break
        rows.append({
            "agent_id": a["id"], "id": a["id"], "name": a.get("name"),
            "adapter": a.get("adapter"), "enabled": bool(a.get("enabled")),
            "today_done": today_done, "week_done": week_done,
            "done": len(done), "failed": failed, "blocked": blocked,
            "success_rate": round(len(done) / denom, 4) if denom else None,
            "in_hand": in_hand, "running": in_hand,
            "quota": quota, "quota_key": quota_key,
        })
    unmatched = {k: v for k, v in entries.items() if k not in matched_keys}
    quota_raw = None
    if unmatched:
        quota_raw = {"workers": unmatched}
        if isinstance(quota_data, dict):
            for k in ("updated_at", "generated_at"):
                if quota_data.get(k) is not None:
                    quota_raw[k] = quota_data[k]
            if isinstance(quota_data.get("load"), dict):
                quota_raw["load"] = _quota_summary(quota_data["load"])
    return {"date": today.isoformat(), "week_start": week_start.isoformat(),
            "agents": rows, "quota_raw": quota_raw}


# ---------------------------------------------------------------- 视频额度状态
QUOTA_EXHAUSTED_MARKERS = ("额度已达上限", "额度已用完", "额度耗尽", "已达上限",
                           "quota exceeded", "quota exhausted", "rate limit exceeded")


def quota_exhausted_text(text: Any) -> bool:
    t = str(text or "").lower()
    return any(m.lower() in t for m in QUOTA_EXHAUSTED_MARKERS)


def _first(d: dict, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return None


def normalize_video_accounts(raw: Any, now: Optional[datetime] = None) -> list[dict]:
    """上游账号池响应归一。只取冷却/24h生成数/周用量，剔除一切凭据字段。
    视频剩余条数上游不提供，这里绝不推算。"""
    items = raw
    if isinstance(raw, dict):
        for k in ("accounts", "items", "data", "list"):
            if isinstance(raw.get(k), list):
                items = raw[k]
                break
        else:
            items = list(raw.values()) if raw and all(isinstance(v, dict) for v in raw.values()) else []
    if not isinstance(items, list):
        return []
    now = now or datetime.now(timezone.utc)
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        quota = it.get("quota") if isinstance(it.get("quota"), dict) else {}
        cooldown_until = _first(it, "video_cooldown_until", "cooldown_until", "cooldownUntil")
        cd_dt = parse_iso(cooldown_until) if cooldown_until else None
        # parse_iso 无时区按本地 tz；epoch 秒也认
        if cd_dt is None and isinstance(cooldown_until, (int, float)) and cooldown_until > 0:
            cd_dt = datetime.fromtimestamp(cooldown_until, timezone.utc)
        left = _first(it, "video_cooldown_left", "cooldown_left", "cooldownLeft")
        cooling = bool(cd_dt and cd_dt > now) or (isinstance(left, (int, float)) and left > 0)
        weekly = _first(quota, "weekly_pct", "weekly_percent", "week_pct", "used_pct",
                        "usage_pct", "percent", "weekly_used_pct")
        if weekly is None:
            weekly = _first(it, "weekly_pct", "week_used_pct", "quota_pct")
        # 近7天成功数：video_timestamps（epoch 秒或 ISO）落在滚动 7 天窗口内计数；
        # 最旧一条 +7 天 = 预计腾出一个名额的时刻（推算参考，窗口外直生不计入）
        stamps = []
        for v in (it.get("video_timestamps") or []):
            dt = None
            if isinstance(v, (int, float)) and v > 0:
                dt = datetime.fromtimestamp(v / 1000 if v > 1e12 else v, timezone.utc)
            elif isinstance(v, str):
                dt = parse_iso(v)
            if dt:
                stamps.append(dt.astimezone(timezone.utc))
        window = sorted(d for d in stamps if d >= now - timedelta(days=7))
        out.append({
            "id": _first(it, "id", "account_id"),
            "label": str(_first(it, "label", "name", "account", "email_masked") or _first(it, "id") or "账号"),
            "health": _first(it, "health", "status", "state"),
            "cooling": cooling,
            "cooldown_until": cd_dt.isoformat() if cd_dt else None,
            "cooldown_left_s": int(left) if isinstance(left, (int, float)) else
                (max(0, int((cd_dt - now).total_seconds())) if cd_dt else None),
            "cooldown_reason": _first(it, "video_cooldown_reason", "cooldown_reason"),
            "video_24h_count": _first(it, "video_24h_count", "video24h", "count_24h"),
            "video_next_slot_at": _first(it, "video_next_slot_at", "next_slot_at"),
            "weekly_pct": weekly,
            "weekly_reset": _first(quota, "weekly_reset", "reset_at", "reset_date", "resets_at")
                or _first(it, "weekly_reset", "quota_reset"),
            "extra_quota": _first(quota, "extra", "extra_quota", "bonus"),
            "video_7d_count": len(window),
            "video_7d_oldest": window[0].isoformat() if window else None,
            "video_est_recovery": (window[0] + timedelta(days=7)).isoformat() if window else None,
        })
    return out


def video_quota_url(raw_url: str) -> str:
    """quota_url 可填服务根地址或完整 /admin/accounts。"""
    u = str(raw_url or "").strip().rstrip("/")
    if not u:
        return ""
    if u.endswith("/admin/accounts"):
        return u
    if u.endswith("/v1"):
        u = u[:-3]
    return u + "/admin/accounts"


def parse_time_of_day(value: Any) -> Optional[dtime]:
    s = str(value or "").strip()
    m = _re_mod.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", s)
    if not m:
        return None
    h, mi, sec = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if h > 23 or mi > 59 or sec > 59:
        return None
    return dtime(h, mi, sec)


def next_run_at(cron_kind: str, run_at: Any = None, time_of_day: Any = None,
                weekday: Any = None, after: Optional[datetime] = None,
                tz=None) -> Optional[datetime]:
    """下一次触发时刻（带时区）。once 返回 run_at 本身（过期即到点补跑一次）；
    daily/weekly 返回 after 之后最近一次；参数不合法返回 None。"""
    tz = tz or workbench_tz()
    after = (after or datetime.now(tz)).astimezone(tz)
    if cron_kind == "once":
        return parse_iso(run_at, tz)
    tod = parse_time_of_day(time_of_day)
    if tod is None:
        return None
    if cron_kind == "daily":
        cand = datetime.combine(after.date(), tod, tzinfo=tz)
        return cand if cand > after else cand + timedelta(days=1)
    if cron_kind == "weekly":
        try:
            wd = int(weekday)
        except (TypeError, ValueError):
            return None
        if not 0 <= wd <= 6:
            return None
        delta = (wd - after.weekday()) % 7
        cand = datetime.combine(after.date() + timedelta(days=delta), tod, tzinfo=tz)
        return cand if cand > after else cand + timedelta(days=7)
    return None


def schedule_due(sched: dict, now: Optional[datetime] = None, tz=None) -> bool:
    """到点判定：启用且 next_run_at 已到。"""
    if not sched.get("enabled"):
        return False
    nxt = parse_iso(sched.get("next_run_at"), tz)
    if nxt is None:
        return False
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz or workbench_tz())
    return nxt <= now


def build_daily_report(tasks: list[dict], checklist: list[dict],
                       agent_names: Optional[dict] = None,
                       ref_date: Optional[date] = None, tz=None) -> dict:
    """每日战报：昨日完成、当前阻塞、今日待办（清单 todo + 排队任务）、待审批。"""
    tz = tz or workbench_tz()
    ref = ref_date or datetime.now(tz).date()
    yesterday = ref - timedelta(days=1)
    names = agent_names or {}

    def brief(t: dict) -> dict:
        return {"id": t["id"], "title": t.get("title"), "status": t.get("status"),
                "channel_id": t.get("channel_id"), "agent_id": t.get("agent_id"),
                "agent_name": names.get(t.get("agent_id")),
                "error": t.get("error"),
                "finished_at": t.get("finished_at") or t.get("updated_at"),
                "created_at": t.get("created_at")}

    done_yesterday = []
    for t in tasks:
        if t.get("status") != "done":
            continue
        dt = parse_iso(t.get("finished_at") or t.get("updated_at"), tz)
        if dt and dt.astimezone(tz).date() == yesterday:
            done_yesterday.append(brief(t))
    done_yesterday.sort(key=lambda x: x["id"])
    blocked = [brief(t) for t in tasks if t.get("status") == "blocked"]
    queued = [brief(t) for t in tasks if t.get("status") == "queued"]
    pending = [brief(t) for t in tasks if t.get("status") == "pending_approval"]
    todo = [{"id": c["id"], "title": c.get("title"), "channel_id": c.get("channel_id"),
             "status": c.get("status")} for c in checklist if c.get("status") == "todo"]

    def lines(items: list[dict], empty: str, fmt) -> list[str]:
        return [fmt(i) for i in items] or [f"- {empty}"]

    text = "\n".join([
        f"📰 每日战报（{ref.isoformat()}）",
        f"【昨日完成 {len(done_yesterday)}】",
        *lines(done_yesterday, "无", lambda i: f"- #{i['id']} {i['title']}"
               + (f"（{i['agent_name']}）" if i["agent_name"] else "")),
        f"【阻塞 {len(blocked)}】",
        *lines(blocked, "无", lambda i: f"- #{i['id']} {i['title']}"
               + (f"：{i['error']}" if i["error"] else "")),
        f"【今日待办 {len(todo) + len(queued)}】",
        *lines(todo, "清单无待办", lambda i: f"- 📌 {i['title']}"),
        *lines(queued, "无排队任务", lambda i: f"- 🕐 #{i['id']} {i['title']}"),
        f"【待审批 {len(pending)}】",
        *lines(pending, "无", lambda i: f"- ⏳ #{i['id']} {i['title']}"),
    ])
    return {"date": ref.isoformat(),
            "yesterday": {"date": yesterday.isoformat(),
                          "count": len(done_yesterday), "tasks": done_yesterday},
            "blocked": blocked,
            "today_todo": {"checklist": todo, "queued": queued,
                           "count": len(todo) + len(queued)},
            "pending_approval": pending,
            "text": text}


# ---------------------------------------------------------------- OPC 第3批纯函数
LEDGER_KINDS = {"income", "cost"}
NOTIFY_EVENTS = ("done", "blocked", "pending_approval")
NOTIFY_FORMATS = {"feishu", "wecom", "generic"}
NOTIFY_EVENT_LABEL = {"done": "✅ 任务完成", "blocked": "⚠ 任务阻塞",
                      "pending_approval": "⏳ 任务待审批", "test": "🔔 通知测试"}


def _money(v: Any) -> float:
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def compute_business_summary(channels: list[dict], tasks: list[dict],
                             ledger: list[dict], month: str) -> dict:
    """经营看板汇总：本月（entry_date 前缀 YYYY-MM）收支 + 每频道任务四类计数。
    待办=queued/pending_approval，进行中=claimed/running/review（待验收仍在推进），
    已完成=done，阻塞=blocked；failed/cancelled 不计。channel_id 为空的账目进 unassigned，
    但仍计入本月总收入/成本/净额。"""
    def blank():
        return {"income": 0.0, "cost": 0.0, "net": 0.0}
    rows = {}
    for c in channels:
        rows[c["id"]] = {"channel_id": c["id"], "name": c.get("name"),
                         "icon": c.get("icon") or "", **blank(),
                         "tasks": {"todo": 0, "doing": 0, "done": 0, "blocked": 0}}
    unassigned = blank()
    total = blank()
    for e in ledger:
        if not str(e.get("entry_date") or "").startswith(month):
            continue
        kind = e.get("kind")
        if kind not in LEDGER_KINDS:
            continue
        amt = _money(e.get("amount"))
        bucket = rows.get(e.get("channel_id"))
        target = bucket if bucket is not None else unassigned
        target[kind] = _money(target[kind] + amt)
        total[kind] = _money(total[kind] + amt)
    status_bucket = {"queued": "todo", "pending_approval": "todo",
                     "claimed": "doing", "awaiting_pmo": "doing", "running": "doing", "review": "doing",
                     "done": "done", "blocked": "blocked"}
    for t in tasks:
        row = rows.get(t.get("channel_id"))
        b = status_bucket.get(t.get("status"))
        if row is not None and b:
            row["tasks"][b] += 1
    for bucket in [*rows.values(), unassigned, total]:
        bucket["net"] = _money(bucket["income"] - bucket["cost"])
    return {"month": month, "income": total["income"], "cost": total["cost"],
            "net": total["net"], "channels": list(rows.values()),
            "unassigned": unassigned}


def normalize_notify_settings(raw: Any) -> dict:
    """归一通知设置：{webhook_url, format, events:{done/blocked/pending_approval: bool}}。
    events 也接受列表（勾选的事件名）；format 不合法回退 generic；默认三事件全开。"""
    raw = raw if isinstance(raw, dict) else {}
    fmt = str(raw.get("format") or "generic").strip().lower()
    if fmt not in NOTIFY_FORMATS:
        fmt = "generic"
    ev_raw = raw.get("events")
    events = {}
    for name in NOTIFY_EVENTS:
        if isinstance(ev_raw, dict):
            events[name] = bool(ev_raw.get(name, True))
        elif isinstance(ev_raw, (list, tuple, set)):
            events[name] = name in ev_raw
        else:
            events[name] = True
    return {"webhook_url": str(raw.get("webhook_url") or "").strip(),
            "format": fmt, "events": events}


def mask_webhook_url(url: str) -> str:
    """脱敏显示：只留 scheme://host，路径/查询（常含令牌）一律遮掉。"""
    u = (url or "").strip()
    if not u:
        return ""
    from urllib.parse import urlparse
    parsed = urlparse(u)
    if parsed.scheme and parsed.hostname:
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{parsed.hostname}{port}/***"
    return "***已配置***"


def build_notify_payload(fmt: str, event: str, title: str, text: str) -> dict:
    """三种 webhook 格式的请求体。飞书/企微是纯文本消息，generic 带 event/title/text。"""
    body_text = f"{title}\n{text}" if text and text != title else title
    if fmt == "feishu":
        return {"msg_type": "text", "content": {"text": body_text}}
    if fmt == "wecom":
        return {"msgtype": "text", "text": {"content": body_text}}
    return {"event": event, "title": title, "text": text}


def notify_text_for_task(event: str, task: dict,
                         channel_name: Optional[str] = None) -> tuple[str, str]:
    label = NOTIFY_EVENT_LABEL.get(event, event)
    title = f"{label}：#{task.get('id')} {task.get('title') or ''}".strip()
    lines = []
    if channel_name:
        lines.append(f"频道：{channel_name}")
    detail = ""
    if event == "done":
        detail = (task.get("result") or "").strip()
    elif event == "blocked":
        detail = (task.get("error") or "").strip()
    if detail:
        lines.append(detail[:500])
    return title, "\n".join(lines)


def post_webhook(url: str, payload: dict) -> int:
    """同步发一条 webhook，返回 HTTP 状态码；异常向上抛（调用方决定记日志/报错）。"""
    resp = httpx.post(url, json=payload, timeout=10, verify=tls_verify(url))
    return resp.status_code



def pub_schedule(r: dict, channel_name: Optional[str] = None,
                 agent_name: Optional[str] = None) -> dict:
    return {"id": r["id"], "title": r["title"], "body": r.get("body") or "",
            "channel_id": r["channel_id"], "channel_name": channel_name,
            "agent_id": r.get("agent_id"), "agent_name": agent_name,
            "cron_kind": r["cron_kind"], "run_at": r.get("run_at"),
            "time_of_day": r.get("time_of_day"), "weekday": r.get("weekday"),
            "enabled": bool(r["enabled"]), "last_run_at": r.get("last_run_at"),
            "next_run_at": r.get("next_run_at"),
            "created_at": r.get("created_at"), "updated_at": r.get("updated_at")}


ACTIVE_TASK_STATUSES = ("queued", "pending_approval", "claimed", "awaiting_pmo", "running", "review")

def pub_checklist(db: DB, r: dict) -> dict:
    """清单项 + 关联最近任务（号/状态/标题），供看板卡片显示。"""
    out = dict(r)
    t = db.one("SELECT id,status,title,updated_at FROM tasks WHERE checklist_id=? ORDER BY id DESC LIMIT 1",
               (r["id"],))
    out["last_task_id"] = t["id"] if t else None
    out["last_task_status"] = t["status"] if t else None
    out["last_task_title"] = t["title"] if t else None
    return out

def sync_checklist_status(db: DB, checklist_id) -> bool:
    """清单 doing 但已无未结束关联任务（完成/取消/失败/阻塞/删除）时自动回待办。"""
    if not checklist_id:
        return False
    item = db.one("SELECT id,status FROM checklist WHERE id=?", (checklist_id,))
    if not item or item["status"] != "doing":
        return False
    ph = ",".join("?" * len(ACTIVE_TASK_STATUSES))
    active = db.one(f"SELECT COUNT(*) c FROM tasks WHERE checklist_id=? AND status IN ({ph})",
                    (checklist_id, *ACTIVE_TASK_STATUSES))
    if active and active["c"]:
        return False
    db.x("UPDATE checklist SET status='todo',updated_at=? WHERE id=?", (now_iso(), checklist_id))
    return True

def pub_task_type(db: DB, r: dict) -> dict:
    agent_name = None
    if r.get("default_agent_id"):
        a = db.one("SELECT name FROM agents WHERE id=?", (r["default_agent_id"],))
        agent_name = a["name"] if a else None
    return {"id": r["id"], "name": r["name"], "icon": r.get("icon") or "",
            "default_agent_id": r.get("default_agent_id"),
            "default_agent_name": agent_name,
            "channel_id": r.get("channel_id"), "sort": r.get("sort") or 0,
            "enabled": bool(r.get("enabled", 1))}


RACE_STAGE_LABELS = {
    "plan_a": "方案 A", "plan_b": "方案 B",
    "critique_a": "A 挑 B 的错", "critique_b": "B 挑 A 的错",
    "synth": "合成", "verify": "独立验收",
}
RACE_PHASE_LABELS = {
    "plan": "双方案", "critique": "互挑错", "synth": "合成",
    "verify": "独立验收", "done": "已完成", "failed": "已停在失败阶段",
    "pending": "待批准",
}


def race_config(r: dict) -> dict:
    cfg = jload(r.get("race"), {})
    return cfg if isinstance(cfg, dict) and cfg.get("enabled") else {}


def pub_task(db: DB, r: dict, detail: bool = False) -> dict:
    agent_name = None
    if r.get("agent_id"):
        a = db.one("SELECT name FROM agents WHERE id=?", (r["agent_id"],))
        agent_name = a["name"] if a else None
    type_name = None
    if r.get("type_id"):
        trow = db.one("SELECT name FROM task_types WHERE id=?", (r["type_id"],))
        type_name = trow["name"] if trow else None
    t = {"id": r["id"], "channel_id": r["channel_id"], "title": r["title"], "body": r["body"],
         "tags": jload(r["tags"], []), "priority": r["priority"], "assign_mode": r["assign_mode"],
         "status": r["status"], "agent_id": r["agent_id"], "agent_name": agent_name,
         "parent_id": r.get("parent_id"), "result": r["result"], "error": r["error"],
         "created_at": r["created_at"], "updated_at": r["updated_at"],
         "claimed_at": r["claimed_at"], "finished_at": r["finished_at"],
         "attempts": r["attempts"], "needs_approval": bool(r["needs_approval"]),
         "checklist_id": r.get("checklist_id"),
         "reviewed_at": r.get("reviewed_at"),
         "handoff_path": r.get("handoff_path"),
         "type_id": r.get("type_id"), "type_name": type_name,
         "artifacts": jload(r.get("artifacts"), []), "attachments": jload(r.get("attachments"), []),
         "risk_note": risk_note(r["title"], r["body"], bool(r["needs_approval"]))
         if (r["needs_approval"] or r["status"] == "pending_approval") else None}
    _race = race_config(r)
    t["race"] = ({"enabled": True, "stage": _race.get("stage") or "pending",
                  "stage_label": RACE_PHASE_LABELS.get(
                      _race.get("stage") or "pending", _race.get("stage")),
                  "failed_stage": _race.get("failed_stage"),
                  "verdict": _race.get("verdict")}
                 if _race else None)
    t["race_stage"] = r.get("race_stage")
    if r["status"] in ("awaiting_pmo", "queued", "pending_approval", "claimed"):
        ref = r.get("updated_at") if r["status"] == "awaiting_pmo" else r.get("created_at")
        t["waiting_seconds"] = _age_seconds(ref)
        t["waiting_overdue"] = bool(
            r["status"] == "awaiting_pmo" and (t["waiting_seconds"] or 0) > AWAITING_ALERT_SECONDS)
    else:
        t["waiting_seconds"] = None
        t["waiting_overdue"] = False
    # 每任务成本账：耗时口径——有认领时间按「认领→完成」，否则「创建→完成」；
    # 未完成按到当前时刻（duration_final=False）。token/额度用量只透传产物里
    # 已记录的 usage，没有就不给（None），不编造。
    start_raw, basis = (r.get("claimed_at"), "claimed_to_finished") \
        if r.get("claimed_at") else (r.get("created_at"), "created_to_finished")
    start_dt = parse_iso(start_raw)
    end_dt = parse_iso(r.get("finished_at"))
    if start_dt is not None:
        end_ref = end_dt or datetime.now(timezone.utc)
        t["duration_seconds"] = max(0, int((end_ref - start_dt).total_seconds()))
        t["duration_basis"] = basis
        t["duration_final"] = end_dt is not None
    else:
        t["duration_seconds"] = None
        t["duration_basis"] = None
        t["duration_final"] = False
    usage = None
    for a in t["artifacts"]:
        if isinstance(a, dict) and isinstance(a.get("usage"), dict) and a["usage"]:
            usage = {k: v for k, v in a["usage"].items()
                     if isinstance(v, (int, float)) and not isinstance(v, bool)}
            break
    t["usage"] = usage or None
    if detail:
        if _race:
            stages = []
            for c in db.q("SELECT * FROM tasks WHERE parent_id=? AND race_stage IS NOT NULL"
                          " ORDER BY id", (r["id"],)):
                ca = db.one("SELECT name FROM agents WHERE id=?", (c["agent_id"],)) \
                    if c.get("agent_id") else None
                stages.append({
                    "stage": c["race_stage"],
                    "stage_label": RACE_STAGE_LABELS.get(c["race_stage"], c["race_stage"]),
                    "task_id": c["id"], "agent_id": c.get("agent_id"),
                    "agent_name": ca["name"] if ca else None,
                    "status": c["status"], "result": c.get("result"),
                    "error": c.get("error"),
                    "created_at": c.get("created_at"),
                    "finished_at": c.get("finished_at")})
            t["race"] = {**t["race"], "agents": _race.get("agents") or {},
                         "stages": stages,
                         "mechanical": _race.get("mechanical")}
        t["events"] = db.q("SELECT id,kind,detail,created_at FROM task_events WHERE task_id=? ORDER BY id",
                           (r["id"],))
        t["steers"] = db.q("SELECT id,content,state,channel,note,created_at,delivered_at"
                           " FROM task_steers WHERE task_id=? ORDER BY id", (r["id"],))
    return t


def pub_message(r: dict) -> dict:
    return {"id": r["id"], "channel_id": r["channel_id"], "author_type": r["author_type"],
            "author_id": r["author_id"], "author_name": r["author_name"],
            "body": r["body"], "created_at": r["created_at"], "attachments": jload(r.get("attachments"), [])}


# ---------------------------------------------------------------- request models
class SetupIn(BaseModel):
    password: str

class LoginIn(BaseModel):
    password: str

class GuestIn(BaseModel):
    ttl_hours: float = 24  # 访客只读登录有效期（小时），上限 72

class ChannelIn(BaseModel):
    name: str
    icon: str = ""
    default_tags: list[str] = Field(default_factory=list)
    skill_ids: list[int] = []
    default_agent_id: Optional[int] = None

class ChannelPatch(BaseModel):
    name: Optional[str] = None
    icon: Optional[str] = None
    default_tags: Optional[list[str]] = None
    sort: Optional[int] = None
    skill_ids: Optional[list[int]] = None
    default_agent_id: Optional[int] = None  # 0 = 清除默认成员

class AgentIn(BaseModel):
    name: str
    adapter: str
    role: str = ""
    tags: list[str] = Field(default_factory=list)
    concurrency: int = 1
    weight: float = 1.0
    enabled: bool = False
    config: dict = Field(default_factory=dict)

class TierIn(BaseModel):
    tier: str

class SlotIn(BaseModel):
    slot: str

class AgentPatch(BaseModel):
    name: Optional[str] = None
    adapter: Optional[str] = None
    role: Optional[str] = None
    tags: Optional[list[str]] = None
    concurrency: Optional[int] = None
    weight: Optional[float] = None
    enabled: Optional[bool] = None
    health: Optional[str] = None
    config: Optional[dict] = None

class ModelsIn(BaseModel):
    base_url: str
    api_key: str = ""
    agent_id: Optional[int] = None

class SkillIn(BaseModel):
    name: str
    description: str = ""
    content: str = ""

class ChecklistIn(BaseModel):
    title: str
    note: str = ""
    status: str = "todo"
    source: str = ""
    channel_id: Optional[int] = None

class ChecklistPatch(BaseModel):
    title: Optional[str] = None
    note: Optional[str] = None
    status: Optional[str] = None
    source: Optional[str] = None
    channel_id: Optional[int] = None

class ImportIn(BaseModel):
    text: str
    target: str = "checklist"  # checklist | tasks
    channel_id: Optional[int] = None
    source: str = "导入"

class MessageIn(BaseModel):
    body: str = ""
    attachments: list[dict] = Field(default_factory=list)

class TaskTypeIn(BaseModel):
    name: str
    icon: str = ""
    default_agent_id: Optional[int] = None
    channel_id: Optional[int] = None
    sort: Optional[int] = None
    enabled: bool = True

class TaskTypePatch(BaseModel):
    name: Optional[str] = None
    icon: Optional[str] = None
    default_agent_id: Optional[int] = None  # 0 = 清除默认执行者
    channel_id: Optional[int] = None  # 0 = 清除归属频道
    sort: Optional[int] = None
    enabled: Optional[bool] = None

class TaskIn(BaseModel):
    channel_id: Optional[int] = None  # 积木派单可不传：按类型归属频道或第一个频道
    type_id: Optional[int] = None
    title: str
    body: str = ""
    tags: list[str] = Field(default_factory=list)
    priority: int = 1
    assign_mode: str = "auto"
    attachments: list[dict] = Field(default_factory=list)
    auto_accept: bool = False
    skill_ids: list[int] = []
    use_channel_default: bool = True
    checklist_id: Optional[int] = None  # 清单下发防重：同清单同标题已有未结束任务则拒绝
    ledger_only: bool = False  # 台账卡：只记账不派发（聊天里已派活，PMO 回写进度/结果）
    race: bool = False  # Race 对抗模式（仅代码开发类）：双方案→互挑错→合成→独立验收
    race_agent_ids: list[int] = []  # 两个方案执行者 [A, B]
    race_synth_agent_id: Optional[int] = None  # 合成执行者，缺省容器智能体
    race_verify_agent_id: Optional[int] = None  # 验收执行者，缺省自动挑（尽量独立于合成者）

    @field_validator("priority", mode="before")
    @classmethod
    def _priority_from_str(cls, v):
        # 前端发送 low|normal|high|urgent，统一映射为整数存库
        if isinstance(v, str):
            return {"low": 0, "normal": 1, "high": 2, "urgent": 3}.get(v.lower(), 1)
        return v
    agent_id: Optional[int] = None
    needs_approval: bool = False

class OpinionIn(BaseModel):
    opinion: str = ""

class RerouteIn(BaseModel):
    agent_id: Optional[int] = None

class SteerIn(BaseModel):
    content: str = ""

class SwitchIn(BaseModel):
    # 粘性会话：不传 agent_id = 默认锁原执行者续跑（不可用才需另选）
    agent_id: Optional[int] = None
    note: str = ""

class SnapshotIn(BaseModel):
    label: str = ""

class ReviewIn(BaseModel):
    action: str
    opinion: str = ""

class ArtifactReviewIn(BaseModel):
    action: str  # confirm 确认交付 | return 打回重做 | peer 转交评审
    opinion: str = ""
    agent_id: Optional[int] = None  # peer 时的评审执行者

class HeartbeatIn(BaseModel):
    stage: str = ""

class ProgressIn(BaseModel):
    stage: str = ""
    log: str = ""

class CompleteIn(BaseModel):
    result: str = ""
    artifact_urls: list[str] = Field(default_factory=list)

class ReasonIn(BaseModel):
    reason: str = ""

class MemoryIn(BaseModel):
    title: str
    content: str = ""
    channel_id: Optional[int] = None

class PlanIn(BaseModel):
    goal: str
    channel_id: Optional[int] = None
    agent_id: Optional[int] = None

class PlanItemIn(BaseModel):
    title: str
    body: str = ""
    assignee_hint: str = ""
    acceptance: str = ""
    agent_id: Optional[int] = None

class PlanConfirmIn(BaseModel):
    channel_id: int
    goal: str = ""
    items: list[PlanItemIn] = Field(default_factory=list)

class ScheduleIn(BaseModel):
    title: str
    body: str = ""
    channel_id: int
    agent_id: Optional[int] = None
    cron_kind: str = "daily"  # once | daily | weekly
    run_at: Optional[str] = None
    time_of_day: Optional[str] = None
    time: Optional[str] = None  # time_of_day 别名
    weekday: Optional[int] = None  # 0=周一 … 6=周日
    enabled: bool = True

class SchedulePatch(BaseModel):
    title: Optional[str] = None
    body: Optional[str] = None
    channel_id: Optional[int] = None
    agent_id: Optional[int] = None  # 传 null 清除（改自动认领）
    cron_kind: Optional[str] = None
    run_at: Optional[str] = None
    time_of_day: Optional[str] = None
    time: Optional[str] = None
    weekday: Optional[int] = None
    enabled: Optional[bool] = None


class LedgerIn(BaseModel):
    channel_id: Optional[int] = None
    kind: str  # income | cost
    amount: float
    note: str = ""
    entry_date: Optional[str] = None  # YYYY-MM-DD，缺省今天（本地时区）

class LedgerPatch(BaseModel):
    channel_id: Optional[int] = None  # 传 null 清除归属
    kind: Optional[str] = None
    amount: Optional[float] = None
    note: Optional[str] = None
    entry_date: Optional[str] = None

class VideoQuotaSettingsIn(BaseModel):
    quota_url: Optional[str] = None  # 省略=保留；空串=清除
    admin_key: Optional[str] = None  # 省略/空=保留已存；只存不回显


class NotifySettingsIn(BaseModel):
    webhook_url: Optional[str] = None  # 省略=保留已配置；空串=清除
    format: Optional[str] = None  # feishu | wecom | generic
    events: Optional[Any] = None  # {done:bool,...} 或勾选事件名列表


# ---------------------------------------------------------------- app factory
def create_app(data_dir: Optional[str] = None) -> FastAPI:
    data_dir = data_dir or os.environ.get("DATA_DIR", "/data")
    lease_seconds = int(os.environ.get("LEASE_SECONDS", "1800"))
    db = DB(data_dir)
    for tbl in ("messages", "tasks"):
        cols = [r["name"] for r in db.q(f"PRAGMA table_info({tbl})")]
        if "attachments" not in cols:
            db.x(f"ALTER TABLE {tbl} ADD COLUMN attachments TEXT DEFAULT '[]'")
    if "auto_accept" not in [r["name"] for r in db.q("PRAGMA table_info(tasks)")]:
        db.x("ALTER TABLE tasks ADD COLUMN auto_accept INTEGER DEFAULT 0")
    for tbl in ("channels", "tasks"):
        if "skill_ids" not in [r["name"] for r in db.q(f"PRAGMA table_info({tbl})")]:
            db.x(f"ALTER TABLE {tbl} ADD COLUMN skill_ids TEXT DEFAULT '[]'")
    if "default_agent_id" not in [r["name"] for r in db.q("PRAGMA table_info(channels)")]:
        db.x("ALTER TABLE channels ADD COLUMN default_agent_id INTEGER")
    if "channel_id" not in [r["name"] for r in db.q("PRAGMA table_info(checklist)")]:
        db.x("ALTER TABLE checklist ADD COLUMN channel_id INTEGER")
    if "checklist_id" not in [r["name"] for r in db.q("PRAGMA table_info(tasks)")]:
        db.x("ALTER TABLE tasks ADD COLUMN checklist_id INTEGER")
    if "type_id" not in [r["name"] for r in db.q("PRAGMA table_info(tasks)")]:
        db.x("ALTER TABLE tasks ADD COLUMN type_id INTEGER")
    task_cols = [r["name"] for r in db.q("PRAGMA table_info(tasks)")]
    if "race" not in task_cols:
        db.x("ALTER TABLE tasks ADD COLUMN race TEXT DEFAULT ''")
    if "race_stage" not in task_cols:
        db.x("ALTER TABLE tasks ADD COLUMN race_stage TEXT")
    task_cols = [r["name"] for r in db.q("PRAGMA table_info(tasks)")]
    if "reviewed_at" not in task_cols:
        db.x("ALTER TABLE tasks ADD COLUMN reviewed_at TEXT")
    if "handoff_path" not in task_cols:
        db.x("ALTER TABLE tasks ADD COLUMN handoff_path TEXT")
    sess_cols = [r["name"] for r in db.q("PRAGMA table_info(sessions)")]
    if "role" not in sess_cols:
        db.x("ALTER TABLE sessions ADD COLUMN role TEXT DEFAULT 'leader'")
    if "expires_at" not in sess_cols:
        db.x("ALTER TABLE sessions ADD COLUMN expires_at TEXT")
    seed(db)
    seed_task_types(db)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(lease_patrol())
        yield
        task.cancel()

    app = FastAPI(title="Magnet Legion Workbench", version=__version__, lifespan=lifespan)
    # PC/安卓壳是跨源请求（壳内 origin 与后端不同），必须放行 CORS，否则 App 连不上且无报错
    from fastapi.middleware.cors import CORSMiddleware
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                       allow_headers=["*"])
    app.state.db = db
    durable = DurableStore(data_dir)
    app.state.durable = durable
    app.state.subscribers: set[asyncio.Queue] = set()

    # ---------- helpers ----------
    def publish(event: str, data: dict) -> None:
        for q in list(app.state.subscribers):
            try:
                q.put_nowait((event, data))
            except Exception:
                pass

    def add_message(channel_id: int, author_type: str, author_id: Optional[int],
                    author_name: str, body: str, attachments: Optional[list] = None) -> dict:
        mid = db.x("INSERT INTO messages(channel_id,author_type,author_id,author_name,body,attachments,created_at)"
                   " VALUES(?,?,?,?,?,?,?)", (channel_id, author_type, author_id, author_name, body,
                                              json.dumps(attachments or []), now_iso()))
        msg = pub_message(db.one("SELECT * FROM messages WHERE id=?", (mid,)))
        publish("message.created", msg)
        return msg

    def add_event(task_id: int, kind: str, detail: str = "") -> None:
        db.x("INSERT INTO task_events(task_id,kind,detail,created_at) VALUES(?,?,?,?)",
             (task_id, kind, detail[:2000], now_iso()))
        # 互联任务事件镜像进 durable 日志（日志即真相），失败不阻塞主流程
        try:
            row = db.one("SELECT t.title, t.channel_id, a.adapter, a.name agent_name"
                         " FROM tasks t LEFT JOIN agents a ON a.id=t.agent_id WHERE t.id=?",
                         (task_id,))
            if row and row["adapter"] == "muse_network":
                durable.mirror_event(task_id, kind, row["agent_name"] or "",
                                     {"detail": detail[:500], "title": row["title"],
                                      "channel_id": row["channel_id"]})
        except Exception:
            pass


    # ---------- 中途追加指令 steer ----------
    # 送达口径（诚实标注，绝不假装送达）：
    # - 任务还没开工（queued）：并入需求正文，开工即生效 → delivered
    # - container_agent：步进前轮询 /api/agent/tasks/{id}/steers 取走并注入
    #   下一步上下文，取走才算 delivered（回执）
    # - 其余执行者（同步对话/媒体/互联/中转/桥/webhook）：本轮无法中途注入，
    #   先 recorded 待执行者查看；重派/续跑/退回重做时随新一轮派发带入并标 delivered
    def pending_steers(task_id: int) -> list[dict]:
        return db.q("SELECT * FROM task_steers WHERE task_id=? AND state='recorded'"
                    " ORDER BY id", (task_id,))

    def mark_steers_delivered(task_id: int, channel: str, note: str,
                              steer_ids: Optional[list] = None) -> int:
        rows = pending_steers(task_id)
        if steer_ids is not None:
            rows = [r for r in rows if r["id"] in steer_ids]
        for r in rows:
            db.x("UPDATE task_steers SET state='delivered',channel=?,note=?,"
                 "delivered_at=? WHERE id=?", (channel, note, now_iso(), r["id"]))
            add_event(task_id, "steer_delivered",
                      f"追加指令已送达（{note}）：{r['content'][:200]}")
        return len(rows)

    def steer_context(task_id: int, channel: str, note: str) -> str:
        """新一轮派发时把未送达 steer 拼进需求并标 delivered；无则空串。"""
        rows = pending_steers(task_id)
        if not rows:
            return ""
        text = "\n\n【中途追加指令（请按此纠偏，优先级高于原需求冲突处）】\n" + \
            "\n".join(f"- {r['content']}" for r in rows)
        mark_steers_delivered(task_id, channel, note)
        return text

    # ---------- 对外通知（webhook） ----------
    def get_notify_settings() -> dict:
        row = db.one("SELECT value FROM settings WHERE key='notify'")
        return normalize_notify_settings(jload(row["value"], {}) if row else {})

    def save_notify_settings(cfg: dict) -> dict:
        cfg = normalize_notify_settings(cfg)
        db.x("INSERT INTO settings(key,value) VALUES('notify',?)"
             " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
             (json.dumps(cfg),))
        return cfg

    def pub_notify_settings(cfg: dict) -> dict:
        url = cfg.get("webhook_url") or ""
        return {"configured": bool(url), "webhook_url_masked": mask_webhook_url(url),
                "format": cfg.get("format") or "generic",
                "events": cfg.get("events") or {}}

    def send_notify(event: str, title: str, text: str) -> bool:
        """按已存设置发一条；未配置/事件未勾选返回 False。失败只记日志不抛。"""
        cfg = get_notify_settings()
        url = cfg["webhook_url"]
        if not url:
            return False
        if event in NOTIFY_EVENTS and not cfg["events"].get(event, True):
            return False
        try:
            status = post_webhook(url, build_notify_payload(cfg["format"], event, title, text))
            if status >= 400:
                logger.warning("notify webhook %s returned HTTP %s", event, status)
                return False
            return True
        except Exception as e:  # noqa: BLE001 - 通知失败绝不阻塞任务流转
            logger.warning("notify webhook %s failed: %s", event, type(e).__name__)
            return False

    def schedule_notify(event: str, task: dict) -> None:
        """异步推送：有事件循环走 create_task(to_thread)，否则起守护线程。"""
        if event not in NOTIFY_EVENTS:
            return
        ch = db.one("SELECT name FROM channels WHERE id=?", (task.get("channel_id"),))
        title, text = notify_text_for_task(event, task, ch["name"] if ch else None)
        def _run():
            send_notify(event, title, text)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.create_task(asyncio.to_thread(_run))
        else:
            threading.Thread(target=_run, daemon=True, name=f"notify-{event}").start()

    def get_task(task_id: int) -> dict:
        r = db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not r:
            raise HTTPException(404, "task not found")
        return r

    def finish_status(task_id: int) -> str:
        t = get_task(task_id)
        if t.get("auto_accept"):
            return "done"
        a = db.one("SELECT config FROM agents WHERE id=?", (t["agent_id"],)) if t.get("agent_id") else None
        if a and jload(a["config"], {}).get("auto_accept"):
            return "done"
        return "review"

    def set_task(task_id: int, **fields: Any) -> dict:
        prev = db.one("SELECT status FROM tasks WHERE id=?", (task_id,))
        # 已转交（superseded）的原卡冻结：原执行者迟到的完成/失败/进度回调
        # 不得覆盖转交标记，防与续跑任务重复执行、重复交付。
        if prev and prev["status"] == "superseded" and fields.get("status") \
                and fields["status"] != "superseded":
            return get_task(task_id)
        fields["updated_at"] = now_iso()
        if fields.get("status") == "done" and not fields.get("finished_at"):
            fields["finished_at"] = fields["updated_at"]
        cols = ",".join(f"{k}=?" for k in fields)
        db.x(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))
        r = get_task(task_id)
        if fields.get("status") in ("done", "review"):
            # 公司记忆自动沉淀（source_task_id 去重，重复进入只更新同一条）
            try:
                record_task_memory(db, r)
            except Exception:
                pass
        if fields.get("status") in ("done", "cancelled", "failed", "blocked"):
            try:
                if sync_checklist_status(db, r.get("checklist_id")):
                    publish("checklist.updated", {"id": r.get("checklist_id")})
            except Exception:
                pass
        publish("task.updated", pub_task(db, r))
        # Race 子任务终态 → 推进父任务编排（race_advance 定义在下方，
        # 调用时已就绪；幂等+锁，重复触发不会重复建阶段）
        if fields.get("status") in ("done", "review", "failed", "blocked",
                                    "cancelled") and r.get("race_stage") \
                and r.get("parent_id"):
            try:
                race_advance(r["parent_id"])
            except Exception:
                logger.exception("race advance failed parent=%s", r["parent_id"])
        new_status = fields.get("status")
        if new_status in NOTIFY_EVENTS and (not prev or prev["status"] != new_status):
            schedule_notify(new_status, r)
        return r

    def session_of(authorization: str) -> Optional[dict]:
        if not authorization.startswith("Bearer "):
            return None
        row = db.one("SELECT * FROM sessions WHERE token_hash=?",
                     (token_hash(authorization[7:]),))
        if not row:
            return None
        if row.get("expires_at") and row["expires_at"] <= now_iso():
            db.x("DELETE FROM sessions WHERE token_hash=?", (row["token_hash"],))
            return None
        return row

    def _service_token_ok(authorization: str) -> bool:
        """可选服务令牌（LEGION_SERVICE_TOKEN，默认未设置=关闭）：
        供外部台账/自动化脚本以 leader 身份调用 API，值只放部署机 .env。"""
        expected = os.environ.get("LEGION_SERVICE_TOKEN", "").strip()
        if not expected or not authorization.startswith("Bearer "):
            return False
        return hmac.compare_digest(authorization[7:].strip(), expected)

    def require_auth(request: Request, authorization: str = Header(default="")) -> None:
        if _service_token_ok(authorization):
            return
        row = session_of(authorization)
        if not row:
            raise HTTPException(401, "unauthorized")
        # 访客只读：一切写操作后端硬拦截（改成员/删任务/下发/审批等全挡）
        if (row.get("role") or "leader") == "guest" and request.method not in ("GET", "HEAD"):
            raise HTTPException(403, "访客只读账号，不能修改")

    def require_leader(authorization: str = Header(default="")) -> None:
        if _service_token_ok(authorization):
            return
        row = session_of(authorization)
        if not row or (row.get("role") or "leader") != "leader":
            raise HTTPException(403, "仅总领导可操作")

    def require_overview_auth(request: Request,
                              authorization: str = Header(default="")) -> None:
        """内网免登录模式鉴权：LEGION_OVERVIEW_PUBLIC=1 时免登录（仅建议内网部署
        打开，公开镜像默认关闭），覆盖总览/类型/成员列表/积木建任务/拍板；
        否则与普通接口一样需要登录/服务令牌。"""
        if os.environ.get("LEGION_OVERVIEW_PUBLIC", "").strip() in ("1", "true", "yes"):
            return
        require_auth(request, authorization)

    def require_agent(x_agent_token: str = Header(default="")) -> dict:
        if not x_agent_token:
            raise HTTPException(401, "missing X-Agent-Token")
        a = db.one("SELECT * FROM agents WHERE token_hash=?", (token_hash(x_agent_token),))
        if not a:
            raise HTTPException(401, "invalid agent token")
        return a

    # ---------- routing ----------
    def required_tags(task: dict) -> list[str]:
        tags = jload(task["tags"], [])
        if tags:
            return tags
        ch = db.one("SELECT default_tags FROM channels WHERE id=?", (task["channel_id"],))
        return jload(ch["default_tags"], []) if ch else []

    def task_wanted_slot(task: dict) -> str:
        type_name = None
        if task.get("type_id"):
            trow = db.one("SELECT name FROM task_types WHERE id=?",
                          (task["type_id"],))
            type_name = trow["name"] if trow else None
        return batch4_mod.type_slot(type_name, jload(task.get("tags"), []))

    def task_sensitive(task: dict) -> bool:
        return bool(batch4_mod.sensitive_hits(
            f"{task.get('title') or ''}\n{task.get('body') or ''}"))

    def score_agent(agent: dict, req: list[str],
                    wanted_slot: str = "flex",
                    sensitive: bool = False) -> Optional[float]:
        """能力硬匹配：有要求标签时必须至少命中一个（对应槽位成员视为
        命中本类活）；分槽优先对应槽位；敏感任务备用成员直接出局。"""
        if not agent["enabled"] or agent["health"] in ("offline", "unhealthy"):
            return None
        # 互联成员靠 PMO 网关转发，不参与自动认领（@指定/频道默认不受限）
        if agent["adapter"] == "muse_network":
            return None
        running = db.one("SELECT COUNT(*) c FROM tasks WHERE agent_id=? AND status IN ('claimed','awaiting_pmo','running')",
                         (agent["id"],))["c"]
        if running >= max(1, agent["concurrency"]):
            return None
        tags = set(jload(agent["tags"], []))
        # 媒体成员不抢普通任务：自动认领时须任务标签命中其媒体标签（@指定不受限）
        if agent["adapter"] in ("openai_video", "openai_image", "code_render"):
            media = {"video", "image", "视频", "生图", "图片", "media-gen"}
            if not (set(req) & media):
                return None
        slot = batch4_mod.agent_slot(jload(agent.get("config"), {}))
        if sensitive and agent_tier(agent) == "backup":
            return None  # 脱敏红线：敏感任务不回退备用
        if req:
            hit = len(tags & set(req))
            if hit == 0 and not (wanted_slot != "flex" and slot == wanted_slot):
                return None
            coverage = hit / len(req) if hit else 0.5
        else:
            coverage = 0.5
        hist = db.one("SELECT SUM(status='done') d, SUM(status='failed') f FROM tasks WHERE agent_id=?",
                      (agent["id"],))
        done, failed = hist["d"] or 0, hist["f"] or 0
        success = (done / (done + failed)) if (done + failed) else 0.5
        health_bonus = 10 if agent["health"] == "online" else 3
        return (coverage * 50 + float(agent["weight"]) * 10 + success * 20
                + health_bonus - running * 2
                + batch4_mod.slot_bonus(wanted_slot, slot))

    def eligible_agents(task: dict, exclude: set[int]) -> list[tuple[float, dict]]:
        req = required_tags(task)
        wanted = task_wanted_slot(task)
        sensitive = task_sensitive(task)
        scored = []
        for a in db.q("SELECT * FROM agents"):
            if a["id"] in exclude:
                continue
            s = score_agent(a, req, wanted, sensitive)
            if s is not None:
                scored.append((s, a))
        scored.sort(key=lambda x: -x[0])
        return scored

    def assign(task: dict, agent: dict) -> dict:
        attempted = jload(task["attempted"], [])
        if agent["id"] not in attempted:
            attempted.append(agent["id"])
        r = set_task(task["id"], status="claimed", agent_id=agent["id"],
                     claimed_at=now_iso(), last_heartbeat=now_iso(), error=None,
                     attempts=task["attempts"] + 1, attempted=json.dumps(attempted))
        add_event(task["id"], "claimed", f"认领：{agent['name']}")
        add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                    f"接单 ✅ 「{task['title']}」交给我（{agent['role'] or agent['adapter']}）")
        return r

    def backup_guard(task: dict, agent: dict) -> Optional[dict]:
        """脱敏红线守卫（派给备用执行者前最后一道）：
        强敏感直接拦下并明示原因（任务标阻塞，不派发）；
        弱密钥样式自动打码后再派。主力执行者不受影响。返回阻塞行或 None。"""
        if agent_tier(agent) != "backup":
            return None
        text = f"{task.get('title') or ''}\n{task.get('body') or ''}"
        reason = batch4_mod.backup_block_reason(text)
        if reason:
            add_event(task["id"], "backup_blocked", reason)
            add_message(task["channel_id"], "system", None, "系统",
                        f"🛡️ 任务「{task['title']}」未派给备用执行者"
                        f"「{agent['name']}」：{reason}")
            return set_task(task["id"], status="blocked", error=reason,
                            agent_id=agent["id"], last_heartbeat=now_iso())
        masked_body, changed_b = batch4_mod.mask_sensitive(task.get("body"))
        masked_title, changed_t = batch4_mod.mask_sensitive(task.get("title"))
        if changed_b or changed_t:
            set_task(task["id"], body=masked_body, title=masked_title)
            add_event(task["id"], "backup_masked",
                      "派给备用执行者前已自动脱敏（密钥样式打码）")
        return None

    def dispatch(task: dict, bg: Optional[BackgroundTasks] = None,
                 force_agent_id: Optional[int] = None) -> dict:
        """按 assign_mode 派发；返回更新后的任务行。执行走后台任务。"""
        def schedule(tid: int) -> None:
            if bg is not None:
                bg.add_task(execute_task, tid)
            else:
                try:
                    asyncio.get_running_loop().create_task(execute_task(tid))
                except RuntimeError:
                    # 同步端点/回调线程里没有事件循环：起线程跑，
                    # 否则派发了却永远不执行（Race 阶段推进靠这个）
                    threading.Thread(
                        target=lambda: asyncio.run(execute_task(tid)),
                        daemon=True, name=f"exec-{tid}").start()

        if force_agent_id is not None or task["assign_mode"] == "mention":
            aid = force_agent_id if force_agent_id is not None else task["agent_id"]
            agent = db.one("SELECT * FROM agents WHERE id=?", (aid,)) if aid else None
            if not agent:
                r = set_task(task["id"], status="queued", agent_id=None)
                add_message(task["channel_id"], "system", None, "系统",
                            f"任务「{task['title']}」指定的智能体不存在，已排队等待改派。")
                return r
            if not agent["enabled"] or agent["health"] in ("offline", "unhealthy"):
                r = set_task(task["id"], status="queued", agent_id=agent["id"])
                add_message(task["channel_id"], "system", None, "系统",
                            f"@{agent['name']} 当前未启用/离线，任务「{task['title']}」已挂起排队，请启用后改派。")
                return r
            blocked = backup_guard(task, agent)
            if blocked:
                return blocked
            r = assign(get_task(task["id"]), agent)
            schedule(r["id"])
            return r

        if task["assign_mode"] == "broadcast" and not task.get("parent_id"):
            cands = eligible_agents(task, exclude=set())
            if not cands:
                r = set_task(task["id"], status="queued")
                add_message(task["channel_id"], "system", None, "系统",
                            f"广播任务「{task['title']}」暂无合格成员（能力/启用/并发），已排队。")
                return r
            parent = set_task(task["id"], status="running")
            for _s, agent in cands:
                cid = db.x("INSERT INTO tasks(channel_id,title,body,tags,priority,assign_mode,status,"
                           "parent_id,needs_approval,created_at,updated_at) VALUES(?,?,?,?,?,'broadcast',"
                           "'queued',?,0,?,?)",
                           (task["channel_id"], task["title"], task["body"], task["tags"],
                            task["priority"], task["id"], now_iso(), now_iso()))
                if backup_guard(get_task(cid), agent):
                    continue
                child = assign(get_task(cid), agent)
                schedule(child["id"])
            add_message(task["channel_id"], "system", None, "系统",
                        f"广播任务「{task['title']}」已派给 {len(cands)} 位成员并行处理。")
            return get_task(parent["id"])

        # auto
        exclude = set(jload(task["attempted"], []))
        cands = eligible_agents(task, exclude=exclude)
        if not cands:
            r = set_task(task["id"], status="queued", agent_id=None)
            add_message(task["channel_id"], "system", None, "系统",
                        f"任务「{task['title']}」暂无合格成员认领（能力标签/启用/健康/并发），已排队等待。")
            return r
        blocked = backup_guard(task, cands[0][1])
        if blocked:
            return blocked
        r = assign(get_task(task["id"]), cands[0][1])
        schedule(r["id"])
        return r

    # ---------- Shadow 快照（代码类任务工作区） ----------
    def is_code_task(task: dict) -> bool:
        if task.get("type_id"):
            trow = db.one("SELECT name FROM task_types WHERE id=?",
                          (task["type_id"],))
            if trow:
                return trow["name"] == "代码开发"
        return "代码开发" in jload(task.get("tags"), [])

    def shadow_info(task: dict) -> dict:
        """详情页快照区可用性：非代码类/未配置工作区目录就不显示。"""
        if not is_code_task(task):
            return {"available": False, "reason": "非代码开发类任务，无工作区快照"}
        ws_root = os.environ.get("AGENT_WORKSPACE_DIR", "").strip()
        if not ws_root:
            return {"available": False,
                    "reason": "未配置容器智能体工作区目录（AGENT_WORKSPACE_DIR）"}
        target_id = task["id"]
        if race_config(task):
            synth = db.one("SELECT id FROM tasks WHERE parent_id=?"
                           " AND race_stage='synth' ORDER BY id DESC LIMIT 1",
                           (task["id"],))
            if synth:
                target_id = synth["id"]
        return {"available": True, "reason": None, "target_task_id": target_id,
                "keep": shadow_mod.KEEP}

    # ---------- Race 对抗模式编排 ----------
    # 父任务只编排不执行；阶段子任务（parent_id+race_stage）走正常派发，
    # 终态时 set_task 钩子调 race_advance 推进。任一阶段失败：父任务
    # 停在失败阶段标 blocked，不假装完成。红线父任务先审批，子任务在
    # 批准后才创建（子任务正文含原需求，不重复触发审批）。
    race_lock = threading.Lock()
    RACE_MEDIA_ADAPTERS = {"openai_video", "openai_image", "code_render"}
    RACE_OK = ("done", "review")
    RACE_BAD = ("failed", "blocked", "cancelled", "superseded")

    def race_agent_or_400(aid, what: str) -> dict:
        agent = db.one("SELECT * FROM agents WHERE id=?", (aid,)) if aid else None
        if not agent:
            raise HTTPException(400, f"Race {what}执行者不存在")
        if not agent["enabled"]:
            raise HTTPException(400, f"Race {what}执行者「{agent['name']}」未启用")
        if agent["adapter"] in RACE_MEDIA_ADAPTERS:
            raise HTTPException(
                400, f"Race {what}执行者「{agent['name']}」是媒体生成类，不能出代码方案")
        return agent

    def build_race_config(body: TaskIn) -> dict:
        ids = [int(x) for x in (body.race_agent_ids or []) if x]
        if len(ids) != 2 or ids[0] == ids[1]:
            raise HTTPException(400, "Race 需要选两个不同的方案执行者")
        a = race_agent_or_400(ids[0], "方案 A ")
        b = race_agent_or_400(ids[1], "方案 B ")
        container = db.one("SELECT * FROM agents WHERE adapter='container_agent'"
                           " AND enabled=1 ORDER BY id LIMIT 1")
        if body.race_synth_agent_id:
            synth = race_agent_or_400(body.race_synth_agent_id, "合成")
        else:
            synth = container or a
        if body.race_verify_agent_id:
            verify = race_agent_or_400(body.race_verify_agent_id, "验收")
        else:
            verify = next((x for x in (container, a, b)
                           if x and x["id"] != synth["id"]), synth)
        return {"enabled": True, "stage": "pending",
                "agents": {"a": a["id"], "b": b["id"],
                           "synth": synth["id"], "verify": verify["id"]},
                "agent_names": {"a": a["name"], "b": b["name"],
                                "synth": synth["name"],
                                "verify": verify["name"]}}

    def save_race(parent_id: int, cfg: dict) -> None:
        db.x("UPDATE tasks SET race=?,updated_at=? WHERE id=?",
             (json.dumps(cfg, ensure_ascii=False), now_iso(), parent_id))

    def race_child(parent: dict, stage: str, agent_id: int,
                   body_text: str, bg=None) -> dict:
        title = f"{parent['title']} · Race {RACE_STAGE_LABELS[stage]}"
        cid = db.x(
            "INSERT INTO tasks(channel_id,title,body,tags,priority,assign_mode,"
            "status,agent_id,parent_id,needs_approval,attachments,auto_accept,"
            "skill_ids,type_id,race_stage,created_at,updated_at)"
            " VALUES(?,?,?,?,?,'mention','queued',?,?,0,'[]',1,'[]',?,?,?,?)",
            (parent["channel_id"], title[:120], body_text,
             json.dumps([*jload(parent["tags"], []), "race"]),
             parent["priority"], agent_id, parent["id"],
             parent.get("type_id"), stage, now_iso(), now_iso()))
        add_event(cid, "race_stage",
                  f"Race 阶段子任务（{RACE_STAGE_LABELS[stage]}），父任务 #{parent['id']}")
        add_event(parent["id"], "race_stage_created",
                  f"已派 Race {RACE_STAGE_LABELS[stage]} 子任务 #{cid}")
        return dispatch(get_task(cid), bg)

    def race_children(parent_id: int) -> dict:
        rows = db.q("SELECT * FROM tasks WHERE parent_id=?"
                    " AND race_stage IS NOT NULL ORDER BY id", (parent_id,))
        return {r["race_stage"]: r for r in rows}

    def _clip(text, n=8000) -> str:
        return str(text or "")[:n]

    def race_fail(parent: dict, cfg: dict, phase: str, reason: str,
                  result: Optional[str] = None) -> None:
        cfg = {**cfg, "stage": "failed", "failed_stage": phase}
        save_race(parent["id"], cfg)
        fields = {"status": "blocked", "error": reason,
                  "last_heartbeat": now_iso()}
        if result is not None:
            fields["result"] = result
        set_task(parent["id"], **fields)
        add_event(parent["id"], "race_failed",
                  f"Race 停在{RACE_PHASE_LABELS.get(phase, phase)}阶段：{reason}")
        add_message(parent["channel_id"], "system", None, "系统",
                    f"⚔️ Race 任务「{parent['title']}」停在"
                    f"{RACE_PHASE_LABELS.get(phase, phase)}阶段：{reason}")

    def start_race(parent_id: int, bg=None) -> dict:
        with race_lock:
            parent = get_task(parent_id)
            cfg = race_config(parent)
            if not cfg or cfg.get("stage") not in ("pending", None):
                return parent
            cfg = {**cfg, "stage": "plan"}
            save_race(parent_id, cfg)
            set_task(parent_id, status="running", claimed_at=now_iso(),
                     last_heartbeat=now_iso(), error=None)
            add_event(parent_id, "race_started",
                      "Race 开始：双方案并行（"
                      f"{cfg['agent_names']['a']} / {cfg['agent_names']['b']}）")
            req = parent["body"] or parent["title"]
            for stage, key in (("plan_a", "a"), ("plan_b", "b")):
                race_child(parent, stage, cfg["agents"][key],
                           "【Race 双方案阶段】独立给出你的实现方案，不要参考"
                           "任何其他方案。\n\n【需求】\n" + req +
                           "\n\n【输出要求】给出完整可落地的方案：思路、关键"
                           "代码（代码块）、边界情况与验证方法。", bg)
            return get_task(parent_id)

    def mechanical_check(text: str) -> tuple[bool, str]:
        """合成结果机械检查：非空且含代码或明确结论。"""
        t = (text or "").strip()
        if len(t) < 20:
            return False, "合成结果为空或过短"
        has_code = "```" in t or bool(_re_mod.search(
            r"\b(def|class|function|import|return|const|let|var)\b", t))
        has_conclusion = any(k in t for k in
                             ("结论", "最终方案", "实现如下", "方案如下"))
        if not (has_code or has_conclusion):
            return False, "合成结果既无代码也无明确结论"
        return True, "非空且含" + ("代码" if has_code else "明确结论")

    def race_advance(parent_id: int) -> None:
        with race_lock:
            parent = db.one("SELECT * FROM tasks WHERE id=?", (parent_id,))
            if not parent or parent["status"] in (
                    "cancelled", "done", "superseded", "pending_approval"):
                return
            cfg = race_config(parent)
            if not cfg:
                return
            phase = cfg.get("stage") or "pending"
            if phase in ("done", "failed"):
                return
            if phase == "pending":
                # 批准后由 approve 调 start_race；这里兜底（锁已持有，
                # start_race 会再抢锁——故直接返回等 approve/巡查）
                return
            kids = race_children(parent_id)
            groups = {"plan": ("plan_a", "plan_b"),
                      "critique": ("critique_a", "critique_b"),
                      "synth": ("synth",), "verify": ("verify",)}
            group = groups.get(phase, ())
            rows = [kids.get(k) for k in group]
            if any(r is None for r in rows):
                return
            if any(r["status"] not in RACE_OK + RACE_BAD for r in rows):
                return  # 本阶段还没全部结束
            bad = [r for r in rows if r["status"] in RACE_BAD]
            if bad:
                detail = "；".join(
                    f"{RACE_STAGE_LABELS.get(r['race_stage'], r['race_stage'])}"
                    f" {r['status']}：{str(r.get('error') or '')[:200]}"
                    for r in bad)
                race_fail(parent, cfg, phase,
                          f"Race {RACE_PHASE_LABELS[phase]}阶段失败（{detail}）")
                return
            req = parent["body"] or parent["title"]
            agents, names = cfg["agents"], cfg["agent_names"]
            if phase == "plan":
                cfg = {**cfg, "stage": "critique"}
                save_race(parent_id, cfg)
                set_task(parent_id, status="running",
                         last_heartbeat=now_iso())
                add_event(parent_id, "race_critique", "双方案齐，开始互挑错")
                race_child(parent, "critique_a", agents["a"],
                           "【Race 互挑错阶段】下面是另一位执行者的方案，"
                           "请专门挑错：正确性、边界、性能、安全、可维护性，"
                           "逐条指出问题与修正建议；没问题的地方也说明。\n\n"
                           "【需求】\n" + req + f"\n\n【{names['b']} 的方案】\n"
                           + _clip(kids["plan_b"].get("result")))
                race_child(parent, "critique_b", agents["b"],
                           "【Race 互挑错阶段】下面是另一位执行者的方案，"
                           "请专门挑错：正确性、边界、性能、安全、可维护性，"
                           "逐条指出问题与修正建议；没问题的地方也说明。\n\n"
                           "【需求】\n" + req + f"\n\n【{names['a']} 的方案】\n"
                           + _clip(kids["plan_a"].get("result")))
            elif phase == "critique":
                cfg = {**cfg, "stage": "synth"}
                save_race(parent_id, cfg)
                set_task(parent_id, status="running",
                         last_heartbeat=now_iso())
                add_event(parent_id, "race_synth", "互挑错齐，开始合成")
                race_child(parent, "synth", agents["synth"],
                           "【Race 合成阶段】综合两份方案与互挑错意见，"
                           "给出最终实现。吸收被指出的合理问题修正，"
                           "不要简单拼接。\n\n【需求】\n" + req +
                           f"\n\n【方案 A（{names['a']}）】\n"
                           + _clip(kids["plan_a"].get("result")) +
                           f"\n\n【方案 B（{names['b']}）】\n"
                           + _clip(kids["plan_b"].get("result")) +
                           f"\n\n【A 对 B 的挑错】\n"
                           + _clip(kids["critique_a"].get("result")) +
                           f"\n\n【B 对 A 的挑错】\n"
                           + _clip(kids["critique_b"].get("result")) +
                           "\n\n【输出要求】先给结论，再给完整最终代码"
                           "（代码块）与验证方法。")
            elif phase == "synth":
                synth_result = kids["synth"].get("result") or ""
                ok, why = mechanical_check(synth_result)
                cfg = {**cfg, "mechanical": {"ok": ok, "detail": why}}
                if not ok:
                    race_fail(parent, cfg, "verify",
                              f"独立验收机械检查不通过：{why}",
                              result=synth_result)
                    return
                cfg = {**cfg, "stage": "verify"}
                save_race(parent_id, cfg)
                set_task(parent_id, status="running",
                         last_heartbeat=now_iso())
                add_event(parent_id, "race_verify",
                          f"机械检查通过（{why}），独立验收中")
                race_child(parent, "verify", agents["verify"],
                           "【Race 独立验收阶段】你是独立验收者，没参与"
                           "方案与合成。核对合成结果是否满足需求：正确性、"
                           "边界、完整性。\n\n【需求】\n" + req +
                           "\n\n【合成结果】\n" + _clip(synth_result, 12000) +
                           "\n\n【输出要求】第一行只写「验收：通过」或"
                           "「验收：不通过」，随后逐条说明依据；不通过须"
                           "指出具体缺陷。")
            elif phase == "verify":
                verdict_text = kids["verify"].get("result") or ""
                head = verdict_text[:300]
                synth_result = kids["synth"].get("result") or ""
                if "不通过" in head or "未通过" in head:
                    cfg = {**cfg, "verdict": "fail"}
                    race_fail(parent, cfg, "verify",
                              "独立验收不通过：" + _clip(verdict_text, 500),
                              result=synth_result)
                    return
                if "通过" not in head:
                    cfg = {**cfg, "verdict": "unclear"}
                    race_fail(parent, cfg, "verify",
                              "独立验收结论不明确（未给出通过/不通过）："
                              + _clip(verdict_text, 500),
                              result=synth_result)
                    return
                cfg = {**cfg, "stage": "done", "verdict": "pass"}
                save_race(parent_id, cfg)
                final = (synth_result + "\n\n【Race 独立验收：通过】\n"
                         + _clip(verdict_text, 2000))
                set_task(parent_id, status=finish_status(parent_id),
                         result=final, error=None,
                         last_heartbeat=now_iso())
                add_event(parent_id, "race_done",
                          "Race 全流程完成：双方案→互挑错→合成→验收通过")
                add_message(parent["channel_id"], "system", None, "系统",
                            f"⚔️ Race 任务「{parent['title']}」全流程完成，"
                            "合成结果与各阶段记录在任务卡里。")


    # ---------- execution adapters ----------
    def secret_for(config: dict) -> tuple[Optional[str], Optional[str]]:
        """返回 (secret, error)。优先界面直填的 api_key，其次 secret_ref 环境变量。"""
        direct = (config or {}).get("api_key") or ""
        if direct:
            return direct, None
        ref = (config or {}).get("secret_ref") or ""
        if not ref:
            return None, None
        if ref.startswith("sk-") or len(ref) > 40:
            return ref, None  # 误把真 key 填进 secret_ref：直接使用，绝不回显
        val = os.environ.get(ref)
        if not val:  # 再查 /secrets 文件（ref 本名 / 小写连字符名）
            for cand in (ref, ref.lower().replace("_", "-")):
                fp = pathlib.Path("/secrets") / cand
                if fp.is_file():
                    val = fp.read_text().strip()
                    break
        if not val:
            return None, f"缺少密钥 {ref}（环境变量与 /secrets 均未配置）"
        return val, None

    async def fail_and_maybe_reroute(task: dict, reason: str, auto_reroute: bool = True) -> None:
        r = set_task(task["id"], status="failed", error=reason, finished_at=now_iso())
        add_event(task["id"], "failed", reason)
        agent = db.one("SELECT name FROM agents WHERE id=?", (task["agent_id"],)) if task["agent_id"] else None
        add_message(task["channel_id"], "system", None, "系统",
                    f"任务「{task['title']}」执行失败（{agent['name'] if agent else '-'}）：{reason}")
        if auto_reroute and task["attempts"] < MAX_ATTEMPTS and task["assign_mode"] != "mention":
            cands = eligible_agents(r, exclude=set(jload(r["attempted"], [])))
            if cands:
                add_message(task["channel_id"], "system", None, "系统",
                            f"任务「{task['title']}」自动改派给 {cands[0][1]['name']}。")
                child = assign(get_task(task["id"]), cands[0][1])
                await execute_task(child["id"], auto_reroute=False)

    async def block_task(task: dict, reason: str) -> None:
        set_task(task["id"], status="blocked", error=reason)
        add_event(task["id"], "blocked", reason)
        add_message(task["channel_id"], "system", None, "系统",
                    f"任务「{task['title']}」已阻塞：{reason}")

    async def execute_task(task_id: int, auto_reroute: bool = True) -> None:
        task = db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not task or task["status"] in ("cancelled", "done", "review",
                                          "pending_approval", "superseded"):
            return
        agent = db.one("SELECT * FROM agents WHERE id=?", (task["agent_id"],)) if task["agent_id"] else None
        if not agent:
            return
        if race_config(task) and not task.get("race_stage"):
            return  # Race 父任务只编排阶段子任务，不直接执行
        config = jload(agent["config"], {})
        adapter = agent["adapter"]
        if adapter == "muse_network":
            # 互联运输层：容器调不了互联接口，挂起等 PMO 网关转发，回写走回调 token
            worker = config.get("worker_name") or agent["name"]
            set_task(task_id, status="awaiting_pmo", last_heartbeat=now_iso(), error=None)
            add_event(task_id, "awaiting_pmo",
                      f"待 PMO 经 Muse 互联转发给 {worker}（任务号 #{task_id}）")
            add_message(task["channel_id"], "system", None, "系统",
                        f"任务「{task['title']}」已指派 {agent['name']}，待 PMO 经互联转发。")
            return
        set_task(task_id, status="running", last_heartbeat=now_iso())
        add_event(task_id, "started", f"{agent['name']} 开始执行（{adapter}）")
        # Shadow 快照：代码类任务由容器智能体执行前，先打包其工作区
        # task-<id> 目录（范围硬限制在 shadow 模块内）。失败如实记事件，
        # 不假装快照成功；不阻塞执行（执行本身失败会另行标失败）。
        if adapter == "container_agent" and is_code_task(task):
            ws_root = os.environ.get("AGENT_WORKSPACE_DIR", "").strip()
            if ws_root:
                try:
                    snap = await asyncio.to_thread(
                        shadow_mod.create_snapshot, ws_root, data_dir, task_id,
                        f"执行前快照（{agent['name']}）",
                        {"title": task["title"], "body": task["body"],
                         "result": task.get("result")})
                    add_event(task_id, "shadow_snapshot",
                              f"执行前已快照工作区 task-{task_id}："
                              f"{snap['id']}（{snap['files']} 文件）")
                except Exception as e:  # noqa: BLE001
                    add_event(task_id, "shadow_failed",
                              f"执行前快照失败：{str(e)[:300]}")
        try:
            if adapter == "mock":
                await asyncio.sleep(1)
                extra = steer_context(task_id, "mock", "模拟执行收尾时带入")
                result = (f"【Mock 示例结果】任务「{task['title']}」已由 {agent['name']} 模拟完成。\n"
                          f"正文摘要：{(task['body'] or '')[:200]}" + extra)
                set_task(task_id, status=finish_status(task_id), result=result, error=None)
                add_event(task_id, "completed", "mock 完成，进入待验收")
                add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                            f"「{task['title']}」已完成，成果在任务卡里，请总领导验收。")
                return

            if adapter == "openai_compatible":
                base = norm_base(config.get("base_url") or "")
                model = config.get("model") or ""
                missing = [k for k, v in (("base_url", base), ("model", model)) if not v]
                if missing:
                    await block_task(get_task(task_id),
                                     f"{agent['name']} 配置缺失：{', '.join(missing)}，请在智能体配置中补齐。")
                    return
                secret, err = secret_for(config)
                if err:
                    await block_task(get_task(task_id), f"{agent['name']} {err}。")
                    return
                headers = {"Content-Type": "application/json"}
                if secret:
                    headers["Authorization"] = f"Bearer {secret}"
                body_text = task['body'] or ""
                if agent_tier(agent) == "backup":
                    body_text = batch4_mod.mask_sensitive(body_text)[0]
                user_content: object = (f"# {task['title']}\n\n{body_text}"
                                        + steer_context(task_id, adapter, "本轮派发带入"))
                atts = jload(task.get("attachments"), [])
                img_atts = [a for a in atts if str(a.get("mime", "")).startswith("image/")
                            or str(a.get("url", "")).lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))]
                if img_atts:
                    import base64 as _b64
                    parts: list = [{"type": "text", "text": user_content}]
                    for a in img_atts[:4]:
                        fname = str(a.get("url", "")).rsplit("/", 1)[-1]
                        fpath = pathlib.Path(data_dir) / "uploads" / fname
                        if fpath.exists():
                            mime = a.get("mime") or "image/png"
                            parts.append({"type": "image_url", "image_url": {
                                "url": f"data:{mime};base64,{_b64.b64encode(fpath.read_bytes()).decode()}"}})
                    other = [a["name"] for a in atts if a not in img_atts]
                    if other:
                        parts[0]["text"] += "\n\n附件文件：" + "、".join(other)
                    user_content = parts
                model_list = config.get("models") or [model]
                results = []
                async with httpx.AsyncClient(timeout=300, follow_redirects=True, verify=(False if config.get('insecure_tls') else tls_verify(base))) as client:
                    for m in model_list:
                        payload = {"model": m, "messages": [
                            {"role": "system", "content": (agent["role"] or "你是 Agent 军团成员，认真完成任务并给出可直接使用的成果。") + skill_text(db, task, agent)},
                            {"role": "user", "content": user_content}]}
                        resp = await client.post(f"{base}/chat/completions", json=payload, headers=headers)
                        if resp.status_code >= 400:
                            raise RuntimeError(f"模型 {m} 上游 HTTP {resp.status_code}：{resp.text[:300]}")
                        try:
                            data = resp.json()
                        except Exception:
                            raise RuntimeError(
                                f"上游返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:200]}。"
                                f"多半是 API 地址填错，当前请求的是 {base}/chat/completions，"
                                "地址应形如 http://服务器:端口/v1")
                        results.append((m, data["choices"][0]["message"]["content"]))
                result = results[0][1] if len(results) == 1 else "\n\n".join(
                    f"【{m}】\n{c}" for m, c in results)
                set_task(task_id, status=finish_status(task_id), result=result, error=None)
                add_event(task_id, "completed", "模型返回，进入待验收")
                add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                            f"「{task['title']}」已完成，成果在任务卡里，请总领导验收。")
                return

            if adapter in ("openai_video", "openai_image"):
                base = norm_base(config.get("base_url") or "")
                if not base:
                    await block_task(get_task(task_id), f"{agent['name']} 配置缺失：base_url 未配置。")
                    return
                secret, err = secret_for(config)
                if err:
                    await block_task(get_task(task_id), f"{agent['name']} {err}。")
                    return
                headers = {"Content-Type": "application/json"}
                if secret:
                    headers["Authorization"] = f"Bearer {secret}"
                prompt = (task["body"] or task["title"]).strip()
                for a in db.q("SELECT name FROM agents"):
                    prompt = prompt.replace(f"@{a['name']}", "").strip()
                prompt += steer_context(task_id, adapter, "本轮派发带入")
                origin = base.split("/v1")[0] if "/v1" in base else base

                def abs_url(u: str) -> str:
                    return u if u.startswith("http") else origin + (u if u.startswith("/") else "/" + u)

                async with httpx.AsyncClient(timeout=60, follow_redirects=True, verify=(False if config.get('insecure_tls') else tls_verify(base))) as client:
                    sizes = config.get("sizes") or [config.get("size") or ("1:1" if adapter == "openai_image" else "16:9")]
                    if adapter == "openai_image":
                        artifacts = []
                        for sz in sizes:
                            payload = {"prompt": prompt, "size": sz, "response_format": "url"}
                            if config.get("model"):
                                payload["model"] = config["model"]
                            resp = await client.post(f"{base}/images/generations", json=payload, headers=headers)
                            if resp.status_code >= 400:
                                raise RuntimeError(f"生图上游 HTTP {resp.status_code}：{resp.text[:300]}")
                            item = (resp.json().get("data") or [{}])[0]
                            url = abs_url(item.get("url") or "")
                            if not url:
                                raise RuntimeError(f"生图上游没返回图片地址：{resp.text[:200]}")
                            artifacts.append({"name": f"生成图片 {sz}", "url": url})
                        result = "图片已生成：" + "；".join(a["url"] for a in artifacts)
                    else:
                        artifacts = []
                        for sz in sizes:
                            payload = {"prompt": prompt,
                                       "duration": int(config.get("duration") or 5),
                                       "size": sz}
                            resp = await client.post(f"{base}/videos", json=payload, headers=headers)
                            if resp.status_code >= 400:
                                raise RuntimeError(f"生视频上游 HTTP {resp.status_code}：{resp.text[:300]}")
                            created = resp.json()
                            vid = created.get("id") or created.get("task_id")
                            if not vid:
                                raise RuntimeError(f"生视频上游没返回任务 id：{resp.text[:200]}")
                            add_event(task_id, "progress", f"视频任务已提交（{sz}，{vid}），生成中…")
                            url = ""
                            for _ in range(180):  # 最多等约 15 分钟
                                await asyncio.sleep(5)
                                set_task(task_id, last_heartbeat=now_iso())
                                r2 = await client.get(f"{base}/videos/{vid}", headers=headers)
                                if r2.status_code >= 400:
                                    continue
                                st = r2.json()
                                status = str(st.get("status") or "").lower()
                                if status in ("succeeded", "success", "completed", "done"):
                                    res = st.get("result") or {}
                                    url = abs_url(res.get("url") or st.get("url") or "")
                                    break
                                if status in ("failed", "error", "cancelled"):
                                    raise RuntimeError(f"视频生成失败（{sz}）：{str(st)[:300]}")
                            if not url:
                                raise RuntimeError(f"视频生成超时（{sz}，15 分钟未完成）")
                            artifacts.append({"name": f"生成视频 {sz}", "url": url})
                        result = "视频已生成：" + "；".join(a["url"] for a in artifacts)
                set_task(task_id, status=finish_status(task_id), result=result, error=None,
                         artifacts=json.dumps(artifacts))
                add_event(task_id, "completed", "媒体生成完成，进入待验收")
                add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                            f"「{task['title']}」已生成，成果在任务卡里，请总领导验收。")
                return

            if adapter == "code_render":
                from .code_render import extract_html, render_html_to_mp4, CodeRenderError
                base = norm_base(config.get("base_url") or "")
                model = (config.get("models") or [config.get("model") or ""])[0]
                if not base or not model:
                    await block_task(get_task(task_id),
                                     f"{agent['name']} 配置缺失：base_url/model 未配置。")
                    return
                secret, err = secret_for(config)
                if err:
                    await block_task(get_task(task_id), f"{agent['name']} {err}。")
                    return
                duration = max(1, min(int(config.get("duration") or 15), 60))
                prompt = (task["body"] or task["title"]).strip() \
                    + steer_context(task_id, adapter, "本轮派发带入")
                for a in db.q("SELECT name FROM agents"):
                    prompt = prompt.replace(f"@{a['name']}", "").strip()
                system = (
                    "你是代码动画导演。只输出一个完整自包含的 HTML 文件，不要任何解释、不要 markdown 代码块。"
                    "硬性契约：页面含 <canvas id=\"film\" width=\"1280\" height=\"720\">，"
                    "body margin 为 0，画布铺满；定义全局函数 window.renderFrame = function(p){...}，"
                    f"p 为 0..1 的动画进度（总时长 {duration} 秒），每次调用按 p 画出该帧完整画面，"
                    "函数必须是纯函数式：同一 p 多次调用画面一致，不依赖真实时间与随机状态（随机须用固定种子）。"
                    "禁止引用任何外部资源（图片/字体/脚本/CDN），全部用 Canvas 2D 绘制。"
                    "画面要精致：渐变、光影、粒子、层次感，电影感构图。")
                headers = {"Content-Type": "application/json"}
                if secret:
                    headers["Authorization"] = f"Bearer {secret}"
                add_event(task_id, "progress", f"模型 {model} 写动画脚本中…")
                async with httpx.AsyncClient(timeout=300, follow_redirects=True,
                                             verify=(False if config.get('insecure_tls') else tls_verify(base))) as client:
                    resp = await client.post(f"{base}/chat/completions", headers=headers, json={
                        "model": model, "messages": [
                            {"role": "system", "content": system + skill_text(db, task, agent)},
                            {"role": "user", "content": prompt}]})
                    if resp.status_code >= 400:
                        raise RuntimeError(f"写脚本步骤失败：上游 HTTP {resp.status_code}：{resp.text[:300]}")
                    try:
                        content = resp.json()["choices"][0]["message"]["content"]
                    except Exception:
                        raise RuntimeError(f"写脚本步骤失败：上游返回不是预期 JSON：{resp.text[:200]}")
                html = extract_html(content)
                updir = pathlib.Path(data_dir) / "uploads"
                updir.mkdir(parents=True, exist_ok=True)
                stem = secrets.token_hex(12)
                html_name = f"{stem}.html"
                (updir / html_name).write_text(html, encoding="utf-8")
                add_event(task_id, "progress", f"脚本已生成（{len(html)} 字符），渲染 {duration} 秒视频中…")
                mp4_name = f"{stem}.mp4"

                def _prog(done, total):
                    set_task(task_id, last_heartbeat=now_iso())
                try:
                    await asyncio.to_thread(render_html_to_mp4, html, updir / mp4_name,
                                            duration, _prog)
                except CodeRenderError as e:
                    raise RuntimeError(str(e))
                artifacts = [{"name": "代码渲染视频", "url": f"/api/files/{mp4_name}"},
                             {"name": "动画脚本 HTML", "url": f"/api/files/{html_name}"}]
                result = (f"代码渲染完成：{duration} 秒 MP4（模型 {model} 写脚本，容器逐帧渲染）。\n"
                          f"视频：/api/files/{mp4_name}\n脚本：/api/files/{html_name}")
                set_task(task_id, status=finish_status(task_id), result=result, error=None,
                         artifacts=json.dumps(artifacts))
                add_event(task_id, "completed", "代码渲染完成，进入待验收")
                add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                            f"「{task['title']}」已渲染成视频，成果在任务卡里，请总领导验收。")
                return

            if adapter == "muse_relay":
                relay_url = (config.get("relay_url") or "").rstrip("/")
                scope = config.get("scope") or "general"
                worker_cfg = (config.get("worker") or "route").strip()
                if not relay_url:
                    await block_task(get_task(task_id), f"{agent['name']} 配置缺失：relay_url 未配置。")
                    return
                if scope not in RELAY_SCOPES:
                    await block_task(get_task(task_id),
                                     f"scope {scope!r} 不在预授权六类 {sorted(RELAY_SCOPES)}，不派发。")
                    return
                ask = ((task["body"] or task["title"] or "").strip() + att_note(task)
                       + steer_context(task_id, adapter, "本轮派单带入"))
                skill_ctx = skill_text(db, task, agent)
                if skill_ctx:
                    ask += "\n" + skill_ctx
                # 红线门：命中不签名不派发（工作台审批之外再兜一层）
                hits = relay_gate_hits(ask)
                if hits:
                    await block_task(get_task(task_id),
                                     f"红线门拦截（{', '.join(hits)}）：此类任务不签名派发，需总领导另行决定。")
                    return
                token = relay_leader_token(config)
                if not token:
                    await block_task(get_task(task_id),
                                     "缺中转站 leader 令牌（环境变量 RELAY_LEADER_TOKEN 或 secrets/relay-leader-token）。")
                    return
                pool = list(RELAY_POOLS[scope])
                if worker_cfg not in ("route", "pool", ""):
                    pool = [worker_cfg] + [w for w in pool if w != worker_cfg]
                ask += ("\n\n开工信号（必做）：真正开始执行前，先向中转站报开工："
                        f"POST {relay_url}/tasks/<本单任务id>/progress，"
                        "请求头 Authorization: Bearer <你的 worker 令牌>，"
                        'body {"stage": "started"}；做到关键阶段可再报 stage 说明。没报开工视为未开始。\n'
                        "交付：结果文本回单说明产物路径；文件交付走中转站 /upload 接口落 NAS，不上传公开链接。\n")
                headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
                poll_s = int(os.environ.get("RELAY_POLL_SECONDS", "15"))
                max_wait = int(os.environ.get("RELAY_MAX_WAIT_SECONDS", str(6 * 3600)))
                pending_timeout = int(os.environ.get("RELAY_PENDING_TIMEOUT", "300"))
                last_err = ""
                async with httpx.AsyncClient(timeout=30) as client:
                    for worker in pool:
                        if get_task(task_id)["status"] in ("cancelled", "superseded"):
                            return
                        try:
                            payload = relay_sign_payload(worker, scope, task["title"], ask)
                        except RuntimeError as e:
                            last_err = str(e)
                            add_event(task_id, "relay_skip", f"{worker}：{last_err}")
                            continue
                        resp = await client.post(f"{relay_url}/tasks", headers=headers, json={
                            "type": "misc", "title": task["title"],
                            "assign_to": worker, "payload": payload, "ttl_hours": 24})
                        if resp.status_code >= 400:
                            last_err = f"中转站建单 HTTP {resp.status_code}：{resp.text[:200]}"
                            add_event(task_id, "relay_submit_failed", f"{worker}：{last_err}")
                            continue
                        relay_id = str(resp.json().get("id") or "")
                        add_event(task_id, "relay_dispatched",
                                  f"已签名派单中转站 {relay_id} → {worker}（scope={scope}）")
                        set_task(task_id, status="running", last_heartbeat=now_iso(), error=None)
                        waited = 0
                        stage_seen = ""
                        outcome = None
                        while waited < max_wait:
                            await asyncio.sleep(poll_s)
                            waited += poll_s
                            if get_task(task_id)["status"] in ("cancelled", "superseded"):
                                try:
                                    await client.post(f"{relay_url}/tasks/{relay_id}/cancel",
                                                      headers=headers, json={})
                                except Exception:
                                    pass
                                return
                            set_task(task_id, last_heartbeat=now_iso())
                            try:
                                r2 = await client.get(f"{relay_url}/tasks/{relay_id}", headers=headers)
                                if r2.status_code >= 400:
                                    continue
                                info = r2.json()
                            except Exception:
                                continue
                            st = str(info.get("status") or "")
                            stage = str((info.get("progress") or {}).get("stage") or "") \
                                if isinstance(info.get("progress"), dict) else ""
                            if stage and stage != stage_seen:
                                stage_seen = stage
                                add_event(task_id, "relay_progress", f"{worker} 阶段：{stage}")
                            if st == "pending" and waited >= pending_timeout and worker != pool[-1]:
                                try:
                                    await client.post(f"{relay_url}/tasks/{relay_id}/cancel",
                                                      headers=headers, json={})
                                except Exception:
                                    pass
                                outcome = ("bounce", f"{worker} 超 {pending_timeout}s 未认领，改派下一位")
                                break
                            if st == "done":
                                outcome = ("done", str(info.get("result") or ""))
                                break
                            if st in ("failed", "needs_user", "expired", "cancelled"):
                                outcome = ("bounce",
                                           f"{worker} 回单 {st}：{str(info.get('result') or '')[:300]}")
                                break
                        if outcome is None:
                            outcome = ("bounce", f"{worker} 等待超时（{max_wait}s）")
                        if outcome[0] == "done":
                            set_task(task_id, status=finish_status(task_id),
                                     result=outcome[1] or "（工人回单为空）", error=None)
                            add_event(task_id, "completed", f"中转站 {worker} 回单完成")
                            add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                                        f"「{task['title']}」{worker} 已回单，成果在任务卡里，请总领导验收。")
                            return
                        last_err = outcome[1]
                        add_event(task_id, "relay_bounce", last_err)
                    await block_task(get_task(task_id),
                                     f"中转站池子已试完仍未完成。最后情况：{last_err}")
                    return

            if adapter == "launcher_bridge":
                bridge_url = str(config.get("bridge_url") or "").rstrip("/")
                account = str(config.get("account") or "").strip()
                if not bridge_url:
                    await block_task(get_task(task_id),
                                     f"{agent['name']} 配置缺失：bridge_url 未配置。")
                    return
                secret, err = secret_for(config)
                if err:
                    await block_task(get_task(task_id), f"{agent['name']} {err}。")
                    return
                if not account or account.lower() == "auto":
                    import time as _time
                    qpath = pathlib.Path(data_dir) / "worker-quota.json"
                    try:
                        qdata = json.loads(qpath.read_text()) if qpath.exists() else {}
                    except Exception:
                        qdata = {}
                    account, why = pick_bridge_account(qdata, _time.time())
                    add_event(task_id, "bridge_auto_assign",
                              why if account else f"自动分配无数据（{why}），回退桥内分配")
                intent = (f"# {task['title']}\n\n{task['body']}" + att_note(task)
                          + skill_text(db, task, agent)
                          + steer_context(task_id, adapter, "本轮入队带入"))
                headers = {"Content-Type": "application/json"}
                if secret:
                    headers["Authorization"] = f"Bearer {secret}"
                async with httpx.AsyncClient(timeout=30) as client:
                    resp = await client.post(f"{bridge_url}/v1/tasks", headers=headers, json={
                        "intent": intent, "to": account or None,
                        "capability": ["chat.send", "chat.read"], "inputs": {}})
                    if resp.status_code >= 400:
                        raise RuntimeError(f"拉取桥入队 HTTP {resp.status_code}：{resp.text[:300]}")
                    bid = str(resp.json().get("id") or "")
                    add_event(task_id, "bridge_dispatched",
                              f"已入队拉取桥 {bid}" + (f" → {account}" if account else "（桥内分配）"))
                    waited, last_state = 0, ""
                    while waited < 3600:
                        await asyncio.sleep(10)
                        waited += 10
                        if get_task(task_id)["status"] in ("cancelled", "superseded"):
                            return
                        set_task(task_id, last_heartbeat=now_iso())
                        try:
                            r2 = await client.get(f"{bridge_url}/v1/tasks/{bid}", headers=headers)
                            if r2.status_code >= 400:
                                continue
                            info = r2.json()
                        except Exception:
                            continue
                        st = str(info.get("state") or "")
                        if st and st != last_state:
                            last_state = st
                            add_event(task_id, "bridge_progress", f"拉取桥状态：{st}")
                        if st == "done":
                            set_task(task_id, status=finish_status(task_id),
                                     result=str(info.get("result") or "（桥回单为空）"), error=None)
                            add_event(task_id, "completed", "拉取桥回单完成")
                            add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                                        f"「{task['title']}」已完成，成果在任务卡里，请总领导验收。")
                            return
                        if st in ("failed", "blocked", "cancelled", "rejected"):
                            await block_task(get_task(task_id),
                                             f"拉取桥回单 {st}：{str(info.get('result') or '')[:500]}")
                            return
                    await block_task(get_task(task_id), "拉取桥等待超时（1 小时）：电脑 puller 是否在运行？")
                    return

            # 入队式适配器：POST 到配置地址，成功后 running 等回调
            url_key = {"muse_relay": "relay_url", "launcher_bridge": "bridge_url",
                       "webhook_service": "webhook_url", "container_agent": "webhook_url"}[adapter]
            url = config.get(url_key) or ""
            if not url:
                await block_task(get_task(task_id),
                                 f"{agent['name']} 配置缺失：{url_key} 未配置，无法入队派发。")
                return
            secret, err = secret_for(config)
            if err:
                await block_task(get_task(task_id), f"{agent['name']} {err}。")
                return
            headers = {"Content-Type": "application/json"}
            if secret:
                headers["Authorization"] = f"Bearer {secret}"
            payload = {"task_id": task_id, "channel_id": task["channel_id"],
                       "title": task["title"], "body": (task["body"] or "") + att_note(task)
                       + skill_text(db, task, agent)
                       + steer_context(task_id, adapter, "本轮入队带入"),
                       "tags": jload(task["tags"], []), "priority": task["priority"],
                       "agent": agent["name"], "config_public": pub_config(config),
                       "callback": {"steers": f"/api/agent/tasks/{task_id}/steers",
                                    "heartbeat": f"/api/agent/tasks/{task_id}/heartbeat",
                                    "progress": f"/api/agent/tasks/{task_id}/progress",
                                    "complete": f"/api/agent/tasks/{task_id}/complete",
                                    "fail": f"/api/agent/tasks/{task_id}/fail",
                                    "blocked": f"/api/agent/tasks/{task_id}/blocked"}}
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(f"入队接口 HTTP {resp.status_code}：{resp.text[:300]}")
            set_task(task_id, status="running", last_heartbeat=now_iso(), error=None)
            add_event(task_id, "enqueued", f"已入队到 {agent['name']}，等待回调")
            return
        except Exception as e:  # noqa: BLE001 - 失败统一进 failed 并尝试改派
            await fail_and_maybe_reroute(get_task(task_id), str(e)[:500], auto_reroute=auto_reroute)

    def run_due_schedules(now: Optional[datetime] = None) -> int:
        """定时任务到点建卡派发（复用任务创建逻辑：有成员 mention，否则 auto）。
        错过的时间只补跑一次，下一次从现在往后算，不堆积。返回触发条数。"""
        now = now or datetime.now(timezone.utc)
        fired = 0
        for s in db.q("SELECT * FROM schedules WHERE enabled=1 ORDER BY id"):
            if not schedule_due(s, now):
                continue
            # 先推进 last/next 再派发，防同一条被重复触发
            if s["cron_kind"] == "once":
                nxt, enabled = None, 0
            else:
                nxt_dt = next_run_at(s["cron_kind"], s.get("run_at"),
                                     s.get("time_of_day"), s.get("weekday"),
                                     after=now)
                nxt, enabled = (nxt_dt.astimezone(timezone.utc).isoformat()
                                if nxt_dt else None), 1
            db.x("UPDATE schedules SET last_run_at=?,next_run_at=?,enabled=?,updated_at=?"
                 " WHERE id=?", (now_iso(), nxt, enabled, now_iso(), s["id"]))
            try:
                create_task_internal(TaskIn(
                    channel_id=s["channel_id"], title=s["title"],
                    body=s.get("body") or "",
                    assign_mode="mention" if s.get("agent_id") else "auto",
                    agent_id=s.get("agent_id") or None,
                    use_channel_default=False), None)  # type: ignore[arg-type]
                fired += 1
            except Exception as e:  # noqa: BLE001 - 频道/成员已删等：报到频道外只记日志式消息
                try:
                    add_message(s["channel_id"], "system", None, "系统",
                                f"⏰ 定时任务「{s['title']}」到点但派发失败：{str(e)[:200]}")
                except Exception:
                    pass
            publish("schedule.updated", {"id": s["id"]})
        return fired

    async def lease_patrol() -> None:
        interval = int(os.environ.get("LEASE_CHECK_SECONDS", "30"))
        while True:
            await asyncio.sleep(interval)
            try:
                run_due_schedules()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                for r in db.q("SELECT * FROM tasks WHERE status='awaiting_pmo'"):
                    age = _age_seconds(r.get("updated_at")) or 0
                    if age <= AWAITING_ALERT_SECONDS:
                        continue
                    summary = (f"任务 #{r['id']}「{r['title']}」待 PMO 互联转发已超 "
                               f"{AWAITING_ALERT_SECONDS // 60} 分钟，请转发或改派")
                    dtask, _ = durable.create_task(
                        title=r["title"], channel=str(r["channel_id"]),
                        idempotency_key=f"wb-task-{r['id']}", created_by="workbench")
                    if not durable.has_exception(dtask["id"], "blocked", summary):
                        durable.raise_exception(dtask["id"], "blocked", summary,
                                                options=["已转发", "改派他人", "取消任务"])
                        publish("exception.raised", {"task_id": r["id"]})
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                cutoff = time.time() - lease_seconds
                # Race 父任务编排兜底推进（正常靠子任务终态钩子）
                for r in db.q("SELECT id FROM tasks WHERE status='running'"
                              " AND race IS NOT NULL AND race!=''"
                              " AND race_stage IS NULL"):
                    try:
                        race_advance(r["id"])
                    except Exception:
                        pass
                rows = db.q("SELECT * FROM tasks WHERE status IN ('claimed','running')"
                            " AND NOT (assign_mode='broadcast' AND parent_id IS NULL)"
                            " AND NOT (race IS NOT NULL AND race!=''"
                            " AND race_stage IS NULL)")
                for r in rows:
                    ref = r["last_heartbeat"] or r["claimed_at"] or r["updated_at"]
                    try:
                        ts = datetime.fromisoformat(ref).timestamp()
                    except Exception:
                        continue
                    if ts >= cutoff:
                        continue
                    if r["attempts"] >= MAX_ATTEMPTS:
                        set_task(r["id"], status="failed", finished_at=now_iso(),
                                 error=f"认领租约超时（>{lease_seconds}s 无心跳）且已达尝试上限")
                        add_event(r["id"], "lease_expired", "尝试上限，标记 failed")
                        add_message(r["channel_id"], "system", None, "系统",
                                    f"任务「{r['title']}」租约超时且尝试已达上限，已标记失败。")
                    else:
                        add_event(r["id"], "lease_expired", "释放并改派")
                        add_message(r["channel_id"], "system", None, "系统",
                                    f"任务「{r['title']}」认领租约超时，释放回池改派。")
                        set_task(r["id"], status="queued", agent_id=None)
                        dispatch(get_task(r["id"]))
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    # ---------- auth ----------
    @app.get("/api/auth/status")
    def auth_status():
        return {"setup_done": db.one("SELECT value FROM meta WHERE key='leader_password'") is not None}

    @app.post("/api/auth/setup")
    def auth_setup(body: SetupIn):
        if db.one("SELECT value FROM meta WHERE key='leader_password'"):
            raise HTTPException(409, "already setup")
        if len(body.password) < 6:
            raise HTTPException(400, "password too short (min 6)")
        db.x("INSERT INTO meta(key,value) VALUES('leader_password',?)", (hash_password(body.password),))
        return {"ok": True}

    @app.post("/api/auth/login")
    def auth_login(body: LoginIn):
        row = db.one("SELECT value FROM meta WHERE key='leader_password'")
        if not row:
            raise HTTPException(409, "not setup yet")
        if verify_password(body.password, row["value"]):
            token = secrets.token_urlsafe(32)
            db.x("INSERT INTO sessions(token_hash,created_at,role) VALUES(?,?,'leader')",
                 (token_hash(token), now_iso()))
            return {"token": token, "role": "leader"}
        # 访客只读临时密码（总领导生成、限时、可撤销；过期即失效）
        grow = db.one("SELECT value FROM meta WHERE key='guest_password'")
        gexp = db.one("SELECT value FROM meta WHERE key='guest_expires_at'")
        if grow and gexp and gexp["value"] > now_iso() and verify_password(body.password, grow["value"]):
            token = secrets.token_urlsafe(32)
            db.x("INSERT INTO sessions(token_hash,created_at,role,expires_at) VALUES(?,?,'guest',?)",
                 (token_hash(token), now_iso(), gexp["value"]))
            return {"token": token, "role": "guest", "expires_at": gexp["value"]}
        raise HTTPException(401, "wrong password")

    @app.get("/api/auth/guest", dependencies=[Depends(require_leader)])
    def guest_status():
        gexp = db.one("SELECT value FROM meta WHERE key='guest_expires_at'")
        active = bool(db.one("SELECT value FROM meta WHERE key='guest_password'")
                      and gexp and gexp["value"] > now_iso())
        return {"active": active, "expires_at": gexp["value"] if active else None}

    @app.post("/api/auth/guest", dependencies=[Depends(require_leader)])
    def guest_create(body: GuestIn):
        from datetime import timedelta
        ttl = max(0.1, min(body.ttl_hours, 72))
        expires = (datetime.now(timezone.utc) + timedelta(hours=ttl)).isoformat()
        password = secrets.token_urlsafe(12)
        db.x("INSERT INTO meta(key,value) VALUES('guest_password',?)"
             " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (hash_password(password),))
        db.x("INSERT INTO meta(key,value) VALUES('guest_expires_at',?)"
             " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (expires,))
        db.x("DELETE FROM sessions WHERE role='guest'")
        return {"password": password, "expires_at": expires, "role": "guest", "read_only": True}

    @app.delete("/api/auth/guest", dependencies=[Depends(require_leader)])
    def guest_revoke():
        db.x("DELETE FROM meta WHERE key IN ('guest_password','guest_expires_at')")
        db.x("DELETE FROM sessions WHERE role='guest'")
        return {"ok": True, "revoked": True}

    # ---------- channels ----------
    @app.get("/api/channels", dependencies=[Depends(require_auth)])
    def list_channels():
        return [pub_channel(r) for r in db.q("SELECT * FROM channels ORDER BY sort,id")]

    @app.post("/api/channels", dependencies=[Depends(require_auth)])
    def create_channel(body: ChannelIn):
        sort = (db.one("SELECT COALESCE(MAX(sort),-1)+1 s FROM channels")["s"])
        cid = db.x("INSERT INTO channels(name,icon,default_tags,sort,skill_ids,default_agent_id,created_at) VALUES(?,?,?,?,?,?,?)",
                   (body.name, body.icon, json.dumps(body.default_tags), sort, json.dumps(body.skill_ids),
                    body.default_agent_id or None, now_iso()))
        return pub_channel(db.one("SELECT * FROM channels WHERE id=?", (cid,)))

    @app.patch("/api/channels/{cid}", dependencies=[Depends(require_auth)])
    def patch_channel(cid: int, body: ChannelPatch):
        r = db.one("SELECT * FROM channels WHERE id=?", (cid,))
        if not r:
            raise HTTPException(404, "channel not found")
        fields = {}
        if body.name is not None: fields["name"] = body.name
        if body.icon is not None: fields["icon"] = body.icon
        if body.default_tags is not None: fields["default_tags"] = json.dumps(body.default_tags)
        if body.sort is not None: fields["sort"] = body.sort
        if body.skill_ids is not None: fields["skill_ids"] = json.dumps(body.skill_ids)
        if body.default_agent_id is not None:
            fields["default_agent_id"] = body.default_agent_id or None
        if fields:
            db.x(f"UPDATE channels SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                 (*fields.values(), cid))
        return pub_channel(db.one("SELECT * FROM channels WHERE id=?", (cid,)))

    @app.delete("/api/channels/{cid}", dependencies=[Depends(require_auth)])
    def delete_channel(cid: int):
        if not db.one("SELECT id FROM channels WHERE id=?", (cid,)):
            raise HTTPException(404, "channel not found")
        if db.one("SELECT COUNT(*) n FROM channels")["n"] <= 1:
            raise HTTPException(400, "至少保留一个频道")
        active = db.one(
            "SELECT COUNT(*) n FROM tasks WHERE channel_id=? AND status IN "
            "('pending_approval','queued','claimed','awaiting_pmo','running','review','blocked')", (cid,))["n"]
        if active:
            raise HTTPException(400, f"该频道还有 {active} 个未结束任务，先处理完再删")
        db.x("DELETE FROM messages WHERE channel_id=?", (cid,))
        db.x("DELETE FROM channels WHERE id=?", (cid,))
        return {"ok": True}

    # ---------- 任务类型（积木派单第一块） ----------
    @app.get("/api/task-types", dependencies=[Depends(require_overview_auth)])
    def list_task_types():
        return [pub_task_type(db, r) for r in
                db.q("SELECT * FROM task_types ORDER BY sort,id")]

    @app.post("/api/task-types", dependencies=[Depends(require_overview_auth)])
    def create_task_type(body: TaskTypeIn):
        if not body.name.strip():
            raise HTTPException(400, "类型名不能为空")
        if body.default_agent_id and not db.one(
                "SELECT id FROM agents WHERE id=?", (body.default_agent_id,)):
            raise HTTPException(400, "默认执行者不存在")
        if body.channel_id and not db.one(
                "SELECT id FROM channels WHERE id=?", (body.channel_id,)):
            raise HTTPException(400, "归属频道不存在")
        sort = body.sort if body.sort is not None else (
            db.one("SELECT COALESCE(MAX(sort),-1)+1 s FROM task_types")["s"])
        tid = db.x("INSERT INTO task_types(name,icon,default_agent_id,channel_id,sort,"
                   "enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                   (body.name.strip(), body.icon, body.default_agent_id or None,
                    body.channel_id or None, sort, int(body.enabled),
                    now_iso(), now_iso()))
        return pub_task_type(db, db.one("SELECT * FROM task_types WHERE id=?", (tid,)))

    @app.patch("/api/task-types/{tid}", dependencies=[Depends(require_overview_auth)])
    def patch_task_type(tid: int, body: TaskTypePatch):
        if not db.one("SELECT id FROM task_types WHERE id=?", (tid,)):
            raise HTTPException(404, "task type not found")
        if body.default_agent_id and not db.one(
                "SELECT id FROM agents WHERE id=?", (body.default_agent_id,)):
            raise HTTPException(400, "默认执行者不存在")
        if body.channel_id and not db.one(
                "SELECT id FROM channels WHERE id=?", (body.channel_id,)):
            raise HTTPException(400, "归属频道不存在")
        fields: dict[str, Any] = {}
        if body.name is not None:
            if not body.name.strip():
                raise HTTPException(400, "类型名不能为空")
            fields["name"] = body.name.strip()
        if body.icon is not None: fields["icon"] = body.icon
        if body.default_agent_id is not None:
            fields["default_agent_id"] = body.default_agent_id or None
        if body.channel_id is not None:
            fields["channel_id"] = body.channel_id or None
        if body.sort is not None: fields["sort"] = body.sort
        if body.enabled is not None: fields["enabled"] = int(body.enabled)
        if fields:
            fields["updated_at"] = now_iso()
            db.x(f"UPDATE task_types SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                 (*fields.values(), tid))
        return pub_task_type(db, db.one("SELECT * FROM task_types WHERE id=?", (tid,)))

    @app.delete("/api/task-types/{tid}", dependencies=[Depends(require_overview_auth)])
    def delete_task_type(tid: int):
        if not db.one("SELECT id FROM task_types WHERE id=?", (tid,)):
            raise HTTPException(404, "task type not found")
        db.x("UPDATE tasks SET type_id=NULL WHERE type_id=?", (tid,))
        db.x("DELETE FROM task_types WHERE id=?", (tid,))
        return {"ok": True}

    # ---------- agents ----------
    def load_worker_quota() -> Any:
        qpath = pathlib.Path(data_dir) / "worker-quota.json"
        if qpath.exists():
            try:
                return json.loads(qpath.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    @app.get("/api/agents", dependencies=[Depends(require_overview_auth)])
    def list_agents(request: Request, authorization: str = Header(default="")):
        rows = db.q("SELECT * FROM agents ORDER BY id")
        quota_data = load_worker_quota()
        authed = _service_token_ok(authorization) or bool(session_of(authorization))
        if authed:
            return [pub_agent(db, r, quota_data) for r in rows]
        # 内网免登录模式未带令牌：只给积木选人+健康诊断需要的瘦身字段，不回显配置
        out = []
        for r in rows:
            a = pub_agent(db, r, quota_data)
            out.append({k: a[k] for k in
                        ("id", "name", "adapter", "role", "tags", "enabled", "tier",
                         "slot", "slot_label",
                         "presence", "presence_label", "heartbeat_age_seconds",
                         "quota", "last_failure", "running", "awaiting")})
        return out

    @app.patch("/api/agents/{aid}/tier", dependencies=[Depends(require_overview_auth)])
    def patch_agent_tier(aid: int, body: TierIn):
        """只改分组（主力/备用），写 config.tier，不碰其它配置。"""
        if body.tier not in ("main", "backup"):
            raise HTTPException(400, "tier 只能是 main 或 backup")
        r = db.one("SELECT * FROM agents WHERE id=?", (aid,))
        if not r:
            raise HTTPException(404, "agent not found")
        cfg = {**jload(r["config"], {}), "tier": body.tier}
        db.x("UPDATE agents SET config=? WHERE id=?", (json.dumps(cfg), aid))
        return {"id": aid, "tier": body.tier}

    @app.patch("/api/agents/{aid}/slot",
               dependencies=[Depends(require_overview_auth)])
    def patch_agent_slot(aid: int, body: SlotIn):
        """只改分槽角色（video/code/writing/flex），写 config.slot。"""
        if body.slot not in batch4_mod.SLOTS:
            raise HTTPException(
                400, f"slot 只能是 {'/'.join(batch4_mod.SLOTS)}")
        r = db.one("SELECT * FROM agents WHERE id=?", (aid,))
        if not r:
            raise HTTPException(404, "agent not found")
        cfg = {**jload(r["config"], {}), "slot": body.slot}
        db.x("UPDATE agents SET config=? WHERE id=?", (json.dumps(cfg), aid))
        return {"id": aid, "slot": body.slot,
                "slot_label": batch4_mod.SLOT_LABELS[body.slot]}

    @app.get("/api/agents/stats", dependencies=[Depends(require_auth)])
    def agents_stats():
        """绩效/额度：今日/本周完成、成功率、在手；额度读 DATA_DIR/worker-quota.json。"""
        quota_data = None
        qpath = pathlib.Path(data_dir) / "worker-quota.json"
        if qpath.exists():
            try:
                quota_data = json.loads(qpath.read_text(encoding="utf-8"))
            except Exception:
                quota_data = None
        return compute_agent_stats(
            db.q("SELECT * FROM agents ORDER BY id"),
            db.q("SELECT id,agent_id,status,finished_at,updated_at FROM tasks"),
            quota_data)

    @app.post("/api/agents", dependencies=[Depends(require_auth)])
    def create_agent(body: AgentIn):
        if body.adapter not in ADAPTERS:
            raise HTTPException(400, f"adapter must be one of {sorted(ADAPTERS)}")
        aid = db.x("INSERT INTO agents(name,adapter,role,tags,enabled,health,concurrency,weight,config,created_at)"
                   " VALUES(?,?,?,?,?,'unknown',?,?,?,?)",
                   (body.name, body.adapter, body.role, json.dumps(body.tags), int(body.enabled),
                    body.concurrency, body.weight, json.dumps(body.config), now_iso()))
        a = pub_agent(db, db.one("SELECT * FROM agents WHERE id=?", (aid,)))
        publish("agent.updated", a)
        return a

    @app.patch("/api/agents/{aid}", dependencies=[Depends(require_auth)])
    def patch_agent(aid: int, body: AgentPatch):
        r = db.one("SELECT * FROM agents WHERE id=?", (aid,))
        if not r:
            raise HTTPException(404, "agent not found")
        if body.adapter is not None and body.adapter not in ADAPTERS:
            raise HTTPException(400, f"adapter must be one of {sorted(ADAPTERS)}")
        fields: dict[str, Any] = {}
        for k in ("name", "adapter", "role", "concurrency", "weight", "health"):
            v = getattr(body, k)
            if v is not None:
                fields[k] = v
        if body.tags is not None: fields["tags"] = json.dumps(body.tags)
        if body.enabled is not None: fields["enabled"] = int(body.enabled)
        if body.config is not None:
            merged = {**jload(r["config"], {}), **body.config}
            fields["config"] = json.dumps(merged)
        if fields:
            db.x(f"UPDATE agents SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                 (*fields.values(), aid))
        a = pub_agent(db, db.one("SELECT * FROM agents WHERE id=?", (aid,)))
        publish("agent.updated", a)
        return a

    @app.delete("/api/agents/{aid}", dependencies=[Depends(require_auth)])
    def delete_agent(aid: int):
        if not db.one("SELECT id FROM agents WHERE id=?", (aid,)):
            raise HTTPException(404, "agent not found")
        db.x("DELETE FROM agents WHERE id=?", (aid,))
        return {"ok": True}

    @app.post("/api/agents/models", dependencies=[Depends(require_auth)])
    async def agent_models(body: ModelsIn):
        """三段式配置：填地址+key 后自动拉取上游模型列表。"""
        base = norm_base(body.base_url or "")
        if not base:
            raise HTTPException(400, "请先填 API 地址")
        key = (body.api_key or "").strip()
        if not key and body.agent_id is not None:
            r = db.one("SELECT config FROM agents WHERE id=?", (body.agent_id,))
            if r:
                key, _ = secret_for(jload(r["config"], {}))
                key = key or ""
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=True, verify=tls_verify(base)) as client:
                resp = await client.get(f"{base}/models", headers=headers)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"连接上游失败：{str(e)[:200]}")
        if resp.status_code >= 400:
            raise HTTPException(502, f"上游 HTTP {resp.status_code}：{resp.text[:200]}")
        try:
            data = resp.json()
            items = data.get("data") or data.get("models") or []
            models = sorted({str(m.get("id") or m.get("name")) for m in items
                             if isinstance(m, dict) and (m.get("id") or m.get("name"))})
        except Exception:
            raise HTTPException(502, "上游模型列表格式无法解析")
        return {"models": models}

    @app.post("/api/agents/{aid}/token", dependencies=[Depends(require_auth)])
    def agent_token(aid: int):
        if not db.one("SELECT id FROM agents WHERE id=?", (aid,)):
            raise HTTPException(404, "agent not found")
        token = secrets.token_urlsafe(32)
        db.x("UPDATE agents SET token_hash=? WHERE id=?", (token_hash(token), aid))
        return {"token": token}

    @app.post("/api/agents/{aid}/ping", dependencies=[Depends(require_auth)])
    async def agent_ping(aid: int):
        r = db.one("SELECT * FROM agents WHERE id=?", (aid,))
        if not r:
            raise HTTPException(404, "agent not found")
        config = jload(r["config"], {})
        adapter = r["adapter"]
        ok, detail = False, ""
        if adapter == "mock":
            ok, detail = True, "mock 适配器正常"
        elif adapter == "muse_network":
            ok = bool(config.get("connection_id"))
            detail = "互联已配置，待 PMO 网关转发" if ok else "配置缺失：connection_id 未配置"
        else:
            url_key = {"openai_compatible": "base_url", "openai_video": "base_url",
                       "openai_image": "base_url", "code_render": "base_url",
                       "muse_relay": "relay_url",
                       "launcher_bridge": "bridge_url", "webhook_service": "webhook_url", "container_agent": "webhook_url"}[adapter]
            url = (config.get(url_key) or "").rstrip("/")
            if not url:
                detail = f"配置缺失：{url_key} 未配置"
            else:
                secret, err = secret_for(config)
                if err:
                    detail = err
                else:
                    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
                    probe = f"{url}/models" if adapter in ("openai_compatible", "openai_video", "openai_image", "code_render") else url
                    try:
                        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
                            resp = await client.get(probe, headers=headers)
                        ok = resp.status_code < 500
                        detail = f"HTTP {resp.status_code}"
                    except Exception as e:  # noqa: BLE001
                        detail = f"连接失败：{str(e)[:200]}"
        db.x("UPDATE agents SET health=?, last_heartbeat=? WHERE id=?",
             ("online" if ok else "offline", now_iso() if ok else r["last_heartbeat"], aid))
        publish("agent.updated", pub_agent(db, db.one("SELECT * FROM agents WHERE id=?", (aid,))))
        return {"ok": ok, "detail": detail}

    # ---------- feed / messages ----------
    # ---------- 附件上传 ----------
    @app.post("/api/upload", dependencies=[Depends(require_auth)])
    async def upload(file: UploadFile = File(...)):
        import secrets as _secrets
        raw = await file.read()
        if len(raw) > 50 * 1024 * 1024:
            raise HTTPException(413, "文件超过 50MB 上限")
        ext = pathlib.Path(file.filename or "").suffix.lower()[:10]
        name = f"{_secrets.token_hex(12)}{ext}"
        updir = pathlib.Path(data_dir) / "uploads"
        updir.mkdir(parents=True, exist_ok=True)
        (updir / name).write_bytes(raw)
        return {"name": file.filename or name, "url": f"/api/files/{name}",
                "size": len(raw), "mime": file.content_type or ""}

    @app.get("/api/files/{name}")
    def serve_file(name: str):
        if "/" in name or ".." in name:
            raise HTTPException(400, "bad name")
        f = pathlib.Path(data_dir) / "uploads" / name
        if not f.exists():
            raise HTTPException(404, "文件不存在")
        return FileResponse(f)

    @app.delete("/api/channels/{cid}/feed", dependencies=[Depends(require_auth)])
    def clear_feed(cid: int):
        """清屏：删本频道全部消息与已结束任务，执行中的任务保留。"""
        if not db.one("SELECT id FROM channels WHERE id=?", (cid,)):
            raise HTTPException(404, "频道不存在")
        running = [r["id"] for r in db.q(
            "SELECT id FROM tasks WHERE channel_id=? AND status IN ('claimed','awaiting_pmo','running')", (cid,))]
        if running:
            ph = ",".join("?" * len(running))
            db.x(f"DELETE FROM task_events WHERE task_id IN (SELECT id FROM tasks WHERE channel_id=? AND id NOT IN ({ph}))", (cid, *running))
            db.x(f"DELETE FROM tasks WHERE channel_id=? AND id NOT IN ({ph})", (cid, *running))
        else:
            db.x("DELETE FROM task_events WHERE task_id IN (SELECT id FROM tasks WHERE channel_id=?)", (cid,))
            db.x("DELETE FROM tasks WHERE channel_id=?", (cid,))
        db.x("DELETE FROM messages WHERE channel_id=?", (cid,))
        publish("feed.cleared", {"channel_id": cid})
        return {"ok": True, "kept_running": len(running)}

    @app.get("/api/channels/{cid}/feed", dependencies=[Depends(require_auth)])
    def feed(cid: int, limit: int = 100):
        if not db.one("SELECT id FROM channels WHERE id=?", (cid,)):
            raise HTTPException(404, "channel not found")
        items = []
        for r in db.q("SELECT * FROM messages WHERE channel_id=? ORDER BY id DESC LIMIT ?",
                      (cid, limit)):
            items.append({"kind": "message", **pub_message(r)})
        for r in db.q("SELECT * FROM tasks WHERE channel_id=? ORDER BY id DESC LIMIT ?",
                      (cid, limit)):
            t = pub_task(db, r, detail=True)
            items.append({"kind": "task", **t})
        items.sort(key=lambda x: (x["created_at"], x["id"]))
        return items[-limit:]

    @app.post("/api/channels/{cid}/messages", dependencies=[Depends(require_auth)])
    def post_message(cid: int, body: MessageIn):
        if not db.one("SELECT id FROM channels WHERE id=?", (cid,)):
            raise HTTPException(404, "channel not found")
        return add_message(cid, "leader", None, "总领导", body.body, body.attachments)

    # ---------- tasks ----------
    def needs_approval_check(body: TaskIn) -> bool:
        if body.needs_approval:
            return True
        text = f"{body.title}\n{body.body}".lower()
        return any(k.lower() in text for k in REDLINE_KEYWORDS)

    def create_task_internal(body: TaskIn, bg: BackgroundTasks):
        # 积木派单：类型带默认执行者与归属频道，手工选的执行者优先
        ttype = None
        if body.type_id is not None:
            ttype = db.one("SELECT * FROM task_types WHERE id=?", (body.type_id,))
            if not ttype:
                raise HTTPException(404, "task type not found")
            if not body.channel_id and ttype.get("channel_id"):
                body.channel_id = ttype["channel_id"]
            if not body.agent_id and ttype.get("default_agent_id"):
                agent = db.one("SELECT id FROM agents WHERE id=? AND enabled=1",
                               (ttype["default_agent_id"],))
                if agent:
                    body.agent_id = agent["id"]
                    if body.assign_mode == "auto":
                        body.assign_mode = "mention"
            if ttype["name"] not in body.tags:
                body.tags = [*body.tags, ttype["name"]]
        race_cfg = None
        if body.race:
            if not ttype or ttype["name"] != "代码开发":
                raise HTTPException(400, "Race 对抗模式仅代码开发类任务可选")
            if body.ledger_only:
                raise HTTPException(400, "台账卡不能开 Race")
            race_cfg = build_race_config(body)
            body.agent_id = race_cfg["agents"]["synth"]
            body.assign_mode = "mention"
        if not body.channel_id:
            first = db.one("SELECT id FROM channels ORDER BY sort,id LIMIT 1")
            if not first:
                raise HTTPException(400, "no channel available")
            body.channel_id = first["id"]
        if not db.one("SELECT id FROM channels WHERE id=?", (body.channel_id,)):
            raise HTTPException(404, "channel not found")
        if body.assign_mode not in ("auto", "mention", "broadcast"):
            raise HTTPException(400, "assign_mode must be auto|mention|broadcast")
        if body.assign_mode == "mention" and not body.agent_id:
            raise HTTPException(400, "mention 模式必须提供 agent_id")
        via_channel_default = ""
        if body.assign_mode == "auto" and not body.agent_id:
            text = f"{body.title}\n{body.body}"
            cands = [a for a in db.q("SELECT id,name FROM agents WHERE enabled=1")
                     if f"@{a['name']}" in text]
            if cands:
                hit = max(cands, key=lambda a: len(a["name"]))
                body.assign_mode = "mention"
                body.agent_id = hit["id"]
            elif body.use_channel_default:
                ch = db.one("SELECT default_agent_id FROM channels WHERE id=?", (body.channel_id,))
                da = (ch or {}).get("default_agent_id")
                if da:
                    agent = db.one("SELECT id,name FROM agents WHERE id=? AND enabled=1", (da,))
                    if agent:
                        body.assign_mode = "mention"
                        body.agent_id = agent["id"]
                        via_channel_default = agent["name"]
        # 脱敏红线（建单即明示）：指定/默认/@ 落到备用执行者且需求含
        # 强敏感内容 → 直接拒绝并建议改主力，不建单不派发。
        if not body.ledger_only:
            reason = batch4_mod.backup_block_reason(
                f"{body.title}\n{body.body}")
            if reason:
                targets = []
                if race_cfg:
                    targets = list(race_cfg["agents"].values())
                elif body.agent_id:
                    targets = [body.agent_id]
                for aid in targets:
                    ag = db.one("SELECT * FROM agents WHERE id=?", (aid,))
                    if ag and agent_tier(ag) == "backup":
                        raise HTTPException(
                            400, f"「{ag['name']}」是备用执行者：{reason}")
        if body.checklist_id is not None:
            if not db.one("SELECT id FROM checklist WHERE id=?", (body.checklist_id,)):
                raise HTTPException(404, "checklist item not found")
            # 防重复下发：同清单同指令（标题指纹）已有未结束任务则拒绝；
            # 旧任务没带 checklist_id 时按同频道同标题兜底比对。
            dup = db.one(
                "SELECT id,status FROM tasks WHERE title=? AND status IN"
                " ('pending_approval','queued','claimed','awaiting_pmo','running','review')"
                " AND (checklist_id=? OR (checklist_id IS NULL AND channel_id=?))"
                " ORDER BY id DESC LIMIT 1",
                (body.title.strip(), body.checklist_id, body.channel_id))
            if dup:
                raise HTTPException(
                    409, f"该清单已下发任务 #{dup['id']}（{dup['status']}），"
                         "勿重复下发；等它结束或先取消再下发。")
        approval = needs_approval_check(body)
        tid = db.x("INSERT INTO tasks(channel_id,title,body,tags,priority,assign_mode,status,agent_id,"
                   "needs_approval,attachments,auto_accept,skill_ids,checklist_id,type_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (body.channel_id, body.title.strip(), body.body, json.dumps(body.tags), body.priority,
                    body.assign_mode, "pending_approval" if approval else "queued",
                    body.agent_id, int(approval), json.dumps(body.attachments), int(body.auto_accept), json.dumps(body.skill_ids), body.checklist_id, body.type_id, now_iso(), now_iso()))
        if race_cfg:
            save_race(tid, race_cfg)
            add_event(tid, "race_created",
                      "Race 对抗模式：方案 "
                      f"{race_cfg['agent_names']['a']} / {race_cfg['agent_names']['b']}"
                      f"，合成 {race_cfg['agent_names']['synth']}"
                      f"，验收 {race_cfg['agent_names']['verify']}"
                      + ("（红线需求，先等拍板）" if approval else ""))
        add_event(tid, "created", f"总领导下发（{body.assign_mode}）")
        if body.assign_mode == "auto" and batch4_mod.sensitive_hits(
                f"{body.title}\n{body.body}"):
            add_event(tid, "backup_excluded",
                      "需求含敏感内容，自动认领已排除备用执行者"
                      "（脱敏红线），只在主力里选")
        if via_channel_default:
            add_event(tid, "channel_default", f"频道默认成员：{via_channel_default}")
        task = get_task(tid)
        publish("task.created", pub_task(db, task))
        if approval:
            add_event(tid, "approval_requested", "命中红线/标记需审批")
            add_message(body.channel_id, "system", None, "系统",
                        f"⚠️ 任务「{body.title}」命中红线（发布/付款/删除/凭据/危险命令）或标记需审批，"
                        "已进待审批，批准后才派发。")
            publish("approval.requested", pub_task(db, task))
            schedule_notify("pending_approval", task)
            return pub_task(db, task)
        if body.ledger_only:
            add_event(tid, "ledger_created", "台账卡：只记账不派发")
            return pub_task(db, get_task(tid))
        if race_cfg:
            return pub_task(db, start_race(tid, bg))
        return pub_task(db, dispatch(task, bg))

    @app.post("/api/tasks", dependencies=[Depends(require_overview_auth)])
    def create_task(body: TaskIn, bg: BackgroundTasks):
        return create_task_internal(body, bg)

    # ---------- 幕僚长：给目标拆解 ----------
    @app.post("/api/plan", dependencies=[Depends(require_auth)])
    async def plan_goal(body: PlanIn):
        goal = (body.goal or "").strip()
        if not goal:
            raise HTTPException(400, "请先输入目标")
        channel = None
        if body.channel_id is not None:
            channel = db.one("SELECT * FROM channels WHERE id=?", (body.channel_id,))
            if not channel:
                raise HTTPException(404, "channel not found")
        agent = None
        if body.agent_id:
            agent = db.one("SELECT * FROM agents WHERE id=?", (body.agent_id,))
            if not agent:
                raise HTTPException(404, "拆解成员不存在")
        elif channel and channel.get("default_agent_id"):
            agent = db.one("SELECT * FROM agents WHERE id=? AND enabled=1",
                           (channel["default_agent_id"],))
        if agent is None:
            agent = (db.one("SELECT * FROM agents WHERE enabled=1 AND adapter='openai_compatible'"
                            " ORDER BY id LIMIT 1")
                     or db.one("SELECT * FROM agents WHERE enabled=1 AND adapter='container_agent'"
                               " ORDER BY id LIMIT 1")
                     or db.one("SELECT * FROM agents WHERE enabled=1 ORDER BY id LIMIT 1"))
        if agent is None:
            raise HTTPException(400, "没有启用的成员可做拆解，请先在智能体管理里启用一个对话成员")
        if agent["adapter"] != "openai_compatible":
            raise HTTPException(
                400, f"「{agent['name']}」是 {agent['adapter']} 类型，没有直连对话接口，"
                     "幕僚长拆解请换一个对话成员（OpenAI 兼容 API）再试。")
        config = jload(agent["config"], {})
        base = norm_base(config.get("base_url") or "")
        model = (config.get("models") or [config.get("model") or ""])[0]
        if not base or not model:
            raise HTTPException(400, f"「{agent['name']}」配置缺失：base_url/model 未配置，无法拆解。")
        secret, err = secret_for(config)
        if err:
            raise HTTPException(400, f"「{agent['name']}」{err}。")
        headers = {"Content-Type": "application/json"}
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        members = db.q("SELECT name,role,tags FROM agents WHERE enabled=1 ORDER BY id")
        member_lines = "\n".join(
            f"- {m['name']}（{m['role'] or '成员'}；标签：{', '.join(jload(m['tags'], [])) or '无'}）"
            for m in members) or "- （暂无启用成员）"
        system = (
            "你是公司幕僚长。把总领导给的目标拆解成可直接派发的子任务。"
            "只输出一个 JSON 数组，不要任何解释、不要 markdown 代码块。"
            '数组元素格式：{"title":"子任务标题","body":"具体要做什么、背景与范围",'
            '"assignee_hint":"建议负责人（从成员名单里选名字，没有合适的留空）",'
            '"acceptance":"验收标准（可核查的完成条件）"}。'
            "拆 3-8 条，每条能独立交付、标题简短、正文具体、验收标准可核查。")
        user = (f"目标：{goal}\n"
                f"频道：{channel['name'] if channel else '总指挥'}\n"
                f"可用成员：\n{member_lines}"
                + memory_context_text(db, body.channel_id))
        try:
            async with httpx.AsyncClient(
                    timeout=180, follow_redirects=True,
                    verify=(False if config.get("insecure_tls") else tls_verify(base))) as client:
                resp = await client.post(f"{base}/chat/completions", headers=headers, json={
                    "model": model, "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user}]})
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"连接拆解成员「{agent['name']}」失败：{str(e)[:200]}")
        if resp.status_code >= 400:
            raise HTTPException(502, f"拆解成员上游 HTTP {resp.status_code}：{resp.text[:300]}")
        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except Exception:
            raise HTTPException(502, f"拆解成员返回的不是预期 JSON：{resp.text[:200]}")
        items = parse_plan_text(str(content or ""))
        if not items:
            items = [{"title": goal[:80], "body": goal, "assignee_hint": "", "acceptance": ""}]
        enabled = db.q("SELECT id,name FROM agents WHERE enabled=1 ORDER BY id")
        for it in items:
            hint = it.get("assignee_hint") or ""
            hit = next((a for a in enabled if a["name"] == hint), None) or \
                next((a for a in enabled if hint and (hint in a["name"] or a["name"] in hint)), None)
            it["agent_id"] = hit["id"] if hit else None
        return {"goal": goal, "channel_id": body.channel_id,
                "planner": {"id": agent["id"], "name": agent["name"]}, "items": items}

    @app.post("/api/plan/confirm", dependencies=[Depends(require_auth)])
    def plan_confirm(body: PlanConfirmIn, bg: BackgroundTasks):
        if not db.one("SELECT id FROM channels WHERE id=?", (body.channel_id,)):
            raise HTTPException(404, "channel not found")
        items = [i for i in body.items if (i.title or "").strip()]
        if not items:
            raise HTTPException(400, "没有可派发的子任务（标题不能为空）")
        created = []
        for it in items[:20]:
            text = (it.body or "").strip() or it.title.strip()
            if (it.acceptance or "").strip():
                text += f"\n\n【验收标准】\n{it.acceptance.strip()}"
            if (body.goal or "").strip():
                text += f"\n\n【所属目标】\n{body.goal.strip()}"
            created.append(create_task_internal(TaskIn(
                channel_id=body.channel_id, title=it.title.strip()[:80], body=text,
                assign_mode="mention" if it.agent_id else "auto",
                agent_id=it.agent_id or None,
                use_channel_default=not it.agent_id), bg))
        add_message(body.channel_id, "system", None, "系统",
                    f"🎯 幕僚长已拆解目标并派发 {len(created)} 条子任务"
                    + (f"：{body.goal.strip()[:80]}" if (body.goal or "").strip() else "。"))
        return {"created": len(created), "tasks": created}

    # ---------- 公司记忆 ----------
    @app.get("/api/memories", dependencies=[Depends(require_auth)])
    def list_memories(channel_id: Optional[int] = None, q: str = ""):
        sql, args = "SELECT * FROM memories WHERE 1=1", []
        if channel_id is not None:
            sql += " AND channel_id=?"; args.append(channel_id)
        if (q or "").strip():
            sql += " AND (title LIKE ? OR content LIKE ?)"
            args += [f"%{q.strip()}%", f"%{q.strip()}%"]
        sql += " ORDER BY id DESC LIMIT 200"
        return [pub_memory(r) for r in db.q(sql, tuple(args))]

    @app.post("/api/memories", dependencies=[Depends(require_auth)])
    def create_memory(body: MemoryIn):
        if not (body.title or "").strip():
            raise HTTPException(400, "记忆标题不能为空")
        if body.channel_id is not None and not db.one(
                "SELECT id FROM channels WHERE id=?", (body.channel_id,)):
            raise HTTPException(404, "channel not found")
        mid = db.x("INSERT INTO memories(title,content,source_task_id,channel_id,created_at)"
                   " VALUES(?,?,NULL,?,?)",
                   (body.title.strip(), (body.content or "").strip(), body.channel_id, now_iso()))
        return pub_memory(db.one("SELECT * FROM memories WHERE id=?", (mid,)))

    @app.delete("/api/memories/{mid}", dependencies=[Depends(require_auth)])
    def delete_memory(mid: int):
        if not db.one("SELECT id FROM memories WHERE id=?", (mid,)):
            raise HTTPException(404, "memory not found")
        db.x("DELETE FROM memories WHERE id=?", (mid,))
        return {"ok": True}

    @app.get("/api/tasks", dependencies=[Depends(require_auth)])
    def list_tasks(status: str = "", channel_id: Optional[int] = None):
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
        if status:
            sql += " AND status=?"; args.append(status)
        if channel_id is not None:
            sql += " AND channel_id=?"; args.append(channel_id)
        sql += " ORDER BY id DESC LIMIT 500"
        return [pub_task(db, r) for r in db.q(sql, tuple(args))]

    @app.get("/api/tasks/{tid}", dependencies=[Depends(require_overview_auth)])
    def task_detail(tid: int):
        task = get_task(tid)
        out = pub_task(db, task, detail=True)
        out["shadow"] = shadow_info(task)
        # 原生穿透：按执行者类型给真实入口信息，没有的不编造
        agent_row = db.one("SELECT * FROM agents WHERE id=?",
                           (task["agent_id"],)) if task.get("agent_id") else None
        agent_pub = None
        if agent_row:
            agent_pub = {**agent_row,
                         "config": jload(agent_row.get("config"), {})}
        out["native"] = batch4_mod.native_entry(
            agent_pub, tid,
            os.environ.get("AGENT_WORKSPACE_DIR", "").strip())
        out["agent_slot"] = (batch4_mod.agent_slot(
            jload(agent_row.get("config"), {})) if agent_row else None)
        out["wanted_slot"] = task_wanted_slot(task)
        # 交接包：本任务被转交生成的包，或本任务续跑引用的包
        pack_files = batch4_mod.list_handoff_files(data_dir, tid)
        pack_path = f"data/handoffs/task-{tid}/" if pack_files else None
        if not pack_files and task.get("handoff_path"):
            m = _re_mod.search(r"task-(\d+)", str(task["handoff_path"]))
            if m:
                pack_files = batch4_mod.list_handoff_files(
                    data_dir, int(m.group(1)))
                pack_path = task["handoff_path"] if pack_files else None
        out["handoff"] = ({"path": pack_path, "files": pack_files}
                          if pack_files else None)
        # 审阅 diff：有上一快照才给文件差异摘要
        out["diff_summary"] = None
        if out["shadow"].get("available"):
            snaps = shadow_mod.list_snapshots(
                data_dir, out["shadow"]["target_task_id"])
            out["diff_summary"] = batch4_mod.snapshot_diff_summary(
                data_dir, out["shadow"]["target_task_id"], snaps)
        return out

    @app.get("/api/tasks/{tid}/handoff",
             dependencies=[Depends(require_overview_auth)])
    def task_handoff(tid: int):
        task = get_task(tid)
        files = batch4_mod.list_handoff_files(data_dir, tid)
        src_id = tid
        if not files and task.get("handoff_path"):
            m = _re_mod.search(r"task-(\d+)", str(task["handoff_path"]))
            if m:
                src_id = int(m.group(1))
                files = batch4_mod.list_handoff_files(data_dir, src_id)
        return {"task_id": tid, "source_task_id": src_id,
                "path": f"data/handoffs/task-{src_id}/" if files else None,
                "files": files}

    @app.get("/api/tasks/{tid}/handoff/files/{rel:path}",
             dependencies=[Depends(require_overview_auth)])
    def task_handoff_file(tid: int, rel: str):
        task = get_task(tid)
        f = batch4_mod.handoff_file_path(data_dir, tid, rel)
        if f is None and task.get("handoff_path"):
            m = _re_mod.search(r"task-(\d+)", str(task["handoff_path"]))
            if m:
                f = batch4_mod.handoff_file_path(
                    data_dir, int(m.group(1)), rel)
        if f is None:
            raise HTTPException(404, "交接包文件不存在")
        return FileResponse(f, filename=f.name)

    # ---------- Shadow 快照接口 ----------
    def _shadow_target(tid: int) -> tuple[dict, dict]:
        task = get_task(tid)
        info = shadow_info(task)
        if not info["available"]:
            raise HTTPException(409, info["reason"])
        return task, info

    @app.get("/api/tasks/{tid}/snapshots",
             dependencies=[Depends(require_overview_auth)])
    def list_task_snapshots(tid: int):
        task = get_task(tid)
        info = shadow_info(task)
        if not info["available"]:
            return {**info, "snapshots": []}
        return {**info, "snapshots": shadow_mod.list_snapshots(
            data_dir, info["target_task_id"])}

    @app.post("/api/tasks/{tid}/snapshots",
              dependencies=[Depends(require_overview_auth)])
    def create_task_snapshot(tid: int, body: SnapshotIn):
        task, info = _shadow_target(tid)
        try:
            snap = shadow_mod.create_snapshot(
                os.environ.get("AGENT_WORKSPACE_DIR", "").strip(), data_dir,
                info["target_task_id"], body.label.strip() or "手动快照",
                {"title": task["title"], "body": task["body"],
                 "result": task.get("result")})
        except shadow_mod.ShadowError as e:
            raise HTTPException(400, str(e))
        add_event(tid, "shadow_snapshot",
                  f"手动快照 task-{info['target_task_id']}：{snap['id']}"
                  f"（{snap['files']} 文件）")
        return {"ok": True, "snapshot": snap, **info,
                "snapshots": shadow_mod.list_snapshots(
                    data_dir, info["target_task_id"])}

    @app.post("/api/tasks/{tid}/snapshots/{sid}/rollback",
              dependencies=[Depends(require_overview_auth)])
    def rollback_task_snapshot(tid: int, sid: str):
        task, info = _shadow_target(tid)
        try:
            out = shadow_mod.rollback(
                os.environ.get("AGENT_WORKSPACE_DIR", "").strip(), data_dir,
                info["target_task_id"], sid)
        except shadow_mod.ShadowError as e:
            raise HTTPException(400, str(e))
        add_event(tid, "shadow_rollback",
                  f"已回滚 task-{info['target_task_id']} 工作区到快照 {sid}"
                  f"（回滚前自动快照 {out['pre_rollback_snapshot']['id']}）")
        add_message(task["channel_id"], "system", None, "系统",
                    f"↩️ 任务「{task['title']}」工作区已回滚到快照 {sid}"
                    "（只恢复该任务目录，回滚前状态已自动快照）")
        return {**out, **info,
                "snapshots": shadow_mod.list_snapshots(
                    data_dir, info["target_task_id"])}

    @app.post("/api/tasks/{tid}/approve", dependencies=[Depends(require_overview_auth)])
    def approve_task(tid: int, body: OpinionIn, bg: BackgroundTasks):
        task = get_task(tid)
        if task["status"] != "pending_approval":
            raise HTTPException(409, "task is not pending approval")
        add_event(tid, "approved", body.opinion or "总领导批准")
        add_message(task["channel_id"], "leader", None, "总领导",
                    f"✅ 批准任务「{task['title']}」{('：' + body.opinion) if body.opinion else ''}")
        set_task(tid, status="queued")
        if race_config(get_task(tid)):
            return pub_task(db, start_race(tid, bg))
        return pub_task(db, dispatch(get_task(tid), bg))

    @app.post("/api/tasks/{tid}/reject", dependencies=[Depends(require_overview_auth)])
    def reject_task(tid: int, body: OpinionIn):
        task = get_task(tid)
        if task["status"] != "pending_approval":
            raise HTTPException(409, "task is not pending approval")
        add_event(tid, "rejected", body.opinion)
        r = set_task(tid, status="cancelled", error=f"审批驳回：{body.opinion}", finished_at=now_iso())
        add_message(task["channel_id"], "leader", None, "总领导",
                    f"🚫 驳回任务「{task['title']}」：{body.opinion}")
        return pub_task(db, r)

    @app.post("/api/tasks/{tid}/reroute", dependencies=[Depends(require_auth)])
    def reroute_task(tid: int, body: RerouteIn, bg: BackgroundTasks):
        task = get_task(tid)
        if race_config(task):
            raise HTTPException(409, "Race 任务不能改派（阶段子任务已按选定执行者编排）；"
                                     "要换阵容请取消后新建 Race")
        if task["status"] in ("done", "cancelled", "pending_approval", "superseded"):
            raise HTTPException(409, f"cannot reroute task in status {task['status']}")
        # 粘性会话：不指定改派对象默认仍锁原执行者（不可用才自动认领）
        target_id = body.agent_id
        sticky_note = ""
        if target_id is None and task.get("agent_id"):
            orig = db.one("SELECT * FROM agents WHERE id=?",
                          (task["agent_id"],))
            if orig and orig["enabled"] and orig["health"] not in (
                    "offline", "unhealthy"):
                target_id = orig["id"]
                sticky_note = f"（粘性会话，默认原执行者 {orig['name']}）"
        if target_id:
            ag = db.one("SELECT * FROM agents WHERE id=?", (target_id,))
            if ag and agent_tier(ag) == "backup":
                reason = batch4_mod.backup_block_reason(
                    f"{task['title']}\n{task.get('body') or ''}")
                if reason:
                    raise HTTPException(
                        400, f"「{ag['name']}」是备用执行者：{reason}")
        add_event(tid, "reroute",
                  f"总领导改派{('给 agent ' + str(target_id)) if target_id else '（自动认领）'}"
                  + sticky_note)
        set_task(tid, status="queued", result=None, error=None, finished_at=None)
        return pub_task(db, dispatch(get_task(tid), bg, force_agent_id=target_id))

    @app.post("/api/tasks/{tid}/cancel", dependencies=[Depends(require_overview_auth)])
    def cancel_task(tid: int):
        task = get_task(tid)
        if task["status"] in ("done", "cancelled", "superseded"):
            raise HTTPException(409, f"cannot cancel task in status {task['status']}")
        add_event(tid, "cancelled", "总领导取消")
        r = set_task(tid, status="cancelled", finished_at=now_iso())
        if race_config(task):
            for c in db.q("SELECT id FROM tasks WHERE parent_id=?"
                          " AND race_stage IS NOT NULL AND status IN"
                          " ('queued','claimed','running','awaiting_pmo','blocked')",
                          (tid,)):
                add_event(c["id"], "cancelled", "Race 父任务取消，阶段子任务一并取消")
                set_task(c["id"], status="cancelled", finished_at=now_iso())
        add_message(task["channel_id"], "system", None, "系统", f"任务「{task['title']}」已取消。")
        return pub_task(db, r)


    # ---------- 中途追加指令 / 换执行者续跑 ----------
    STEERABLE = ("queued", "claimed", "running", "awaiting_pmo", "blocked")
    SWITCHABLE = ("queued", "claimed", "running", "awaiting_pmo", "blocked")

    @app.post("/api/tasks/{tid}/steer", dependencies=[Depends(require_overview_auth)])
    def steer_task(tid: int, body: SteerIn):
        task = get_task(tid)
        content = (body.content or "").strip()
        if not content:
            raise HTTPException(400, "追加指令不能为空")
        if task["status"] not in STEERABLE:
            raise HTTPException(409, f"任务状态 {task['status']} 不能追加指令"
                                     "（只支持在办/阻塞任务）")
        agent = db.one("SELECT * FROM agents WHERE id=?", (task["agent_id"],)) \
            if task["agent_id"] else None
        adapter = agent["adapter"] if agent else ""
        if race_config(task):
            state, channel = "recorded", "race"
            note = "已记录（Race 已派发阶段无法中途注入，阶段结果在详情里看）"
            delivered_at = None
        elif task["status"] == "queued":
            # 还没开工：直接并入需求正文，开工即生效——真送达
            state, channel = "delivered", "merged_into_body"
            note = "已并入需求，执行开始即生效"
            set_task(tid, body=(task["body"] or "") +
                     f"\n\n【中途追加指令】{content}")
            delivered_at = now_iso()
        elif adapter == "container_agent":
            state, channel = "recorded", "container_poll"
            note = "已记录，容器智能体下一步进前取走注入，取走后显示已送达"
            delivered_at = None
        elif adapter == "muse_network":
            state, channel = "recorded", "network"
            note = "已记录，待执行者查看（互联成员需经网关转发，本轮不保证中途送达）"
            delivered_at = None
        elif adapter in ("muse_relay", "launcher_bridge"):
            state, channel = "recorded", adapter
            note = "已记录，待执行者查看（已派出的单无法中途注入，续跑/重派时自动带入）"
            delivered_at = None
        else:
            state, channel = "recorded", adapter or "unassigned"
            note = "已记录，待执行者查看（本轮执行无法中途注入，续跑/重派时自动带入）"
            delivered_at = None
        sid = db.x("INSERT INTO task_steers(task_id,content,state,channel,note,"
                   "created_at,delivered_at) VALUES(?,?,?,?,?,?,?)",
                   (tid, content, state, channel, note, now_iso(), delivered_at))
        add_event(tid, "steer", f"追加指令（{state}）：{content[:500]}")
        publish("task.updated", pub_task(db, get_task(tid)))
        return {"ok": True, "steer": db.one("SELECT * FROM task_steers WHERE id=?",
                                            (sid,)),
                "delivery_note": note}

    def build_handover(task: dict, note: str = "") -> str:
        events = db.q("SELECT kind,detail,created_at FROM task_events"
                      " WHERE task_id=? ORDER BY id", (task["id"],))
        progress = [e for e in events if e["kind"] in
                    ("progress", "started", "relay_progress", "bridge_progress",
                     "relay_dispatched", "bridge_dispatched", "enqueued",
                     "awaiting_pmo", "blocked", "failed")][-20:]
        steers = db.q("SELECT content,state FROM task_steers WHERE task_id=?"
                      " ORDER BY id", (task["id"],))
        artifacts = jload(task.get("artifacts"), [])
        atts = jload(task.get("attachments"), [])
        lines = [
            f"【续跑交接】这是任务 #{task['id']}「{task['title']}」换执行者后的续跑单。",
            "原执行者已停止（原卡标记已转交），请接着已完成的部分继续，"
            "不要从头重做已完成的工作；先核对下面的进度与产物再动手。",
            "", "【原需求】", task["body"] or task["title"],
        ]
        if note.strip():
            lines += ["", "【换人备注】", note.strip()]
        if progress:
            lines += ["", "【已完成部分 / 进度日志】"] + \
                [f"- [{e['created_at']}] {e['kind']}：{e['detail']}" for e in progress]
        if task.get("result"):
            lines += ["", "【原执行者已产出的部分结果】", str(task["result"])[:4000]]
        if task.get("error"):
            lines += ["", "【原任务阻塞/错误】", str(task["error"])[:1000]]
        if artifacts:
            lines += ["", "【已有产物】"] + \
                [f"- {a.get('name') or '产物'}：{a.get('url') or a}" if isinstance(a, dict)
                 else f"- {a}" for a in artifacts]
        if atts:
            lines += ["", "【原附件】"] + \
                [f"- {a.get('name') or a.get('url') or a}" if isinstance(a, dict)
                 else f"- {a}" for a in atts]
        if steers:
            lines += ["", "【中途追加指令记录（全部有效，冲突处以最新为准）】"] + \
                [f"- {x['content']}" for x in steers]
        return "\n".join(lines)

    @app.post("/api/tasks/{tid}/switch", dependencies=[Depends(require_overview_auth)])
    def switch_task(tid: int, body: SwitchIn, bg: BackgroundTasks):
        """粘性会话 + 标准交接包：不传 agent_id 默认锁原执行者续跑
        （原执行者不可用才报错要求另选）；传了就是换人。两种都生成
        data/handoffs/task-<原id>/ 交接包，续跑需求引用包路径，
        下一棒读包续跑；原卡冻结 superseded 防重复执行。"""
        task = get_task(tid)
        if race_config(task):
            raise HTTPException(409, "Race 任务不能换执行者续跑（会打断对抗编排）；"
                                     "要换阵容请取消后新建 Race")
        if task["status"] not in SWITCHABLE:
            raise HTTPException(409, f"任务状态 {task['status']} 不能换执行者"
                                     "（只支持在办/阻塞任务）")
        sticky = body.agent_id is None or body.agent_id == task["agent_id"]
        target_id = body.agent_id if body.agent_id is not None \
            else task["agent_id"]
        if not target_id:
            raise HTTPException(400, "原任务未指派执行者，请选一位续跑执行者")
        agent = db.one("SELECT * FROM agents WHERE id=?", (target_id,))
        if not agent:
            raise HTTPException(404, "新执行者不存在")
        if not agent["enabled"]:
            raise HTTPException(
                400, f"「{agent['name']}」未启用"
                     + ("（原执行者不可用，请另选执行者续跑）" if sticky
                        else "，先启用再换"))
        old_agent = db.one("SELECT name FROM agents WHERE id=?",
                           (task["agent_id"],)) if task["agent_id"] else None
        handover = build_handover(task, body.note)
        if agent_tier(agent) == "backup":
            reason = batch4_mod.backup_block_reason(handover)
            if reason:
                raise HTTPException(
                    400, f"「{agent['name']}」是备用执行者：{reason}")
        # 标准交接包落盘（包内脱敏、无凭据），续跑需求引用包路径
        type_name = None
        if task.get("type_id"):
            trow = db.one("SELECT name FROM task_types WHERE id=?",
                          (task["type_id"],))
            type_name = trow["name"] if trow else None
        pack_task = {**task,
                     "attachments_list": jload(task.get("attachments"), []),
                     "artifacts_list": jload(task.get("artifacts"), [])}
        pack = batch4_mod.write_handoff(
            data_dir, pack_task,
            old_agent["name"] if old_agent else None, agent["name"],
            note=body.note, type_name=type_name,
            events=db.q("SELECT kind,detail,created_at FROM task_events"
                        " WHERE task_id=? ORDER BY id", (tid,)),
            steers=db.q("SELECT content,state FROM task_steers"
                        " WHERE task_id=? ORDER BY id", (tid,)),
            created_at=now_iso())
        handover += (f"\n\n【交接包】标准交接包在 `{pack['path']}`"
                     "（工作台 data 目录下：task.json + context.md + "
                     "handoff.md + inputs/ + artifacts/），"
                     "先读 context.md 核对已完成部分再续跑。")
        # 红线未批过的原卡续跑仍要审批，不借换人绕过；已批/非红线直接派发
        approved = bool(db.one("SELECT id FROM task_events WHERE task_id=?"
                               " AND kind='approved'", (tid,)))
        need_approval = bool(task["needs_approval"]) and not approved
        title = task["title"] if task["title"].endswith("（续跑）") \
            else task["title"] + "（续跑）"
        new_id = db.x(
            "INSERT INTO tasks(channel_id,title,body,tags,priority,assign_mode,"
            "status,agent_id,needs_approval,attachments,auto_accept,skill_ids,"
            "type_id,handoff_path,created_at,updated_at)"
            " VALUES(?,?,?,?,?,'mention',?,?,?,?,?,?,?,?,?,?)",
            (task["channel_id"], title, handover, task["tags"], task["priority"],
             "pending_approval" if need_approval else "queued", target_id,
             int(need_approval), task.get("attachments") or "[]",
             task.get("auto_accept") or 0, task.get("skill_ids") or "[]",
             task.get("type_id"), pack["path"], now_iso(), now_iso()))
        add_event(new_id, "handover_from",
                  f"由任务 #{tid} "
                  + ("粘性会话原执行者续跑" if sticky else "换执行者续跑")
                  + f"（{old_agent['name'] if old_agent else '未指派'}"
                    f" → {agent['name']}），交接包 {pack['path']}")
        add_event(tid, "handoff_pack",
                  f"已生成标准交接包 {pack['path']}"
                  f"（{len(pack['files'])} 个文件）")
        # 原卡冻结为已转交：原执行者还在跑也以此为准，迟到回调不再覆盖
        was_running = task["status"] in ("claimed", "running", "awaiting_pmo")
        add_event(tid, "superseded",
                  f"已转交续跑任务 #{new_id}（新执行者 {agent['name']}）；"
                  + ("原执行者可能还在跑，已标记 superseded 取消其交付资格，"
                     "防重复执行" if was_running else "原卡停止推进"))
        set_task(tid, status="superseded", finished_at=now_iso(),
                 error=f"已转交续跑任务 #{new_id}（{agent['name']}）"
                       + ("；原执行已取消（superseded），防重复执行" if was_running else ""))
        add_message(task["channel_id"], "system", None, "系统",
                    f"任务「{task['title']}」"
                    + ("粘性会话原执行者续跑" if sticky else "已换执行者续跑")
                    + f"：{old_agent['name'] if old_agent else '未指派'}"
                      f" → {agent['name']}（新任务 #{new_id}），"
                      f"交接包 {pack['path']}，原卡 #{tid} 已标记转交。")
        if need_approval:
            add_event(new_id, "approval_requested", "红线任务换人续跑，仍需审批")
            publish("approval.requested", pub_task(db, get_task(new_id)))
            new_task = pub_task(db, get_task(new_id))
        else:
            new_task = pub_task(db, dispatch(get_task(new_id), bg))
        return {"ok": True, "task": new_task, "sticky": sticky,
                "superseded_task_id": tid, "new_task_id": new_id,
                "handoff": pack,
                "note": f"原任务 #{tid} 已标记已转交，新任务 #{new_id} "
                        f"由 {agent['name']} 续跑，交接包 {pack['path']}"
                        + ("（红线未批，先进等你拍板）" if need_approval else "")}

    @app.delete("/api/tasks/{tid}", dependencies=[Depends(require_auth)])
    def delete_task(tid: int):
        task = get_task(tid)
        if task["status"] in ("claimed", "awaiting_pmo", "running"):
            raise HTTPException(409, "任务执行中，先取消再删除")
        ids = [tid] + [r["id"] for r in db.q("SELECT id FROM tasks WHERE parent_id=?", (tid,))]
        for i in ids:
            db.x("DELETE FROM task_events WHERE task_id=?", (i,))
            db.x("DELETE FROM tasks WHERE id=?", (i,))
        try:
            if sync_checklist_status(db, task.get("checklist_id")):
                publish("checklist.updated", {"id": task.get("checklist_id")})
        except Exception:
            pass
        publish("task.deleted", {"id": tid, "channel_id": task["channel_id"]})
        return {"ok": True}

    @app.post("/api/tasks/{tid}/review", dependencies=[Depends(require_auth)])
    def review_task(tid: int, body: ReviewIn, bg: BackgroundTasks):
        task = get_task(tid)
        if task["status"] != "review":
            raise HTTPException(409, "task is not in review")
        if body.action == "accept":
            add_event(tid, "review_accept", body.opinion)
            r = set_task(tid, status="done", finished_at=now_iso())
            add_message(task["channel_id"], "leader", None, "总领导",
                        f"🎉 验收通过「{task['title']}」{('：' + body.opinion) if body.opinion else ''}")
            return pub_task(db, r)
        if body.action == "return":
            add_event(tid, "review_return", body.opinion)
            add_message(task["channel_id"], "leader", None, "总领导",
                        f"↩️ 退回重做「{task['title']}」：{body.opinion}")
            set_task(tid, status="queued", result=None, error=body.opinion)
            return pub_task(db, dispatch(get_task(tid), bg))
        raise HTTPException(400, "action must be accept|return")

    @app.post("/api/tasks/{tid}/artifact-review",
              dependencies=[Depends(require_overview_auth)])
    def artifact_review(tid: int, body: ArtifactReviewIn,
                        bg: BackgroundTasks):
        """制品审阅区三操作：confirm 确认交付（标 reviewed）/
        return 打回重做（带意见建重做任务派原执行者）/
        peer 转交评审（选执行者建评审任务）。原卡历史不删。"""
        task = get_task(tid)
        if task["status"] not in ("done", "review"):
            raise HTTPException(
                409, f"任务状态 {task['status']} 不能审阅（只支持已交付/待验收）")
        opinion = (body.opinion or "").strip()
        if body.action == "confirm":
            add_event(tid, "reviewed", opinion or "确认交付")
            fields = {"reviewed_at": now_iso()}
            if task["status"] == "review":
                fields.update(status="done", finished_at=now_iso())
            r = set_task(tid, **fields)
            add_message(task["channel_id"], "leader", None, "总领导",
                        f"✅ 确认交付「{task['title']}」"
                        + (f"：{opinion}" if opinion else ""))
            return {"ok": True, "action": "confirm",
                    "task": pub_task(db, r),
                    "note": f"任务 #{tid} 已确认交付"}
        if body.action not in ("return", "peer"):
            raise HTTPException(400, "action 只能是 confirm|return|peer")
        if body.action == "return":
            if not opinion:
                raise HTTPException(400, "打回重做请写明意见")
            target_id = task.get("agent_id")
            target = db.one("SELECT * FROM agents WHERE id=?",
                            (target_id,)) if target_id else None
            if target and not target["enabled"]:
                target, target_id = None, None  # 原执行者不可用→自动认领
            title = task["title"] + "（重做）"
            new_body = (
                f"【打回重做】原任务 #{tid}「{task['title']}」审阅未通过，"
                "请按意见重做，不要只改表面。\n\n【审阅意见】\n" + opinion
                + "\n\n【原需求】\n" + (task["body"] or task["title"])
                + "\n\n【上一版结果（供对照，避免重蹈）】\n"
                + str(task.get("result") or "（无）")[:4000])
            # 红线未批过的原卡重做仍要审批
            approved = bool(db.one(
                "SELECT id FROM task_events WHERE task_id=?"
                " AND kind='approved'", (tid,)))
            need_approval = bool(task["needs_approval"]) and not approved
        else:  # peer
            if not body.agent_id:
                raise HTTPException(400, "转交评审请选评审执行者")
            target_id = body.agent_id
            target = db.one("SELECT * FROM agents WHERE id=?", (target_id,))
            if not target:
                raise HTTPException(404, "评审执行者不存在")
            if not target["enabled"]:
                raise HTTPException(400, f"「{target['name']}」未启用")
            arts = jload(task.get("artifacts"), [])
            art_lines = "\n".join(
                f"- {a.get('name') or '产物'}：{a.get('url') or a}"
                if isinstance(a, dict) else f"- {a}" for a in arts)
            title = "评审：" + task["title"]
            new_body = (
                f"【转交评审】请独立评审任务 #{tid}「{task['title']}」"
                "的交付物，只评审不重做：指出问题、风险与是否可交付，"
                "给出明确结论（通过/打回+理由）。\n\n【原需求】\n"
                + (task["body"] or task["title"])
                + "\n\n【交付结果】\n"
                + str(task.get("result") or "（无结果文本）")[:6000]
                + ("\n\n【产物】\n" + art_lines if art_lines else "")
                + ("\n\n【附带意见】\n" + opinion if opinion else ""))
            need_approval = False  # 只评审不执行，不触发红线执行审批
        if target and agent_tier(target) == "backup":
            reason = batch4_mod.backup_block_reason(new_body)
            if reason:
                raise HTTPException(
                    400, f"「{target['name']}」是备用执行者：{reason}")
        new_id = db.x(
            "INSERT INTO tasks(channel_id,title,body,tags,priority,assign_mode,"
            "status,agent_id,needs_approval,attachments,auto_accept,skill_ids,"
            "type_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task["channel_id"], title[:120], new_body, task["tags"],
             task["priority"], "mention" if target_id else "auto",
             "pending_approval" if need_approval else "queued", target_id,
             int(need_approval), task.get("attachments") or "[]",
             1, task.get("skill_ids") or "[]", task.get("type_id"),
             now_iso(), now_iso()))
        kind = "review_return_new" if body.action == "return" else "review_peer_new"
        add_event(tid, kind,
                  f"{'打回重做' if body.action == 'return' else '转交评审'}"
                  f"新任务 #{new_id}"
                  + (f"（{target['name']}）" if target else "（自动认领）")
                  + (f"：{opinion[:300]}" if opinion else ""))
        add_event(new_id, "handover_from",
                  f"由任务 #{tid} 审阅"
                  f"{'打回重做' if body.action == 'return' else '转交评审'}")
        if need_approval:
            add_event(new_id, "approval_requested", "红线任务重做，仍需审批")
            new_task = pub_task(db, get_task(new_id))
        else:
            new_task = pub_task(db, dispatch(get_task(new_id), bg))
        return {"ok": True, "action": body.action, "task": new_task,
                "new_task_id": new_id,
                "note": (f"已打回重做：新任务 #{new_id}"
                         + (f" 派原执行者 {target['name']}" if target
                            else "（原执行者不可用，自动认领）")
                         if body.action == "return" else
                         f"已转交评审：新任务 #{new_id} 派 {target['name']}")}

    # ---------- agent callbacks ----------
    def agent_task(agent: dict, tid: int) -> dict:
        task = get_task(tid)
        if task["agent_id"] != agent["id"]:
            raise HTTPException(403, "task is not assigned to this agent")
        db.x("UPDATE agents SET health='online', last_heartbeat=? WHERE id=?", (now_iso(), agent["id"]))
        return task

    # ---------- 台账回写（聊天优先：PMO 建卡后报进度/结果） ----------
    @app.post("/api/tasks/{tid}/progress", dependencies=[Depends(require_auth)])
    def ledger_progress(tid: int, body: ProgressIn):
        get_task(tid)
        r = set_task(tid, status="running", last_heartbeat=now_iso())
        add_event(tid, "progress", f"{body.stage} {body.log}".strip())
        return pub_task(db, r)

    @app.post("/api/tasks/{tid}/complete", dependencies=[Depends(require_auth)])
    def ledger_complete(tid: int, body: CompleteIn):
        get_task(tid)
        artifacts = [{"type": "url", "url": u} for u in body.artifact_urls]
        r = set_task(tid, status="done", result=body.result, error=None,
                     artifacts=json.dumps(artifacts), last_heartbeat=now_iso())
        add_event(tid, "completed", "台账回写完成")
        return pub_task(db, r)

    @app.post("/api/tasks/{tid}/fail", dependencies=[Depends(require_auth)])
    def ledger_fail(tid: int, body: ReasonIn):
        get_task(tid)
        r = set_task(tid, status="failed", error=body.reason, finished_at=now_iso())
        add_event(tid, "failed", body.reason)
        return pub_task(db, r)

    @app.post("/api/tasks/{tid}/blocked", dependencies=[Depends(require_auth)])
    def ledger_blocked(tid: int, body: ReasonIn):
        get_task(tid)
        r = set_task(tid, status="blocked", error=body.reason)
        add_event(tid, "blocked", body.reason)
        return pub_task(db, r)

    # ---------- durable foundation: log-as-truth + exception inbox ----------
    @app.post("/api/durable/tasks", dependencies=[Depends(require_auth)])
    def durable_create(body: dict):
        task, created = durable.create_task(
            title=body.get("title", ""), goal=body.get("goal", ""),
            channel=body.get("channel", ""), risk_tier=int(body.get("risk_tier", 0)),
            acceptance=body.get("acceptance"), budget=body.get("budget"),
            idempotency_key=body.get("idempotency_key"),
            created_by=body.get("created_by", "owner"))
        return {"task": task, "created": created}

    @app.get("/api/durable/tasks", dependencies=[Depends(require_auth)])
    def durable_list(state: str = ""):
        return durable.list_tasks(state or None)

    @app.get("/api/durable/tasks/{tid}", dependencies=[Depends(require_auth)])
    def durable_get(tid: int):
        task = durable.get_task(tid)
        if not task:
            raise HTTPException(404, "not found")
        return {"task": task, "events": durable.events(tid),
                "replay_state": durable.replay_state(tid)}

    @app.post("/api/durable/tasks/{tid}/lease", dependencies=[Depends(require_auth)])
    def durable_lease(tid: int, body: dict):
        lease, err = durable.lease(tid, body.get("worker_id", ""),
                                   int(body.get("ttl_seconds", 1800)))
        if err:
            raise HTTPException(409, err)
        return {"lease": lease}

    @app.post("/api/durable/tasks/{tid}/heartbeat", dependencies=[Depends(require_auth)])
    def durable_heartbeat(tid: int, body: dict):
        ok, err = durable.heartbeat(tid, body.get("worker_id", ""),
                                    body.get("checkpoint"))
        if not ok:
            raise HTTPException(409, err)
        return {"ok": True}

    @app.post("/api/durable/tasks/{tid}/artifact", dependencies=[Depends(require_auth)])
    def durable_artifact(tid: int, body: dict):
        return durable.submit_artifact(tid, body.get("worker_id", ""),
                                       body.get("artifact", {}),
                                       body.get("step_key"))

    @app.post("/api/durable/tasks/{tid}/verify", dependencies=[Depends(require_auth)])
    def durable_verify(tid: int, body: dict):
        return {"task": durable.verify(tid, body.get("verifier", "judge"),
                                       bool(body.get("passed")),
                                       body.get("detail", ""))}

    @app.post("/api/durable/reclaim", dependencies=[Depends(require_auth)])
    def durable_reclaim():
        return {"reclaimed": durable.reclaim_expired()}

    @app.post("/api/durable/tasks/{tid}/exception", dependencies=[Depends(require_auth)])
    def durable_raise_exception(tid: int, body: dict):
        if not durable.get_task(tid):
            raise HTTPException(404, "not found")
        kind = str(body.get("kind", "blocked"))
        if kind not in ("redline", "blocked", "quota", "verify_failed"):
            raise HTTPException(400, "kind must be redline|blocked|quota|verify_failed")
        exc = durable.raise_exception(
            tid, kind, str(body.get("summary", "")),
            body.get("options") or [],
            int(body.get("ttl_seconds", 86400)))
        return {"exception": exc}

    @app.get("/api/durable/exceptions", dependencies=[Depends(require_auth)])
    def durable_exceptions(state: str = "pending"):
        return durable.list_exceptions(state)

    @app.post("/api/durable/exceptions/{eid}/decide", dependencies=[Depends(require_auth)])
    def durable_decide(eid: int, body: dict):
        decision = body.get("decision", "")
        if decision not in ("approved", "rejected"):
            raise HTTPException(400, "decision must be approved|rejected")
        exc, err = durable.decide_exception(eid, decision)
        if err:
            raise HTTPException(409, err)
        return {"exception": exc}

    @app.get("/api/agent/tasks/{tid}/steers")
    def cb_steers(tid: int, agent: dict = Depends(require_agent)):
        """执行者步进前取走未送达 steer：取走即回执（标 delivered）。
        容器智能体每步调用；其它入队式执行者也可按此契约接入。"""
        task = agent_task(agent, tid)
        rows = pending_steers(tid)
        if rows and task["status"] != "superseded":
            mark_steers_delivered(tid, agent["adapter"],
                                  f"{agent['name']} 步进前取走注入")
        return {"ok": True, "status": task["status"],
                "steers": [{"id": r["id"], "content": r["content"],
                            "created_at": r["created_at"]} for r in rows]}

    @app.post("/api/agent/tasks/{tid}/heartbeat")
    def cb_heartbeat(tid: int, body: HeartbeatIn, agent: dict = Depends(require_agent)):
        task = agent_task(agent, tid)
        set_task(tid, last_heartbeat=now_iso())
        if body.stage:
            add_event(tid, "heartbeat", body.stage)
        return {"ok": True, "status": task["status"]}

    @app.post("/api/agent/tasks/{tid}/progress")
    def cb_progress(tid: int, body: ProgressIn, agent: dict = Depends(require_agent)):
        task = agent_task(agent, tid)
        set_task(tid, status="running", last_heartbeat=now_iso())
        add_event(tid, "progress", f"{body.stage} {body.log}".strip())
        if body.stage:
            add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                        f"「{task['title']}」进度：{body.stage}{(' — ' + body.log) if body.log else ''}")
        return {"ok": True}

    @app.post("/api/agent/tasks/{tid}/complete")
    def cb_complete(tid: int, body: CompleteIn, agent: dict = Depends(require_agent)):
        task = agent_task(agent, tid)
        artifacts = [{"type": "url", "url": u} for u in body.artifact_urls]
        st = finish_status(tid)
        set_task(tid, status=st, result=body.result, error=None,
                 artifacts=json.dumps(artifacts), last_heartbeat=now_iso())
        add_event(tid, "completed", "智能体回调完成" + ("（免验收，直接完成）" if st == "done" else "，进入待验收"))
        add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                    f"「{task['title']}」已完成，成果在任务卡里，请总领导验收。")
        return {"ok": True, "status": st}

    @app.post("/api/agent/tasks/{tid}/fail")
    def cb_fail(tid: int, body: ReasonIn, agent: dict = Depends(require_agent)):
        task = agent_task(agent, tid)
        set_task(tid, status="failed", error=body.reason, finished_at=now_iso())
        add_event(tid, "failed", body.reason)
        add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                    f"「{task['title']}」失败：{body.reason}")
        return {"ok": True, "status": "failed"}

    @app.post("/api/agent/tasks/{tid}/blocked")
    def cb_blocked(tid: int, body: ReasonIn, agent: dict = Depends(require_agent)):
        task = agent_task(agent, tid)
        set_task(tid, status="blocked", error=body.reason)
        add_event(tid, "blocked", body.reason)
        add_message(task["channel_id"], "agent", agent["id"], agent["name"],
                    f"「{task['title']}」阻塞：{body.reason}")
        return {"ok": True, "status": "blocked"}

    # ---------- SSE ----------
    @app.get("/api/events")
    async def events(request: Request, token: str = ""):
        # EventSource 无法带 Authorization 头，允许 ?token=（与 Bearer 二选一）
        auth = request.headers.get("authorization", "")
        candidate = auth[7:] if auth.startswith("Bearer ") else token
        if not candidate or not session_of(f"Bearer {candidate}"):
            raise HTTPException(401, "unauthorized")
        queue: asyncio.Queue = asyncio.Queue()
        app.state.subscribers.add(queue)

        async def gen():
            try:
                yield "event: connected\ndata: {}\n\n"
                while True:
                    try:
                        event, data = await asyncio.wait_for(queue.get(), timeout=15)
                        yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                app.state.subscribers.discard(queue)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ---------- system ----------
    @app.get("/api/health")
    def health():
        presences = [agent_presence(r)[0] for r in db.q("SELECT * FROM agents WHERE enabled=1")]
        running = db.one("SELECT COUNT(*) c FROM tasks WHERE status IN ('claimed','running')")["c"]
        awaiting = db.one("SELECT COUNT(*) c FROM tasks WHERE status='awaiting_pmo'")["c"]
        return {"ok": True, "version": __version__,
                "agents_online": presences.count("online"),
                "agents_network_standby": presences.count("network_standby"),
                "tasks_running": running, "tasks_awaiting_pmo": awaiting}

    # ---------- 只读总览（聊天优先：台账一页） ----------
    @app.get("/api/overview", dependencies=[Depends(require_overview_auth)])
    def overview():
        """聚合四块只读数据：在办 / 等你拍板 / 已交付 / 额度。
        无任何写操作；免登录由 LEGION_OVERVIEW_PUBLIC 控制（默认关）。"""
        def brief(r: dict) -> dict:
            # 分页摘要：只回标题/执行者/时间/状态，需求与结果展开时
            # 再走 /api/tasks/{id} 取详情，列表再多也不撑爆响应。
            t = pub_task(db, r)
            return {"id": t["id"], "title": t["title"], "status": t["status"],
                    "agent_id": t["agent_id"],
                    "agent_name": t["agent_name"], "type_name": t.get("type_name"),
                    "risk_note": t.get("risk_note"),
                    "body": None,
                    "created_at": t["created_at"], "claimed_at": t["claimed_at"],
                    "updated_at": t["updated_at"], "finished_at": t["finished_at"],
                    "waiting_seconds": t["waiting_seconds"],
                    "waiting_overdue": t["waiting_overdue"],
                    "duration_seconds": t["duration_seconds"],
                    "duration_basis": t["duration_basis"],
                    "duration_final": t["duration_final"],
                    "usage": t["usage"],
                    "result": None,
                    "error": t["error"] if t["status"] in
                    ("failed", "cancelled", "superseded", "blocked") else None,
                    "has_detail": bool(t["body"] or t["result"] or t["error"]),
                    "race": t.get("race"),
                    "reviewed_at": t.get("reviewed_at"),
                    "artifacts": []}
        in_progress = [brief(r) for r in db.q(
            "SELECT * FROM tasks WHERE status IN"
            " ('queued','claimed','running','awaiting_pmo')"
            " AND race_stage IS NULL ORDER BY id DESC LIMIT 1000")]
        decisions = []
        for r in db.q("SELECT * FROM tasks WHERE status IN"
                      " ('pending_approval','review','blocked')"
                      " AND race_stage IS NULL ORDER BY id DESC LIMIT 1000"):
            b = brief(r)
            b["kind"] = {"pending_approval": "redline", "review": "review",
                         "blocked": "blocked"}[r["status"]]
            decisions.append(b)
        for e in durable.list_exceptions("pending"):
            decisions.append({"id": None, "exception_id": e["id"],
                              "title": e.get("task_title") or e.get("summary") or "例外",
                              "status": "exception", "kind": e.get("kind") or "blocked",
                              "agent_name": None, "created_at": None,
                              "updated_at": None, "finished_at": None,
                              "waiting_seconds": None, "waiting_overdue": False,
                              "result": None,
                              "error": (e.get("summary") or "")[:200] or None,
                              "artifacts": []})
        delivered = [brief(r) for r in db.q(
            "SELECT * FROM tasks WHERE status='done' AND race_stage IS NULL"
            " ORDER BY COALESCE(finished_at, updated_at) DESC, id DESC LIMIT 1000")]
        failed_recent = [brief(r) for r in db.q(
            "SELECT * FROM tasks WHERE status IN ('failed','cancelled','superseded')"
            " AND race_stage IS NULL"
            " ORDER BY id DESC LIMIT 1000")]
        quota_data = load_worker_quota()
        agent_rows = db.q("SELECT * FROM agents ORDER BY id")
        presences = [agent_presence(r)[0] for r in agent_rows if r["enabled"]]
        # 执行者健康诊断（瘦身版，与 /api/agents 同口径）：分组/在线/额度/最近失败
        agents_health = []
        for r in agent_rows:
            a = pub_agent(db, r, quota_data)
            agents_health.append({k: a[k] for k in
                                  ("id", "name", "adapter", "enabled", "tier",
                                   "slot", "slot_label",
                                   "presence", "presence_label",
                                   "heartbeat_age_seconds", "quota",
                                   "last_failure", "running", "awaiting")})
        return {"ok": True, "version": __version__, "generated_at": now_iso(),
                "counts": {"in_progress": len(in_progress),
                           "decisions": len(decisions),
                           "delivered": len(delivered),
                           "agents_online": presences.count("online"),
                           "agents_network_standby": presences.count("network_standby")},
                "agents": agents_health,
                "in_progress": in_progress, "decisions": decisions,
                "delivered": delivered, "failed_recent": failed_recent,
                "quota": {"workers": quota_entries(quota_data),
                          "updated_at": (quota_data or {}).get("updated_at")
                          if isinstance(quota_data, dict) else None}}

    # ---------- 技能库 ----------
    @app.get("/api/skills", dependencies=[Depends(require_auth)])
    def list_skills():
        return db.q("SELECT * FROM skills ORDER BY id")

    @app.post("/api/skills", dependencies=[Depends(require_auth)])
    def create_skill(body: SkillIn):
        if not body.name.strip():
            raise HTTPException(400, "技能名不能为空")
        sid = db.x("INSERT INTO skills(name,description,content,created_at,updated_at) VALUES(?,?,?,?,?)",
                   (body.name.strip(), body.description, body.content, now_iso(), now_iso()))
        return db.one("SELECT * FROM skills WHERE id=?", (sid,))

    @app.patch("/api/skills/{sid}", dependencies=[Depends(require_auth)])
    def update_skill(sid: int, body: SkillIn):
        if not db.one("SELECT id FROM skills WHERE id=?", (sid,)):
            raise HTTPException(404, "技能不存在")
        db.x("UPDATE skills SET name=?,description=?,content=?,updated_at=? WHERE id=?",
             (body.name, body.description, body.content, now_iso(), sid))
        return db.one("SELECT * FROM skills WHERE id=?", (sid,))

    @app.delete("/api/skills/{sid}", dependencies=[Depends(require_auth)])
    def delete_skill(sid: int):
        db.x("DELETE FROM skills WHERE id=?", (sid,))
        return {"ok": True}

    # ---------- 常态化任务清单 ----------
    @app.get("/api/checklist", dependencies=[Depends(require_auth)])
    def list_checklist(channel_id: Optional[int] = None):
        # 自愈存量卡住：doing 但关联任务已结束/不存在的回待办
        for it in db.q("SELECT id FROM checklist WHERE status='doing'"):
            sync_checklist_status(db, it["id"])
        order = "ORDER BY CASE status WHEN 'doing' THEN 0 WHEN 'todo' THEN 1 ELSE 2 END, sort, id"
        if channel_id is None:
            rows = db.q(f"SELECT * FROM checklist {order}")
        else:
            # 指定频道：该频道归属 + 未归属（channel_id 为空）一并返回
            rows = db.q(f"SELECT * FROM checklist WHERE channel_id=? OR channel_id IS NULL {order}",
                        (channel_id,))
        return [pub_checklist(db, r) for r in rows]

    @app.post("/api/checklist", dependencies=[Depends(require_auth)])
    def create_checklist(body: ChecklistIn):
        if not body.title.strip():
            raise HTTPException(400, "标题不能为空")
        cid = db.x("INSERT INTO checklist(title,note,status,source,channel_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                   (body.title.strip(), body.note, body.status, body.source, body.channel_id, now_iso(), now_iso()))
        publish("checklist.updated", {"id": cid})
        return pub_checklist(db, db.one("SELECT * FROM checklist WHERE id=?", (cid,)))

    @app.patch("/api/checklist/{cid}", dependencies=[Depends(require_auth)])
    def update_checklist(cid: int, body: ChecklistPatch):
        if not db.one("SELECT id FROM checklist WHERE id=?", (cid,)):
            raise HTTPException(404, "清单项不存在")
        # 部分更新：只改请求里实际传了的字段（channel_id 传 null 即改回未归属）
        fields = body.model_fields_set & {"title", "note", "status", "source", "channel_id"}
        if fields:
            sets = ", ".join(f"{f}=?" for f in sorted(fields))
            db.x(f"UPDATE checklist SET {sets},updated_at=? WHERE id=?",
                 tuple(getattr(body, f) for f in sorted(fields)) + (now_iso(), cid))
        publish("checklist.updated", {"id": cid})
        return pub_checklist(db, db.one("SELECT * FROM checklist WHERE id=?", (cid,)))

    @app.delete("/api/checklist/{cid}", dependencies=[Depends(require_auth)])
    def delete_checklist(cid: int):
        db.x("DELETE FROM checklist WHERE id=?", (cid,))
        publish("checklist.updated", {"id": cid})
        return {"ok": True}

    @app.delete("/api/checklist", dependencies=[Depends(require_auth)])
    def clear_checklist():
        db.x("DELETE FROM checklist WHERE status!='doing'")
        publish("checklist.updated", {})
        return {"ok": True}

    @app.post("/api/import", dependencies=[Depends(require_auth)])
    def import_items(body: ImportIn, bg: BackgroundTasks):
        """导入外部任务/回话：支持 JSON 数组、逐行列表、以及
        「## 标题 + 其下段落作 note」的 markdown（带上下文导入包）。"""
        import re as _re
        items: list[dict] = []  # {title, note}
        text = body.text.strip()
        if text.startswith("["):
            try:
                arr = json.loads(text)
                for it in arr:
                    if isinstance(it, str):
                        items.append({"title": it, "note": ""})
                    elif isinstance(it, dict):
                        t = str(it.get("title") or it.get("name") or it.get("task") or "")
                        if t:
                            items.append({"title": t, "note": str(it.get("note") or it.get("context") or "")})
            except Exception:
                pass
        if not items and _re.search(r"^#{1,3}\s+\S", text, _re.M):
            cur = None
            for raw in text.splitlines():
                m = _re.match(r"^#{1,3}\s+(.+?)\s*$", raw)
                if m:
                    if cur:
                        items.append(cur)
                    cur = {"title": m.group(1).strip()[:200], "note_lines": []}
                elif cur is not None:
                    cur["note_lines"].append(raw.rstrip())
            if cur:
                items.append(cur)
            items = [{"title": i["title"],
                      "note": "\n".join(i["note_lines"]).strip()[:8000]}
                     for i in items if i["title"]]
        if not items:
            for raw in text.splitlines():
                line = raw.strip()
                line = _re.sub(r"^[-*+>]\s*", "", line)
                line = _re.sub(r"^\[[ xX]\]\s*", "", line)
                line = _re.sub(r"^\d+[.)、]\s*", "", line)
                line = line.strip("`# ")
                if line and len(line) > 1:
                    items.append({"title": line[:300], "note": ""})
        if not items:
            raise HTTPException(400, "没解析出任何条目")
        created = 0
        if body.target == "tasks":
            cid = body.channel_id
            if not cid:
                row = db.one("SELECT id FROM channels ORDER BY id LIMIT 1")
                cid = row["id"] if row else None
            if not cid:
                raise HTTPException(400, "没有可用频道")
            for it in items[:100]:
                task_body = it["title"] + (f"\n\n【上下文】\n{it['note']}" if it["note"] else "")
                tid = db.x("INSERT INTO tasks(channel_id,title,body,tags,priority,assign_mode,status,"
                           "needs_approval,attachments,auto_accept,created_at,updated_at)"
                           " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (cid, it["title"][:80], task_body, "[]", 1, "auto", "queued", 0, "[]", 0, now_iso(), now_iso()))
                add_event(tid, "created", f"由{body.source}导入")
                publish("task.created", pub_task(db, get_task(tid)))
                created += 1
        else:
            for it in items[:200]:
                db.x("INSERT INTO checklist(title,note,status,source,channel_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                     (it["title"], it["note"], "todo", body.source, body.channel_id, now_iso(), now_iso()))
                created += 1
            publish("checklist.updated", {})
        return {"ok": True, "created": created}

    # ---------- 定时 / 周期任务 ----------
    def schedule_view(r: dict) -> dict:
        ch = db.one("SELECT name FROM channels WHERE id=?", (r["channel_id"],))
        ag = db.one("SELECT name FROM agents WHERE id=?", (r["agent_id"],)) if r.get("agent_id") else None
        return pub_schedule(r, ch["name"] if ch else None, ag["name"] if ag else None)

    def validate_schedule(title, channel_id, agent_id, cron_kind,
                          run_at, time_of_day, weekday) -> Optional[datetime]:
        """校验并返回 next_run_at（带时区）；不合法抛 400/404。"""
        if not (title or "").strip():
            raise HTTPException(400, "定时任务标题不能为空")
        if not db.one("SELECT id FROM channels WHERE id=?", (channel_id,)):
            raise HTTPException(404, "channel not found")
        if agent_id and not db.one("SELECT id FROM agents WHERE id=?", (agent_id,)):
            raise HTTPException(404, "agent not found")
        if cron_kind not in ("once", "daily", "weekly"):
            raise HTTPException(400, "cron_kind must be once|daily|weekly")
        if cron_kind == "once" and parse_iso(run_at) is None:
            raise HTTPException(400, "once 类型必须填 run_at（触发时间）")
        if cron_kind in ("daily", "weekly") and parse_time_of_day(time_of_day) is None:
            raise HTTPException(400, "daily/weekly 类型必须填 time_of_day（HH:MM）")
        if cron_kind == "weekly" and (weekday is None or not 0 <= int(weekday) <= 6):
            raise HTTPException(400, "weekly 类型必须填 weekday（0=周一…6=周日）")
        return next_run_at(cron_kind, run_at, time_of_day, weekday)

    @app.get("/api/schedules", dependencies=[Depends(require_auth)])
    def list_schedules():
        return [schedule_view(r) for r in db.q("SELECT * FROM schedules ORDER BY id")]

    @app.post("/api/schedules", dependencies=[Depends(require_auth)])
    def create_schedule(body: ScheduleIn):
        tod = body.time_of_day or body.time
        nxt = validate_schedule(body.title, body.channel_id, body.agent_id,
                                body.cron_kind, body.run_at, tod, body.weekday)
        sid = db.x("INSERT INTO schedules(title,body,channel_id,agent_id,cron_kind,run_at,"
                   "time_of_day,weekday,enabled,next_run_at,created_at,updated_at)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (body.title.strip(), body.body or "", body.channel_id,
                    body.agent_id or None, body.cron_kind, body.run_at, tod,
                    body.weekday, int(body.enabled),
                    nxt.astimezone(timezone.utc).isoformat() if nxt else None,
                    now_iso(), now_iso()))
        publish("schedule.updated", {"id": sid})
        return schedule_view(db.one("SELECT * FROM schedules WHERE id=?", (sid,)))

    @app.patch("/api/schedules/{sid}", dependencies=[Depends(require_auth)])
    def patch_schedule(sid: int, body: SchedulePatch):
        r = db.one("SELECT * FROM schedules WHERE id=?", (sid,))
        if not r:
            raise HTTPException(404, "schedule not found")
        merged = dict(r)
        for k in ("title", "body", "channel_id", "cron_kind", "run_at", "weekday"):
            if getattr(body, k) is not None:
                merged[k] = getattr(body, k)
        if body.time_of_day is not None or body.time is not None:
            merged["time_of_day"] = body.time_of_day or body.time
        if "agent_id" in body.model_fields_set:
            merged["agent_id"] = body.agent_id or None
        if body.enabled is not None:
            merged["enabled"] = int(body.enabled)
        nxt = validate_schedule(merged["title"], merged["channel_id"],
                                merged.get("agent_id"), merged["cron_kind"],
                                merged.get("run_at"), merged.get("time_of_day"),
                                merged.get("weekday"))
        # 停用时保留原 next；重新启用/改时间才重算（once 过期则下轮巡检补跑）
        timing_changed = any(getattr(body, k) is not None for k in
                             ("cron_kind", "run_at", "time_of_day", "time", "weekday"))
        if merged["enabled"] and (timing_changed or body.enabled or not r.get("next_run_at")):
            merged["next_run_at"] = (nxt.astimezone(timezone.utc).isoformat()
                                     if nxt else None)
        db.x("UPDATE schedules SET title=?,body=?,channel_id=?,agent_id=?,cron_kind=?,"
             "run_at=?,time_of_day=?,weekday=?,enabled=?,next_run_at=?,updated_at=?"
             " WHERE id=?",
             (str(merged["title"]).strip(), merged.get("body") or "", merged["channel_id"],
              merged.get("agent_id"), merged["cron_kind"], merged.get("run_at"),
              merged.get("time_of_day"), merged.get("weekday"), merged["enabled"],
              merged.get("next_run_at"), now_iso(), sid))
        publish("schedule.updated", {"id": sid})
        return schedule_view(db.one("SELECT * FROM schedules WHERE id=?", (sid,)))

    @app.delete("/api/schedules/{sid}", dependencies=[Depends(require_auth)])
    def delete_schedule(sid: int):
        if not db.one("SELECT id FROM schedules WHERE id=?", (sid,)):
            raise HTTPException(404, "schedule not found")
        db.x("DELETE FROM schedules WHERE id=?", (sid,))
        publish("schedule.updated", {"id": sid})
        return {"ok": True}

    # ---------- 每日战报 ----------
    @app.get("/api/report/daily", dependencies=[Depends(require_auth)])
    def daily_report(date: str = ""):
        ref = None
        if (date or "").strip():
            try:
                ref = datetime.strptime(date.strip(), "%Y-%m-%d").date()
            except ValueError:
                raise HTTPException(400, "date 格式应为 YYYY-MM-DD")
        names = {a["id"]: a["name"] for a in db.q("SELECT id,name FROM agents")}
        return build_daily_report(db.q("SELECT * FROM tasks ORDER BY id"),
                                  db.q("SELECT * FROM checklist ORDER BY id"),
                                  names, ref)

    @app.get("/api/stats", dependencies=[Depends(require_auth)])
    def stats():
        today = datetime.now(timezone.utc).date().isoformat()
        return {
            "today_done": db.one("SELECT COUNT(*) c FROM tasks WHERE status='done' AND substr(finished_at,1,10)=?",
                                 (today,))["c"],
            "running": db.one("SELECT COUNT(*) c FROM tasks WHERE status IN ('claimed','running')")["c"],
            "awaiting_pmo": db.one("SELECT COUNT(*) c FROM tasks WHERE status='awaiting_pmo'")["c"],
            "queued": db.one("SELECT COUNT(*) c FROM tasks WHERE status='queued'")["c"],
            "pending_approval": db.one("SELECT COUNT(*) c FROM tasks WHERE status='pending_approval'")["c"],
            "agents": [pub_agent(db, r) for r in db.q("SELECT * FROM agents ORDER BY id")],
        }


    # ---------- 经营看板（账本） ----------
    def pub_ledger(r: dict) -> dict:
        ch = db.one("SELECT name FROM channels WHERE id=?", (r["channel_id"],)) \
            if r.get("channel_id") else None
        return {"id": r["id"], "channel_id": r.get("channel_id"),
                "channel_name": ch["name"] if ch else None,
                "kind": r["kind"], "amount": _money(r["amount"]),
                "note": r.get("note") or "", "entry_date": r["entry_date"],
                "created_at": r.get("created_at")}

    def validate_ledger(kind, amount, entry_date, channel_id) -> tuple[str, float, str]:
        if kind not in LEDGER_KINDS:
            raise HTTPException(400, "kind must be income|cost")
        try:
            amt = float(amount)
        except (TypeError, ValueError):
            raise HTTPException(400, "amount 必须是数字")
        if not math.isfinite(amt) or amt <= 0:
            raise HTTPException(400, "amount 必须大于 0")
        day = (entry_date or "").strip() or datetime.now(workbench_tz()).date().isoformat()
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(400, "entry_date 格式应为 YYYY-MM-DD")
        if channel_id is not None and not db.one(
                "SELECT id FROM channels WHERE id=?", (channel_id,)):
            raise HTTPException(404, "channel not found")
        return kind, round(amt, 2), day

    @app.get("/api/ledger", dependencies=[Depends(require_auth)])
    def list_ledger(month: str = "", channel_id: Optional[int] = None):
        sql, args = "SELECT * FROM ledger WHERE 1=1", []
        if (month or "").strip():
            if not _re_mod.match(r"^\d{4}-\d{2}$", month.strip()):
                raise HTTPException(400, "month 格式应为 YYYY-MM")
            sql += " AND substr(entry_date,1,7)=?"; args.append(month.strip())
        if channel_id is not None:
            sql += " AND channel_id=?"; args.append(channel_id)
        sql += " ORDER BY entry_date DESC, id DESC"
        return [pub_ledger(r) for r in db.q(sql, tuple(args))]

    @app.post("/api/ledger", dependencies=[Depends(require_auth)])
    def create_ledger(body: LedgerIn):
        kind, amt, day = validate_ledger(body.kind, body.amount,
                                         body.entry_date, body.channel_id)
        lid = db.x("INSERT INTO ledger(channel_id,kind,amount,note,entry_date,created_at)"
                   " VALUES(?,?,?,?,?,?)",
                   (body.channel_id, kind, amt, (body.note or "").strip()[:500],
                    day, now_iso()))
        publish("ledger.updated", {"id": lid})
        return pub_ledger(db.one("SELECT * FROM ledger WHERE id=?", (lid,)))

    @app.patch("/api/ledger/{lid}", dependencies=[Depends(require_auth)])
    def patch_ledger(lid: int, body: LedgerPatch):
        r = db.one("SELECT * FROM ledger WHERE id=?", (lid,))
        if not r:
            raise HTTPException(404, "ledger entry not found")
        merged = dict(r)
        for k in ("kind", "amount", "note", "entry_date"):
            if getattr(body, k) is not None:
                merged[k] = getattr(body, k)
        if "channel_id" in body.model_fields_set:
            merged["channel_id"] = body.channel_id
        kind, amt, day = validate_ledger(merged["kind"], merged["amount"],
                                         merged["entry_date"], merged.get("channel_id"))
        db.x("UPDATE ledger SET channel_id=?,kind=?,amount=?,note=?,entry_date=? WHERE id=?",
             (merged.get("channel_id"), kind, amt,
              str(merged.get("note") or "").strip()[:500], day, lid))
        publish("ledger.updated", {"id": lid})
        return pub_ledger(db.one("SELECT * FROM ledger WHERE id=?", (lid,)))

    @app.delete("/api/ledger/{lid}", dependencies=[Depends(require_auth)])
    def delete_ledger(lid: int):
        if not db.one("SELECT id FROM ledger WHERE id=?", (lid,)):
            raise HTTPException(404, "ledger entry not found")
        db.x("DELETE FROM ledger WHERE id=?", (lid,))
        publish("ledger.updated", {"id": lid})
        return {"ok": True}

    @app.get("/api/business/summary", dependencies=[Depends(require_auth)])
    def business_summary(month: str = ""):
        m = (month or "").strip() or datetime.now(workbench_tz()).strftime("%Y-%m")
        if not _re_mod.match(r"^\d{4}-(0[1-9]|1[0-2])$", m):
            raise HTTPException(400, "month 格式应为 YYYY-MM")
        return compute_business_summary(
            db.q("SELECT id,name,icon FROM channels ORDER BY sort,id"),
            db.q("SELECT channel_id,status FROM tasks"),
            db.q("SELECT channel_id,kind,amount,entry_date FROM ledger"
                 " WHERE substr(entry_date,1,7)=?", (m,)), m)

    # ---------- 对外通知设置 ----------
    @app.get("/api/settings/notify", dependencies=[Depends(require_auth)])
    def get_notify():
        return pub_notify_settings(get_notify_settings())

    @app.put("/api/settings/notify", dependencies=[Depends(require_auth)])
    def put_notify(body: NotifySettingsIn):
        cfg = get_notify_settings()
        if "webhook_url" in body.model_fields_set and body.webhook_url is not None:
            url = body.webhook_url.strip()
            if url and not _re_mod.match(r"^https?://[^\s/]+", url):
                raise HTTPException(400, "webhook_url 必须是 http(s):// 开头的地址")
            cfg["webhook_url"] = url  # 空串=清除
        if body.format is not None:
            fmt = body.format.strip().lower()
            if fmt not in NOTIFY_FORMATS:
                raise HTTPException(400, "format must be feishu|wecom|generic")
            cfg["format"] = fmt
        if body.events is not None:
            cfg["events"] = normalize_notify_settings({"events": body.events})["events"]
        return pub_notify_settings(save_notify_settings(cfg))

    @app.post("/api/settings/notify/test", dependencies=[Depends(require_auth)])
    def test_notify():
        cfg = get_notify_settings()
        if not cfg["webhook_url"]:
            raise HTTPException(400, "尚未配置 webhook 地址，先保存再发测试")
        title = "🔔 Agent军团工作台通知测试"
        text = "这是一条测试消息：收到说明对外通知已通。任务完成/阻塞/待审批时会按勾选推送。"
        try:
            status = post_webhook(cfg["webhook_url"],
                                  build_notify_payload(cfg["format"], "test", title, text))
        except Exception as e:  # noqa: BLE001
            logger.warning("notify test failed: %s", type(e).__name__)
            raise HTTPException(502, f"测试消息发送失败（{type(e).__name__}），检查地址与网络")
        if status >= 400:
            raise HTTPException(502, f"webhook 返回 HTTP {status}，检查地址/格式是否对")
        return {"ok": True, "status": status, "format": cfg["format"]}


    # ---------- 视频额度状态 ----------
    def _video_quota_cfg() -> dict:
        """配置来源：settings.video_quota 优先；否则视频成员 config 的 quota_url/quota_admin_key
        （admin key 缺省用成员 api_key）。密钥只在此内部使用，永不进响应。"""
        row = db.one("SELECT value FROM settings WHERE key='video_quota'")
        cfg = jload(row["value"], {}) if row else {}
        if cfg.get("quota_url"):
            return {"quota_url": cfg["quota_url"], "admin_key": cfg.get("admin_key") or "",
                    "source": "settings"}
        for a in db.q("SELECT name,config FROM agents WHERE adapter='openai_video' ORDER BY id"):
            c = jload(a["config"], {})
            url = c.get("quota_url") or c.get("base_url") or ""
            if url:
                return {"quota_url": url,
                        "admin_key": c.get("quota_admin_key") or c.get("api_key") or "",
                        "source": f"agent:{a['name']}"}
        return {"quota_url": "", "admin_key": "", "source": ""}

    def _quota_exhausted_marker() -> Optional[dict]:
        """失败驱动标记：近 7 天视频类任务失败文本含额度上限。"""
        rows = db.q("SELECT t.id,t.title,t.error,t.result,t.finished_at,t.updated_at,a.adapter"
                    " FROM tasks t LEFT JOIN agents a ON a.id=t.agent_id"
                    " WHERE t.status IN ('failed','blocked') ORDER BY t.id DESC LIMIT 50")
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        for r in rows:
            text = f"{r.get('error') or ''} {r.get('result') or ''}"
            if not quota_exhausted_text(text):
                continue
            at = parse_iso(r.get("finished_at") or r.get("updated_at"))
            if at and at < cutoff:
                continue
            return {"task_id": r["id"], "title": r["title"],
                    "at": r.get("finished_at") or r.get("updated_at"),
                    "text": text.strip()[:200]}
        return None

    async def fetch_video_quota() -> dict:
        cfg = _video_quota_cfg()
        marker = _quota_exhausted_marker()
        base = {"configured": bool(cfg["quota_url"]), "source": cfg["source"],
                "has_admin_key": bool(cfg["admin_key"]), "accounts": [],
                "available": 0, "total": 0, "quota_exhausted": marker,
                "note": "视频剩余条数上游不提供，此为冷却与用量状态",
                "fetched_at": now_iso(), "error": None}
        if not cfg["quota_url"]:
            return base
        url = video_quota_url(cfg["quota_url"])
        headers = {}
        if cfg["admin_key"]:
            headers = {"Authorization": f"Bearer {cfg['admin_key']}",
                       "X-API-Key": cfg["admin_key"]}
        try:
            async with httpx.AsyncClient(timeout=15, verify=tls_verify(url)) as client:
                resp = await client.get(url, headers=headers)
            if resp.status_code >= 400:
                base["error"] = f"上游返回 HTTP {resp.status_code}（检查 quota_url 与 admin key）"
                return base
            accounts = normalize_video_accounts(resp.json())
        except Exception as e:  # noqa: BLE001 - 面板报错不抛 500
            base["error"] = f"拉取失败（{type(e).__name__}），检查 quota_url 与网络"
            return base
        base["accounts"] = accounts
        base["total"] = len(accounts)
        base["available"] = sum(1 for a in accounts if not a["cooling"])
        return base

    @app.get("/api/video-quota", dependencies=[Depends(require_auth)])
    async def video_quota():
        return await fetch_video_quota()

    @app.get("/api/quota-board",
             dependencies=[Depends(require_overview_auth)])
    async def quota_board():
        """额度大盘（与健康诊断合并一区）：各执行者水位/在线/最近失败、
        工人额度池、视频账号池冷却倒计时、今日成功率与报错分布。
        无数据源的项不给（None/空），前端不显示、不编造。"""
        quota_data = load_worker_quota()
        agent_rows = db.q("SELECT * FROM agents ORDER BY id")
        stats = compute_agent_stats(
            agent_rows,
            db.q("SELECT id,agent_id,status,finished_at,updated_at FROM tasks"),
            quota_data)
        stat_by_id = {r["agent_id"]: r for r in stats["agents"]}
        agents = []
        for r in agent_rows:
            a = pub_agent(db, r, quota_data)
            st = stat_by_id.get(r["id"], {})
            agents.append({
                "id": a["id"], "name": a["name"], "adapter": a["adapter"],
                "enabled": a["enabled"], "tier": a["tier"],
                "slot": a["slot"], "slot_label": a["slot_label"],
                "presence": a["presence"],
                "presence_label": a["presence_label"],
                "heartbeat_age_seconds": a["heartbeat_age_seconds"],
                "quota": a["quota"], "last_failure": a["last_failure"],
                "running": a["running"], "awaiting": a["awaiting"],
                "today_done": st.get("today_done"),
                "success_rate": st.get("success_rate")})
        vq = await fetch_video_quota()
        video = None
        if vq.get("configured"):
            video = {"available": vq["available"], "total": vq["total"],
                     "accounts": [{**a, "label": batch4_mod.mask_account_label(
                         a.get("label"))} for a in vq["accounts"]],
                     "error": vq["error"],
                     "quota_exhausted": vq["quota_exhausted"],
                     "note": vq["note"], "fetched_at": vq["fetched_at"]}
        today = batch4_mod.today_task_stats(
            db.q("SELECT status,error,finished_at,updated_at FROM tasks"),
            datetime.now(workbench_tz()), workbench_tz())
        return {"ok": True, "generated_at": now_iso(), "agents": agents,
                "worker_quota": {
                    "workers": quota_entries(quota_data),
                    "updated_at": (quota_data or {}).get("updated_at")
                    if isinstance(quota_data, dict) else None},
                "video": video, "today": today}

    @app.put("/api/settings/video-quota", dependencies=[Depends(require_auth)])
    def put_video_quota(body: VideoQuotaSettingsIn):
        row = db.one("SELECT value FROM settings WHERE key='video_quota'")
        cfg = jload(row["value"], {}) if row else {}
        if "quota_url" in body.model_fields_set and body.quota_url is not None:
            url = body.quota_url.strip()
            if url and not _re_mod.match(r"^https?://[^\s/]+", url):
                raise HTTPException(400, "quota_url 必须是 http(s):// 开头的地址")
            cfg["quota_url"] = url
        if body.admin_key:
            cfg["admin_key"] = body.admin_key.strip()
        db.x("INSERT INTO settings(key,value) VALUES('video_quota',?)"
             " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(cfg),))
        return {"configured": bool(cfg.get("quota_url")),
                "quota_url": cfg.get("quota_url") or "",
                "has_admin_key": bool(cfg.get("admin_key"))}

    # ---------- static SPA (optional) ----------
    static_dir = Path(os.environ.get("STATIC_DIR", "/app/static"))
    index = static_dir / "index.html"
    if index.exists():
        assets = static_dir / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{path:path}")
        def spa(path: str):
            if path.startswith("api/"):
                return JSONResponse({"detail": "not found"}, status_code=404)
            candidate = static_dir / path
            if path and candidate.is_file() and static_dir in candidate.resolve().parents:
                return FileResponse(candidate)
            return FileResponse(index)
    else:
        @app.get("/")
        def root():
            return {"ok": True, "name": "Magnet Legion Workbench", "version": __version__,
                    "detail": "frontend static not bundled; API at /api"}

    return app


def _default_data_dir() -> str:
    d = os.environ.get("DATA_DIR", "/data")
    try:
        Path(d).mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        return os.environ.get("DATA_DIR", "./data")


app = create_app(_default_data_dir())
