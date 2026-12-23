"""Shadow 快照：代码类任务工作区每轮执行前打包快照，可一键回滚。

范围硬限制（安全边界，测试覆盖）：
- 快照目标只能是「容器智能体工作区根目录」下的 task-<任务号> 一个目录，
  任务号必须是正整数，解析后父目录必须正好等于工作区根，绝不碰其它目录；
- 快照存工作台 data/shadow/task-<id>/（仓外，不污染任何 .git）；
- 回滚只清空并恢复该 task 目录，解包拒绝绝对路径 / .. 穿越 / 指向
  目录外的链接成员；回滚前自动再快照当前状态，防误滚；
- 每任务保留最近 KEEP 个快照，超出删最旧，防占满磁盘。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

KEEP = 5
MAX_BYTES = int(os.environ.get("SHADOW_MAX_BYTES", str(200 * 1024 * 1024)))
_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$")


class ShadowError(Exception):
    pass


def task_dir_for(workspace_root: str, task_id) -> Path:
    """目标目录解析 + 范围校验。任何越界都抛 ShadowError。"""
    if not workspace_root:
        raise ShadowError("未配置容器智能体工作区目录（AGENT_WORKSPACE_DIR）")
    try:
        tid = int(task_id)
    except (TypeError, ValueError):
        raise ShadowError(f"任务号不合法：{task_id!r}")
    if tid <= 0 or str(task_id).strip() != str(tid):
        raise ShadowError(f"任务号不合法：{task_id!r}")
    root = Path(workspace_root).resolve()
    target = (root / f"task-{tid}").resolve()
    # 硬限制：目标的父目录必须正好是工作区根（防 task-../ 之类拼接穿越）
    if target.parent != root or target.name != f"task-{tid}":
        raise ShadowError("快照目标越出工作区范围，已拒绝")
    return target


def store_dir(data_dir: str, task_id) -> Path:
    tid = int(task_id)
    if tid <= 0:
        raise ShadowError(f"任务号不合法：{task_id!r}")
    return Path(data_dir) / "shadow" / f"task-{tid}"


def _now_id() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"{ts}-{secrets.token_hex(3)}"


def _dir_stats(target: Path) -> tuple[int, int]:
    files, total = 0, 0
    if target.is_dir():
        for p in target.rglob("*"):
            if p.is_file() and not p.is_symlink():
                files += 1
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    return files, total


def list_snapshots(data_dir: str, task_id) -> list[dict]:
    """按时间倒序（新→旧）列快照元信息。"""
    d = store_dir(data_dir, task_id)
    if not d.is_dir():
        return []
    out = []
    for meta_path in d.glob("*.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        sid = str(meta.get("id") or meta_path.stem)
        if not _SNAPSHOT_ID_RE.match(sid):
            continue
        if not (d / f"{sid}.tar.gz").is_file():
            continue
        out.append(meta)
    out.sort(key=lambda m: (m.get("created_at") or "", m.get("id") or ""),
             reverse=True)
    return out


def _prune(data_dir: str, task_id, keep: int = KEEP) -> list[str]:
    """保留最近 keep 个，删更旧的 tar+meta。返回被删 id 列表。"""
    snaps = list_snapshots(data_dir, task_id)
    removed = []
    d = store_dir(data_dir, task_id)
    for meta in snaps[keep:]:
        sid = meta["id"]
        for suffix in (".tar.gz", ".json"):
            try:
                (d / f"{sid}{suffix}").unlink()
            except OSError:
                pass
        removed.append(sid)
    return removed


def create_snapshot(workspace_root: str, data_dir: str, task_id,
                    label: str = "", meta_extra: Optional[dict] = None,
                    keep: int = KEEP) -> dict:
    """把 task-<id> 目录打包到 data/shadow/task-<id>/<时间戳-随机>.tar.gz。

    目录不存在时按空目录快照（第一轮执行前就是空的，回滚=清空，语义正确）。
    meta_extra 可带需求/结果摘要一起存档，列表里能看到当时上下文。
    """
    target = task_dir_for(workspace_root, task_id)
    files, total = _dir_stats(target)
    if total > MAX_BYTES:
        raise ShadowError(
            f"工作区 {total} 字节超过快照上限 {MAX_BYTES}，未快照")
    d = store_dir(data_dir, task_id)
    d.mkdir(parents=True, exist_ok=True)
    sid = _now_id()
    while (d / f"{sid}.tar.gz").exists():
        sid = _now_id()
    tar_path = d / f"{sid}.tar.gz"
    tmp_path = d / f".{sid}.tmp"
    try:
        with tarfile.open(tmp_path, "w:gz") as tar:
            if target.is_dir():
                for p in sorted(target.rglob("*")):
                    rel = p.relative_to(target)
                    # 不跟随指向目录外的链接：链接本身若指向外部直接跳过
                    if p.is_symlink():
                        dest = (p.parent / os.readlink(p)).resolve() \
                            if not os.path.isabs(os.readlink(p)) \
                            else Path(os.readlink(p)).resolve()
                        if target not in dest.parents and dest != target:
                            continue
                    tar.add(p, arcname=str(rel), recursive=False)
        tmp_path.replace(tar_path)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    meta = {"id": sid, "task_id": int(task_id),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "label": label or "手动快照",
            "files": files, "bytes": total,
            "archive_bytes": tar_path.stat().st_size}
    if meta_extra:
        for k in ("title", "body", "result"):
            if meta_extra.get(k):
                meta[k] = str(meta_extra[k])[:2000]
    (d / f"{sid}.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    _prune(data_dir, task_id, keep=keep)
    return meta


def _validate_member(member: tarfile.TarInfo, target: Path) -> Path:
    name = member.name
    if not name or name.startswith("/") or name.startswith("\\"):
        raise ShadowError(f"快照含非法路径成员：{name!r}，拒绝回滚")
    dest = (target / name).resolve()
    if dest != target and target not in dest.parents:
        raise ShadowError(f"快照成员越出目标目录：{name!r}，拒绝回滚")
    if member.issym() or member.islnk():
        link = member.linkname or ""
        if os.path.isabs(link):
            raise ShadowError(f"快照含绝对链接成员：{name!r}，拒绝回滚")
        link_dest = (dest.parent / link).resolve()
        if link_dest != target and target not in link_dest.parents:
            raise ShadowError(f"快照链接指向目录外：{name!r}，拒绝回滚")
    if not (member.isfile() or member.isdir()
            or member.issym() or member.islnk()):
        raise ShadowError(f"快照含不支持的成员类型：{name!r}，拒绝回滚")
    return dest


def rollback(workspace_root: str, data_dir: str, task_id,
             snapshot_id: str, keep: int = KEEP) -> dict:
    """回滚到指定快照：先自动快照当前状态，再清空目标目录并解包恢复。

    只动 task-<id> 这一个目录；快照 id 严格校验，防路径拼接。
    """
    if not _SNAPSHOT_ID_RE.match(str(snapshot_id or "")):
        raise ShadowError(f"快照 id 不合法：{snapshot_id!r}")
    target = task_dir_for(workspace_root, task_id)
    d = store_dir(data_dir, task_id)
    tar_path = (d / f"{snapshot_id}.tar.gz").resolve()
    if tar_path.parent != d.resolve() or not tar_path.is_file():
        raise ShadowError("快照不存在")
    # 先全量校验成员，校验不过一个字节都不动
    with tarfile.open(tar_path, "r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            _validate_member(m, target)
    pre = create_snapshot(workspace_root, data_dir, task_id,
                          label=f"回滚到 {snapshot_id} 前自动快照",
                          keep=keep + 1)  # 临时多留一个，防把要回滚的挤掉
    # 清空目标目录内容（只删 target 内部，target 本身保留）
    target.mkdir(parents=True, exist_ok=True)
    for child in list(target.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    with tarfile.open(tar_path, "r:gz") as tar:
        for m in members:
            dest = _validate_member(m, target)
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(m)
                if src is None:
                    continue
                with open(dest, "wb") as fh:
                    shutil.copyfileobj(src, fh)
            elif m.issym():
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists() or dest.is_symlink():
                    dest.unlink()
                os.symlink(m.linkname, dest)
            # 硬链接成员已校验范围，为安全起见不重建（内容文件都在包里）
    _prune(data_dir, task_id, keep=keep)
    restored = next((s for s in list_snapshots(data_dir, task_id)
                     if s["id"] == snapshot_id), None)
    return {"ok": True, "task_id": int(task_id),
            "restored_snapshot": restored or {"id": snapshot_id},
            "pre_rollback_snapshot": pre}
