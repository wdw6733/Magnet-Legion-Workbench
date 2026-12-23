#!/usr/bin/env python3
"""容器智能体：接收工作台 webhook 任务，工具循环调 OpenAI 兼容模型执行，回调结果。

纯标准库。配置走环境变量：
  AGENT_PORT       监听端口（默认 8932）
  AGENT_SECRET     与工作台成员配置一致的共享密钥（必填）
  WORKBENCH_URL    工作台地址（必填）
  AGENT_TOKEN      工作台回调 Token（必填）
  MODEL_BASE_URL   OpenAI 兼容接口地址，如 http://<服务器地址>:<端口>/v1（必填）
  MODEL_API_KEY    模型接口 Key（必填）
  MODEL_NAME       模型名（必填）
  WORKSPACE        工作区根目录（默认 /workspace）
  AGENT_PUBLIC_URL 本服务对外地址（成果文件链接用，可空）
  TASK_TIMEOUT     单任务超时秒（默认 1800）
  MAX_STEPS        工具循环最大步数（默认 50）
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("AGENT_PORT", "8932"))
SECRET = os.environ.get("AGENT_SECRET", "")
WORKBENCH = os.environ.get("WORKBENCH_URL", "").rstrip("/")
AGENT_TOKEN = os.environ.get("AGENT_TOKEN", "")
MODEL_BASE = os.environ.get("MODEL_BASE_URL", "").rstrip("/")
MODEL_KEY = os.environ.get("MODEL_API_KEY", "")
MODEL_NAME = os.environ.get("MODEL_NAME", "")
WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
PUBLIC_URL = os.environ.get("AGENT_PUBLIC_URL", "").rstrip("/")
TIMEOUT = int(os.environ.get("TASK_TIMEOUT", "1800"))
MAX_STEPS = int(os.environ.get("MAX_STEPS", "50"))

BLACKLIST = [
    r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\s+/(\s|$|\*)",
    r"\bmkfs\b", r"\bdd\b.*\bof=/dev/", r">\s*/dev/(sd|nvme|hd)",
    r"\b(shutdown|reboot|poweroff|halt)\b", r":\(\)\s*\{",
    r"\bchmod\s+-R\s+777\s+/", r"\bchown\s+-R\b.*\s/(\s|$)",
    r"/etc/(passwd|shadow|sudoers)", r"\bdocker\b", r"\bkubectl\b",
    r"\biptables\b", r"\bsystemctl\b", r"\bmount\b", r"\bumount\b",
]


def callback(task_id, action, payload):
    if not WORKBENCH or not AGENT_TOKEN:
        print(f"[agent] 回调未配置，跳过 {action} task={task_id}", flush=True)
        return
    req = urllib.request.Request(
        f"{WORKBENCH}/api/agent/tasks/{task_id}/{action}",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "X-Agent-Token": AGENT_TOKEN},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(f"[agent] callback {action} task={task_id} -> {r.status}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[agent] callback {action} task={task_id} 失败: {e}", flush=True)


def fetch_steers(task_id):
    """步进前取中途追加指令：取走即回执，注入下一步上下文。
    返回 (steer 文本列表, 任务状态)；取不到返回 ([], "")，不阻塞执行。"""
    if not WORKBENCH or not AGENT_TOKEN:
        return [], ""
    req = urllib.request.Request(
        f"{WORKBENCH}/api/agent/tasks/{task_id}/steers",
        headers={"X-Agent-Token": AGENT_TOKEN}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
        return [x.get("content", "") for x in data.get("steers", [])], \
            data.get("status", "")
    except Exception as e:  # noqa: BLE001
        print(f"[agent] 取 steer 失败 task={task_id}: {e}", flush=True)
        return [], ""


def safe_path(task_dir: Path, rel: str) -> Path:
    p = (task_dir / rel).resolve()
    if task_dir.resolve() not in p.parents and p != task_dir.resolve():
        raise ValueError(f"路径越出工作区: {rel}")
    return p


def run_tool(task_dir: Path, name: str, args: dict) -> str:
    if name == "shell":
        cmd = str(args.get("command", ""))
        # ssh 远程只读查询需要 docker/systemctl 等词，豁免这几条；破坏性模式仍拦
        pats = BLACKLIST
        if cmd.strip().startswith("ssh "):
            pats = [x for x in BLACKLIST if "docker" not in x and "systemctl" not in x
                    and "kubectl" not in x and "iptables" not in x]
        for pat in pats:
            if re.search(pat, cmd):
                return f"拒绝执行：命中危险命令黑名单（{pat}）"
        try:
            r = subprocess.run(cmd, shell=True, cwd=task_dir, capture_output=True,
                               text=True, timeout=min(int(args.get("timeout", 300)), 900))
            out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
            return f"exit={r.returncode}\n{out[-8000:]}"
        except subprocess.TimeoutExpired:
            return "命令超时"
    if name == "write_file":
        p = safe_path(task_dir, str(args["path"]))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(args.get("content", "")), encoding="utf-8")
        return f"已写入 {args['path']}（{p.stat().st_size} 字节）"
    if name == "read_file":
        p = safe_path(task_dir, str(args["path"]))
        return p.read_text(encoding="utf-8", errors="replace")[:12000]
    if name == "list_dir":
        p = safe_path(task_dir, str(args.get("path", ".")))
        return "\n".join(sorted(str(x.relative_to(task_dir)) + ("/" if x.is_dir() else f" ({x.stat().st_size}B)")
                                 for x in p.rglob("*") if x.is_file() or x.is_dir()))[:8000] or "(空)"
    if name == "http_get":
        req = urllib.request.Request(str(args["url"]), headers={"User-Agent": "container-agent"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read(200000).decode("utf-8", "replace")[:12000]
    return f"未知工具 {name}"


TOOLS = [
    {"type": "function", "function": {"name": "shell", "description": "在任务工作区执行 shell 命令（可用 git/ffmpeg/curl/python3）",
     "parameters": {"type": "object", "properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}}, "required": ["command"]}}},
    {"type": "function", "function": {"name": "write_file", "description": "写文件到工作区",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "read_file", "description": "读工作区文件",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "list_dir", "description": "列工作区文件",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "http_get", "description": "GET 一个 URL 返回文本",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
]

SYSTEM = """你是容器智能体，在服务器容器的任务工作区里干活。必须用工具真执行，不要只给方案，不要编造结果。
调用工具的方法：输出一个代码块，格式严格如下（一次一个，执行结果会回给你再继续）：
```tool
{"name": "shell", "args": {"command": "ls -la"}}
```
可用工具：shell(command,timeout) / write_file(path,content) / read_file(path) / list_dir(path) / http_get(url)。
规则：先看工作区现状；产出文件放工作区；没看到工具返回的真实结果前不要声称完成；
全部做完后输出最终总结（不要再带 tool 代码块）：直接回答用户的问题，查到什么说什么、卡在哪说清；禁止回「请看工作区」「已达最大步数」这类空话。
危险操作（删数据/付款/发布/明文密码）不要做，说明阻塞。回答用中文。最终回复必须是纯文本中文，直接说结论；严禁任何字符画、盲文点阵、ASCII art、图案化排版，一个点阵字符都不许出现；数据用列表或表格逐行列；禁止把目录或文件列表画成图案；不要复述工具原始输出的乱码。\nSSH：容器内有 openssh-client，私钥在环境变量 SSH_KEY_PATH 指向的只读文件（默认 /secrets/id_ed25519），连接命令形如 ssh -i $SSH_KEY_PATH -p <端口> -o StrictHostKeyChecking=accept-new <用户>@<主机> '<命令>'。具体主机/端口/红线见任务上下文注入的技能，不要向用户索要连接信息。"""


def chat(messages):
    body = {"model": MODEL_NAME, "messages": messages, "tools": TOOLS, "temperature": 0.3}
    req = urllib.request.Request(
        f"{MODEL_BASE}/chat/completions", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {MODEL_KEY}"},
        method="POST")
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


def is_garbage(text: str) -> bool:
    """盲文点阵/字符画检测：盲文字符占比高或多行纯点阵。"""
    if not text:
        return True
    braille = sum(1 for ch in text if 0x2800 <= ord(ch) <= 0x28FF)
    if braille >= 20 and braille / max(len(text), 1) > 0.05:
        return True
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and ln.strip() != "```"]
    if lines:
        dot_lines = sum(1 for ln in lines
                        if sum(1 for ch in ln if 0x2800 <= ord(ch) <= 0x28FF) / len(ln) > 0.5)
        if dot_lines / len(lines) > 0.3:
            return True
    return False


EMPTY_FINAL = ("请看工作区", "已达最大步数", "请查看工作区", "见工作区产出")

def force_final(messages, title, tool_outputs):
    """步数耗尽/空话收尾时，强制用已收集工具结果生成直接答复（不再调工具）。"""
    evidence = "\n\n".join(tool_outputs[-8:])[:12000] if tool_outputs else "（没有收集到工具结果）"
    msgs = messages + [{"role": "user", "content":
        f"停止调用工具，现在必须直接回答用户的问题「{title}」。基于下面已收集的工具结果作答："
        f"查到什么说什么、关键数据逐行列、没查到的说清卡在哪。禁止回「请看工作区」「已达最大步数」等空话，"
        f"禁止字符画。\n\n已收集结果：\n{evidence}"}]
    try:
        resp = chat(msgs)
        out = resp["choices"][0]["message"].get("content") or ""
        # 模型若仍想调工具/回空话，剥掉 tool 块后仍空则用证据摘要
        out = re.sub(r"```tool.*?```", "", out, flags=re.S).strip()
        if out and not any(x in out for x in EMPTY_FINAL) and not is_garbage(out):
            return out
    except Exception as e:  # noqa: BLE001
        print(f"[agent] 强制收尾失败: {e}", flush=True)
    return ("根据已收集到的信息回答如下（部分信息未能查全，卡点见后）：\n" + evidence[:4000])

def run_task(task_id, title, body):
    task_dir = WORKSPACE / f"task-{task_id}"
    task_dir.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(60):
            callback(task_id, "heartbeat", {"stage": "执行中"})

    threading.Thread(target=heartbeat, daemon=True).start()
    deadline = time.time() + TIMEOUT
    try:
        callback(task_id, "progress", {"stage": "已开工", "log": "容器智能体接单"})
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": f"# {title}\n\n{body}"}]
        final = ""
        tool_outputs = []
        warned = False
        for step in range(MAX_STEPS):
            steers, task_status = fetch_steers(task_id)
            if task_status in ("superseded", "cancelled"):
                print(f"[agent] task={task_id} 已{task_status}（换执行者/取消），"
                      "停止执行防重复", flush=True)
                return
            for content in steers:
                if content.strip():
                    messages.append({"role": "user", "content":
                        f"【中途追加指令】{content}\n请按此纠偏继续，"
                        "与原需求冲突处以此为准。"})
                    callback(task_id, "progress",
                             {"stage": "已收到追加指令", "log": content[:160]})
            if not warned and step >= max(MAX_STEPS - 5, 1):
                warned = True
                messages.append({"role": "user", "content":
                    f"提醒：还剩约 {MAX_STEPS - step} 步。尽快收尾：能回答就直接输出最终答复，不要再开新探索；"
                    "最终答复必须直接回答问题，禁止「请看工作区」类空话。"})
            if time.time() > deadline:
                raise TimeoutError(f"任务超时（{TIMEOUT}s）")
            resp = chat(messages)
            msg = resp["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if not calls:
                content = msg.get("content") or ""
                m = re.search(r"```tool\s*(\{.*?\})\s*```", content, re.S)
                if not m:
                    final = content
                    break
                try:
                    spec = json.loads(m.group(1))
                except Exception:
                    final = content
                    break
                fn, args = spec.get("name", ""), spec.get("args") or {}
                callback(task_id, "progress", {"stage": f"步骤{step + 1}", "log": f"{fn}: {str(args)[:160]}"})
                try:
                    out = run_tool(task_dir, fn, args)
                except Exception as e:  # noqa: BLE001
                    out = f"工具出错: {e}"
                tool_outputs.append(f"{fn}: {out[:2000]}")
                messages.append({"role": "assistant", "content": content})
                messages.append({"role": "user", "content": f"工具 {fn} 执行结果：\n{out[:12000]}\n继续：还需要工具就再输出 tool 代码块，全部完成就输出最终总结。"})
                continue
            messages.append(msg)
            for c in calls:
                fn = c["function"]["name"]
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                except Exception:
                    args = {}
                callback(task_id, "progress", {"stage": f"步骤{step + 1}", "log": f"{fn}: {str(args)[:160]}"})
                try:
                    out = run_tool(task_dir, fn, args)
                except Exception as e:  # noqa: BLE001
                    out = f"工具出错: {e}"
                tool_outputs.append(f"{fn}: {out[:2000]}")
                messages.append({"role": "tool", "tool_call_id": c.get("id", fn), "content": out[:12000]})
        else:
            final = force_final(messages, title, tool_outputs)
        if not final.strip() or any(x in final for x in EMPTY_FINAL):
            final = force_final(messages, title, tool_outputs)
        # 盲文点阵/字符画过滤：要求模型重答纯文本，最多2次，仍乱码回工具原始结果摘要
        retries = 0
        while is_garbage(final) and retries < 2:
            retries += 1
            print(f"[agent] task={task_id} 最终回复疑似点阵乱码，第{retries}次要求重答", flush=True)
            messages.append({"role": "assistant", "content": final[:500]})
            messages.append({"role": "user", "content": "你刚才的回复是盲文点阵/字符画，用户看不懂，作废。请只用纯文本中文重新给出最终总结：做了什么、关键数据（列表逐行）、产出文件、验证结果。严禁任何点阵字符、字符画、图案排版。"})
            try:
                resp = chat(messages)
                final = resp["choices"][0]["message"].get("content") or ""
            except Exception as e:  # noqa: BLE001
                print(f"[agent] 重答失败: {e}", flush=True)
                break
        if is_garbage(final):
            summary = "\n\n".join(tool_outputs[-3:]) if tool_outputs else "（无工具输出）"
            final = "模型多次回复乱码已拦截，以下是工具原始结果摘要：\n" + summary[:4000]
        files = [str(p.relative_to(task_dir)) for p in sorted(task_dir.rglob("*")) if p.is_file()]
        urls = [f"{PUBLIC_URL}/files/task-{task_id}/{f}" for f in files] if PUBLIC_URL else []
        result = final + ("\n\n产出文件（工作区 task-%d/）：\n" % task_id + "\n".join(files) if files else "")
        callback(task_id, "complete", {"result": result[:8000], "artifact_urls": urls[:20]})
    except Exception as e:  # noqa: BLE001
        callback(task_id, "fail", {"reason": str(e)[:500]})
    finally:
        stop.set()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"ok": True, "service": "container-agent", "model": MODEL_NAME})
        if self.path.startswith("/files/"):
            rel = self.path[len("/files/"):]
            try:
                p = safe_path(WORKSPACE, rel)
            except ValueError:
                return self._json(403, {"error": "forbidden"})
            if not p.is_file():
                return self._json(404, {"error": "not found"})
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path not in ("/hook", "/"):
            return self._json(404, {"error": "not found"})
        if SECRET and self.headers.get("Authorization", "") != f"Bearer {SECRET}":
            return self._json(401, {"error": "unauthorized"})
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        except Exception:
            return self._json(400, {"error": "bad json"})
        task_id = payload.get("task_id")
        threading.Thread(target=run_task, args=(task_id, payload.get("title", ""),
                                                 payload.get("body", "")), daemon=True).start()
        self._json(202, {"ok": True, "task_id": task_id})


if __name__ == "__main__":
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    print(f"[agent] listening :{PORT} model={MODEL_NAME} base={MODEL_BASE}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
