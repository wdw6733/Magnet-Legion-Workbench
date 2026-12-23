"""第四批机制：账号分槽 / 粘性会话交接包 / 制品审阅辅助 /
原生穿透信息 / 额度大盘统计 / 备用执行者脱敏红线。

只借多 Agent 蓝图的原则（分槽不混锅、长任务锁执行者、切换交接包、
审阅区、额度水位、敏感任务不回退备用），不假设任何未验证的外部
CLI/Profile；原生入口只给真实存在的信息，没有的不编造链接。
全部通用规则，公开代码不含任何个人数据。
"""
from __future__ import annotations

import json
import re
import shutil
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

# ---------------------------------------------------------------- 账号分槽
SLOTS = ("video", "code", "writing", "flex")
SLOT_LABELS = {"video": "视频槽", "code": "代码槽",
               "writing": "写作槽", "flex": "机动槽"}

_TYPE_SLOT_RULES = [
    ("video", ("视频", "生图", "图片", "video", "image", "media")),
    ("code", ("代码", "开发", "code", "dev")),
    ("writing", ("文章", "写作", "文案", "自媒体", "writing", "text")),
]


def agent_slot(config: Any) -> str:
    """成员槽位：config.slot 合法值才认，其余一律机动槽（不按名字猜）。"""
    cfg = config if isinstance(config, dict) else {}
    slot = str(cfg.get("slot") or "").strip().lower()
    return slot if slot in SLOTS else "flex"


def type_slot(type_name: Optional[str], tags: Optional[list] = None) -> str:
    """任务类型→槽位通用映射：视频→video、代码开发→code、
    文章/自媒体→writing、其余 flex。类型名优先，标签兜底。"""
    for text in [str(type_name or "")] + [str(t) for t in (tags or [])]:
        low = text.lower()
        for slot, keys in _TYPE_SLOT_RULES:
            if any(k in low for k in keys):
                return slot
    return "flex"


def slot_bonus(wanted: str, agent: str) -> float:
    """自动认领打分加成：对应槽位优先，机动槽次之，错槽不加。
    wanted=flex 时不分槽（通用活谁都能接）。"""
    if wanted == "flex":
        return 0.0
    if agent == wanted:
        return 100.0  # 分槽不混锅：对应槽位压过标签覆盖与权重差异
    if agent == "flex":
        return 10.0
    return 0.0


# ---------------------------------------------------------------- 脱敏红线
# 强敏感（命中禁止派备用执行者）：私钥头、强密钥样式、凭据赋值、
# 私有路径、核心代码/机密标记。弱样式（短 Bearer、短 sk- 等）不拦截，
# 走备用前自动打码。全部通用正则，不含任何个人私密信息。
_BLOCK_RULES = [
    ("私钥", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("密钥样式", re.compile(
        r"\bsk-[A-Za-z0-9_-]{12,}"
        r"|\bAKIA[0-9A-Z]{16}\b"
        r"|\bghp_[A-Za-z0-9]{20,}"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
        r"|\bxox[baprs]-[A-Za-z0-9-]{10,}"
        r"|\bAIza[0-9A-Za-z_-]{20,}")),
    ("凭据赋值", re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|"
        r"password|passwd|secret|private[_-]?key)\s*[:=]\s*"
        r"[\"']?(?!\*{3}|x{3,}|<[^>]+>|your[-_ ]|placeholder)"
        r"[^\s\"'，。；]{6,}")),
    ("私有路径", re.compile(
        r"(?:/home/[^/\s]+/|/root/|/Users/[^/\s]+/|[A-Za-z]:\\Users\\"
        r"|~/\.ssh|/\.ssh/|\bid_rsa\b|\bid_ed25519\b)")),
    ("核心代码标记", re.compile(
        r"核心代码|内部机密|不得外发|禁止外发|core[-_ ]?code|"
        r"proprietary|confidential", re.IGNORECASE)),
]

_MASK_RULES = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?"
                r"-----END [A-Z ]*PRIVATE KEY-----"),
     "-----BEGIN PRIVATE KEY-----\n***已打码***\n-----END PRIVATE KEY-----"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}"), "sk-***"),
    (re.compile(r"\b(AKIA[0-9A-Z]{4})[0-9A-Z]{12}\b"), r"\1***"),
    (re.compile(r"\b(ghp_|github_pat_|xox[baprs]-|AIza)[A-Za-z0-9_-]{8,}"),
     r"\1***"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|"
                r"token|password|passwd|secret|private[_-]?key)"
                r"(\s*[:=]\s*)[\"']?[^\s\"'，。；]{4,}"),
     r"\1\2***"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{8,}"), "Bearer ***"),
]


def sensitive_hits(text: Any) -> list[str]:
    """强敏感类别列表（去重保序）；空列表=可派备用。"""
    t = str(text or "")
    return [name for name, pat in _BLOCK_RULES if pat.search(t)]


def mask_sensitive(text: Any) -> tuple[str, bool]:
    """密钥样式打码。返回 (打码后文本, 是否动过)。"""
    t = str(text or "")
    out = t
    for pat, repl in _MASK_RULES:
        out = pat.sub(repl, out)
    return out, out != t


def backup_block_reason(text: Any) -> Optional[str]:
    hits = sensitive_hits(text)
    if not hits:
        return None
    return (f"需求含{'/'.join(hits)}，按脱敏红线禁止派给备用执行者"
            "（备用渠道不接触私有密钥/核心代码），请改派主力执行者，"
            "或删掉敏感内容后再派备用。")


# ---------------------------------------------------------------- 交接包
def handoff_dir(data_dir: str, task_id: int) -> Path:
    return Path(data_dir) / "handoffs" / f"task-{int(task_id)}"


def _copy_local(data_dir: str, url: Any, dest_dir: Path,
                used: set) -> Optional[str]:
    """只复制工作台自己 uploads 里的文件（/api/files/<名>），外链不抓。"""
    u = str(url or "")
    if not u.startswith("/api/files/"):
        return None
    name = Path(u.rsplit("/", 1)[-1]).name
    src = Path(data_dir) / "uploads" / name
    if not name or not src.is_file():
        return None
    dest = dest_dir / name
    if name in used:
        dest = dest_dir / f"{dest.stem}-{len(used)}{dest.suffix}"
    used.add(dest.name)
    try:
        shutil.copyfile(src, dest)
    except OSError:
        return None
    return dest.name


def write_handoff(data_dir: str, task: dict, from_name: Optional[str],
                  to_name: Optional[str], note: str = "",
                  type_name: Optional[str] = None,
                  events: Optional[list] = None,
                  steers: Optional[list] = None,
                  created_at: str = "") -> dict:
    """生成标准交接包 data/handoffs/task-<原任务id>/：
    task.json + context.md + handoff.md + inputs/ + artifacts/。
    包内一切文本先过打码，绝不含凭据。"""
    root = handoff_dir(data_dir, task["id"])
    (root / "inputs").mkdir(parents=True, exist_ok=True)
    (root / "artifacts").mkdir(parents=True, exist_ok=True)

    def masked(v: Any) -> str:
        return mask_sensitive(v or "")[0]

    atts = task.get("attachments_list") or []
    arts = task.get("artifacts_list") or []
    used: set = set()
    input_files, artifact_files = [], []
    for a in atts:
        if isinstance(a, dict):
            got = _copy_local(data_dir, a.get("url"), root / "inputs", used)
            if got:
                input_files.append(got)
    for a in arts:
        if isinstance(a, dict):
            got = _copy_local(data_dir, a.get("url"),
                              root / "artifacts", used)
            if got:
                artifact_files.append(got)

    meta = {
        "task_id": task["id"], "title": masked(task.get("title")),
        "type_name": type_name, "status": task.get("status"),
        "from_agent": from_name, "to_agent": to_name,
        "created_at": task.get("created_at"),
        "handoff_at": created_at, "note": masked(note),
        "inputs": input_files, "artifacts": artifact_files,
        "artifact_urls": [masked(a.get("url")) for a in arts
                          if isinstance(a, dict) and a.get("url")],
    }
    (root / "task.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    progress = [e for e in (events or []) if e.get("kind") in
                ("progress", "started", "relay_progress", "bridge_progress",
                 "relay_dispatched", "bridge_dispatched", "enqueued",
                 "awaiting_pmo", "blocked", "failed", "steer")][-30:]
    ctx = [f"# 交接上下文：任务 #{task['id']}「{masked(task.get('title'))}」",
           "", "## 原需求", masked(task.get("body")) or "（无正文）"]
    if progress:
        ctx += ["", "## 进度日志"] + [
            f"- [{e.get('created_at')}] {e.get('kind')}："
            f"{masked(e.get('detail'))}" for e in progress]
    if task.get("result"):
        ctx += ["", "## 原执行者已产出的部分结果",
                masked(task["result"])[:8000]]
    if task.get("error"):
        ctx += ["", "## 原任务阻塞/错误", masked(task["error"])[:2000]]
    if steers:
        ctx += ["", "## 中途追加指令（全部有效，冲突处以最新为准）"] + [
            f"- {masked(s.get('content'))}" for s in steers]
    if input_files:
        ctx += ["", "## 输入文件（inputs/）"] + \
            [f"- inputs/{f}" for f in input_files]
    if artifact_files or meta["artifact_urls"]:
        ctx += ["", "## 已有产物"] + \
            [f"- artifacts/{f}" for f in artifact_files] + \
            [f"- {u}" for u in meta["artifact_urls"]
             if not u.startswith("/api/files/")]
    (root / "context.md").write_text("\n".join(ctx) + "\n",
                                     encoding="utf-8")

    rel = f"data/handoffs/task-{task['id']}/"
    hand = [
        f"# 交接说明：任务 #{task['id']} 续跑",
        "",
        f"- 原执行者：{from_name or '未指派'} → 新执行者：{to_name or '待定'}",
        f"- 交接包位置：`{rel}`（工作台 data 目录下）",
        "- 先读 `context.md`（原需求+进度+已有产物）与 `task.json`，"
        "核对已完成部分再动手，不要从头重做。",
        "- 输入文件在 `inputs/`，已有产物在 `artifacts/`（外链产物见"
        " context.md 列表）。",
        "- 包内已脱敏：不含任何凭据；如需凭据走各自的安全通道，不要"
        "在任务正文里索要明文。",
    ]
    if note.strip():
        hand += ["", "## 换人备注", masked(note)]
    (root / "handoff.md").write_text("\n".join(hand) + "\n",
                                     encoding="utf-8")
    return {"path": rel, "files": list_handoff_files(data_dir, task["id"])}


def list_handoff_files(data_dir: str, task_id: int) -> list[dict]:
    root = handoff_dir(data_dir, task_id)
    if not root.is_dir():
        return []
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            out.append({"path": str(p.relative_to(root)),
                        "size": p.stat().st_size})
    return out


def handoff_file_path(data_dir: str, task_id: int,
                      rel: str) -> Optional[Path]:
    """交接包内文件解析：拒绝穿越与链接，只回包内真实文件。"""
    root = handoff_dir(data_dir, task_id).resolve()
    if not root.is_dir():
        return None
    cand = (root / rel).resolve()
    if root not in cand.parents or not cand.is_file():
        return None
    return cand


# ---------------------------------------------------------------- 原生穿透
def native_entry(agent: Optional[dict], task_id: int,
                 workspace_root: str = "") -> Optional[dict]:
    """任务卡原生入口信息：有什么给什么，没有的不编造链接。
    返回 {kind,label,lines:[{label,value,copy}]}；无执行者返回 None。"""
    if not agent:
        return None
    cfg = agent.get("config") if isinstance(agent.get("config"), dict) else {}
    adapter = agent.get("adapter") or ""
    name = agent.get("name") or ""
    lines: list[dict] = []

    def add(label: str, value: Any, copy: bool = False) -> None:
        if value not in (None, ""):
            lines.append({"label": label, "value": str(value),
                          "copy": bool(copy)})

    if adapter == "container_agent":
        host = str(cfg.get("host_workspace") or cfg.get("workspace_path")
                   or "").rstrip("/")
        if host:
            add("工作目录", f"{host}/task-{task_id}", copy=True)
            add("产物目录", f"{host}/task-{task_id}", copy=True)
        elif workspace_root:
            add("工作目录（容器内）",
                f"{workspace_root.rstrip('/')}/task-{task_id}", copy=True)
            add("产物目录（容器内）",
                f"{workspace_root.rstrip('/')}/task-{task_id}", copy=True)
        else:
            add("工作目录", f"task-{task_id}（未配置工作区根目录）")
        kind, label = "workspace", "容器智能体工作目录"
    elif adapter == "muse_network":
        add("互联工人", cfg.get("worker_name") or name)
        add("说明", "经互联转发，无原生会话深链；在对应工人窗口查看")
        kind, label = "network", "互联工人"
    elif adapter == "muse_relay":
        add("中转工人", cfg.get("worker") or name)
        add("派单 scope", cfg.get("scope"))
        kind, label = "relay", "中转站工人"
    elif adapter == "launcher_bridge":
        add("桥账号", cfg.get("account") or name)
        add("说明", "拉取桥窗口执行，无深链；在对应窗口查看")
        kind, label = "bridge", "PC 桥账号"
    elif adapter in ("openai_compatible", "openai_video",
                     "openai_image", "code_render"):
        add("模型", cfg.get("model") or
            ("、".join(cfg.get("models") or []) or None))
        base = str(cfg.get("base_url") or "")
        if base:
            host = urlparse(base).hostname
            add("渠道", host or "已配置服务地址")
        kind, label = "channel", "模型/渠道"
    elif adapter == "webhook_service":
        add("服务", name)
        kind, label = "webhook", "Webhook 服务"
    elif adapter == "mock":
        add("说明", "模拟执行者，无原生会话")
        kind, label = "mock", "模拟"
    else:
        add("执行者", name)
        kind, label = "agent", "执行者"
    return {"kind": kind, "label": label, "agent_name": name,
            "adapter": adapter, "lines": lines}


# ---------------------------------------------------------------- 审阅 diff
def snapshot_diff_summary(data_dir: str, task_id: int,
                          snapshots: list[dict]) -> Optional[dict]:
    """与上一快照的文件差异摘要：比对最近两个快照包的成员清单。
    快照不足两个返回 None（前端只渲染结果，不编造 diff）。"""
    if len(snapshots) < 2:
        return None
    store = Path(data_dir) / "shadow" / f"task-{int(task_id)}"

    def members(snap: dict) -> dict:
        path = store / f"{snap.get('id')}.tar.gz"
        out: dict = {}
        if not path.is_file():
            return out
        try:
            with tarfile.open(path, "r:gz") as tf:
                for m in tf.getmembers()[:5000]:
                    if m.isfile():
                        out[m.name] = m.size
        except Exception:
            return {}
        return out

    new, old = members(snapshots[0]), members(snapshots[1])
    if not new and not old:
        return None
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(k for k in set(new) & set(old) if new[k] != old[k])
    return {"from_label": snapshots[1].get("label"),
            "to_label": snapshots[0].get("label"),
            "added": added[:50], "removed": removed[:50],
            "changed": changed[:50],
            "added_count": len(added), "removed_count": len(removed),
            "changed_count": len(changed)}


# ---------------------------------------------------------------- 额度大盘
_ERROR_RULES = [
    ("额度不足", ("额度", "quota", "rate limit", "余额不足", "insufficient")),
    ("超时", ("timeout", "timed out", "超时")),
    ("上游报错", ("http 4", "http 5", "上游", "bad gateway", "502", "503")),
    ("配置缺失", ("配置缺失", "未配置", "missing", "not configured")),
    ("连接失败", ("connect", "连接", "network", "dns", "unreachable")),
]


def error_category(text: Any) -> str:
    t = str(text or "").lower()
    for name, keys in _ERROR_RULES:
        if any(k in t for k in keys):
            return name
    return "其他"


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def today_task_stats(tasks: list[dict], now: datetime, tz) -> dict:
    """今日成功率与报错分布：只按任务表真实终态统计，无数据给 None/空。"""
    today = now.astimezone(tz).date()
    done = failed = blocked = 0
    errors: dict[str, int] = {}
    for t in tasks:
        status = t.get("status")
        if status not in ("done", "failed", "blocked"):
            continue
        dt = _parse_dt(t.get("finished_at") or t.get("updated_at"))
        if dt is None or dt.astimezone(tz).date() != today:
            continue
        if status == "done":
            done += 1
        elif status == "failed":
            failed += 1
            cat = error_category(t.get("error"))
            errors[cat] = errors.get(cat, 0) + 1
        else:
            blocked += 1
            cat = error_category(t.get("error"))
            errors[cat] = errors.get(cat, 0) + 1
    denom = done + failed
    return {"date": today.isoformat(), "done": done, "failed": failed,
            "blocked": blocked,
            "success_rate": round(done / denom, 4) if denom else None,
            "error_distribution": [
                {"category": k, "count": v}
                for k, v in sorted(errors.items(), key=lambda x: -x[1])]}


def mask_account_label(label: Any) -> str:
    """账号标签脱敏：大盘免登录可见，邮箱样式只留冒号前/首段。"""
    t = str(label or "账号")
    t = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "", t)
    return t.rstrip(":： ") or "账号"
