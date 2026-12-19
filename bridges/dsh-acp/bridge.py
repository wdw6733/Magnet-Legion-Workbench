#!/usr/bin/env python3
"""DSH ACP 桥接服务：接收 Agent军团工作台 webhook 任务，驱动本机 DSH（ACP stdio）执行，回调结果。

纯标准库单文件。配置走环境变量（.env）：
  BRIDGE_PORT        监听端口（默认 8931）
  BRIDGE_SECRET      与工作台成员配置一致的共享密钥（必填）
  WORKBENCH_URL      工作台地址，如 http://<服务器地址>:8930（必填）
  AGENT_TOKEN        工作台里该成员的回调 Token（必填）
  DSH_BIN            dsh 可执行文件（默认 dsh）
  DSH_CWD            DSH 会话工作目录（默认当前用户 home 下 workspace，不存在则 home）
  ACP_AUTO_APPROVE   1=自动批准 DSH 工具权限请求（默认 0 拒绝，安全优先）
  TASK_TIMEOUT       单任务超时秒（默认 1800）
"""
import json
import os
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("BRIDGE_PORT", "8931"))
SECRET = os.environ.get("BRIDGE_SECRET", "")
WORKBENCH = os.environ.get("WORKBENCH_URL", "").rstrip("/")
AGENT_TOKEN = os.environ.get("AGENT_TOKEN", "")
DSH_BIN = os.environ.get("DSH_BIN", "dsh")
DSH_CWD = os.environ.get("DSH_CWD") or str(Path.home() / "workspace")
if not Path(DSH_CWD).is_dir():
    DSH_CWD = str(Path.home())
AUTO_APPROVE = os.environ.get("ACP_AUTO_APPROVE", "0") == "1"
DSH_MODEL = os.environ.get("DSH_MODEL", "")  # JSON 数组字符串，如 ["provider","model"]
TIMEOUT = int(os.environ.get("TASK_TIMEOUT", "1800"))


def callback(task_id, action, payload):
    if not WORKBENCH or not AGENT_TOKEN:
        print(f"[bridge] 回调未配置，跳过 {action} task={task_id}", flush=True)
        return
    req = urllib.request.Request(
        f"{WORKBENCH}/api/agent/tasks/{task_id}/{action}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Agent-Token": AGENT_TOKEN},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(f"[bridge] callback {action} task={task_id} -> {r.status}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[bridge] callback {action} task={task_id} 失败: {e}", flush=True)


class AcpClient:
    """最小 ACP v1 stdio 客户端：initialize / session/new / session/prompt。"""

    def __init__(self):
        self.proc = subprocess.Popen(
            [DSH_BIN, "--profile", "acp"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=DSH_CWD)
        self.next_id = 0
        self.pending = {}
        self.updates = []
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                ev = self.pending.pop(msg["id"], None)
                if ev:
                    ev[1].append(msg)
                    ev[0].set()
            elif msg.get("method") == "session/update":
                self.updates.append(msg.get("params", {}))
            elif msg.get("method") == "session/request_permission" and "id" in msg:
                self._permission(msg)

    def _permission(self, msg):
        options = (msg.get("params") or {}).get("options") or []
        chosen = None
        for o in options:
            kind = o.get("kind", "")
            if AUTO_APPROVE and kind.startswith("allow"):
                chosen = o.get("optionId")
                break
            if not AUTO_APPROVE and kind.startswith("reject"):
                chosen = o.get("optionId")
                break
        outcome = ({"outcome": "selected", "optionId": chosen} if chosen
                   else {"outcome": "cancelled"})
        self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})

    def _send(self, obj):
        with self.lock:
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()

    def call(self, method, params, timeout):
        self.next_id += 1
        rid = self.next_id
        ev = (threading.Event(), [])
        self.pending[rid] = ev
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not ev[0].wait(timeout):
            raise TimeoutError(f"ACP {method} 超时（{timeout}s）")
        msg = ev[1][0]
        if "error" in msg:
            raise RuntimeError(f"ACP {method} 错误: {json.dumps(msg['error'])[:300]}")
        return msg.get("result") or {}

    def run_prompt(self, text, on_progress=None):
        self.call("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}},
            "clientInfo": {"name": "legion-dsh-bridge", "version": "0.1"}}, 60)
        sess = self.call("session/new", {"cwd": DSH_CWD, "mcpServers": []}, 60)
        sid = sess.get("sessionId")
        if not sid:
            raise RuntimeError(f"session/new 未返回 sessionId: {str(sess)[:200]}")
        if DSH_MODEL:
            self.call("session/set_config_option",
                      {"sessionId": sid, "configId": "model", "value": DSH_MODEL}, 30)
        stop = threading.Event()

        def heartbeat():
            while not stop.wait(60):
                if on_progress:
                    on_progress()
        threading.Thread(target=heartbeat, daemon=True).start()
        try:
            result = self.call("session/prompt", {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": text}]}, TIMEOUT)
        finally:
            stop.set()
        chunks = []
        for u in self.updates:
            upd = u.get("update") or {}
            if upd.get("sessionUpdate") == "agent_message_chunk":
                content = upd.get("content") or {}
                if content.get("type") == "text":
                    chunks.append(content.get("text", ""))
        try:
            self.call("session/close", {"sessionId": sid}, 15)
        except Exception:
            pass
        return "".join(chunks).strip(), result.get("stopReason", "")

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


def run_task(payload):
    task_id = payload.get("task_id")
    title = payload.get("title", "")
    body = payload.get("body", "")
    prompt = body if body and body != title else title
    callback(task_id, "progress", {"stage": "DSH 已接单", "log": "正在启动会话"})
    client = AcpClient()
    try:
        text, stop_reason = client.run_prompt(
            prompt,
            on_progress=lambda: callback(task_id, "heartbeat", {"stage": "DSH 执行中"}))
        if not text:
            text = f"（DSH 无文本输出，stopReason={stop_reason}）"
        callback(task_id, "complete", {"result": text})
    except Exception as e:  # noqa: BLE001
        print(f"[bridge] task={task_id} 失败: {e}", flush=True)
        callback(task_id, "fail", {"reason": str(e)[:500]})
    finally:
        client.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[bridge] {self.address_string()} {fmt % args}", flush=True)

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/health", "/"):
            self._json(200, {"ok": True, "service": "dsh-acp-bridge",
                             "workbench_configured": bool(WORKBENCH and AGENT_TOKEN)})
        else:
            self._json(404, {"ok": False})

    def do_POST(self):
        if self.path not in ("/hook", "/"):
            return self._json(404, {"ok": False, "error": "not found"})
        if SECRET and self.headers.get("Authorization", "") != f"Bearer {SECRET}":
            return self._json(401, {"ok": False, "error": "unauthorized"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._json(400, {"ok": False, "error": "bad json"})
        if not payload.get("task_id"):
            return self._json(400, {"ok": False, "error": "task_id required"})
        threading.Thread(target=run_task, args=(payload,), daemon=True).start()
        self._json(202, {"ok": True, "accepted": payload["task_id"]})


if __name__ == "__main__":
    print(f"[bridge] 监听 0.0.0.0:{PORT}，DSH_CWD={DSH_CWD}，auto_approve={AUTO_APPROVE}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
