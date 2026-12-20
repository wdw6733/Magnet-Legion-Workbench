"""代码渲染：模型写 HTML/Canvas 动画脚本，容器内 headless chromium 逐帧截图合成 MP4。

契约：页面含 <canvas id="film" width="1280" height="720"> 与全局函数
window.renderFrame(p)（p 为 0..1 进度，调用后画布呈现该帧），无外部资源。
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

FPS = 30
WIDTH, HEIGHT = 1280, 720


class CodeRenderError(RuntimeError):
    """带步骤名的渲染失败。"""


def extract_html(text: str) -> str:
    """从模型输出剥 markdown 代码块，取完整 HTML。"""
    t = (text or "").strip()
    m = re.search(r"```(?:html)?\s*\n(.*?)```", t, re.S | re.I)
    if m:
        t = m.group(1).strip()
    start = t.lower().find("<!doctype")
    if start < 0:
        start = t.lower().find("<html")
    if start > 0:
        t = t[start:]
    end = t.lower().rfind("</html>")
    if end >= 0:
        t = t[: end + len("</html>")]
    return t.strip()


def validate_html(html: str) -> list[str]:
    """契约校验，返回问题清单（空=合格）。"""
    problems = []
    low = html.lower()
    if "<canvas" not in low or 'id="film"' not in low.replace("'", '"'):
        problems.append('缺少 <canvas id="film">')
    if "renderframe" not in low:
        problems.append("缺少 window.renderFrame(p) 函数")
    if re.search(r"(src|href)\s*=\s*[\"']https?://", low):
        problems.append("引用了外部资源（渲染环境无外网依赖，须自包含）")
    if len(html) < 200:
        problems.append("HTML 过短，疑似不是完整页面")
    return problems


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _chromium_bin() -> str:
    for name in (os.environ.get("CHROMIUM_BIN", ""), "chromium", "chromium-browser",
                 "google-chrome", "google-chrome-stable"):
        if name and shutil.which(name):
            return shutil.which(name)
    raise CodeRenderError("渲染步骤失败：容器内找不到 chromium（镜像需 apt 装 chromium）")


class _CDP:
    def __init__(self, ws_url: str):
        import websocket  # websocket-client
        self.ws = websocket.create_connection(ws_url, timeout=30)
        self._id = 0

    def call(self, method: str, **params):
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CodeRenderError(f"CDP {method} 失败：{msg['error']}")
                return msg.get("result") or {}

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def render_html_to_mp4(html: str, out_path: Path, duration: int = 15,
                       progress=None) -> Path:
    """逐帧截图（30fps）+ ffmpeg 合成 mp4。progress(done, total) 可选回调。"""
    problems = validate_html(html)
    if problems:
        raise CodeRenderError("契约校验失败：" + "；".join(problems))
    if not shutil.which("ffmpeg"):
        raise CodeRenderError("渲染步骤失败：容器内找不到 ffmpeg")
    duration = max(1, min(int(duration or 15), 60))
    total = duration * FPS
    chrome = _chromium_bin()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="code-render-") as td:
        td = Path(td)
        page = td / "film.html"
        page.write_text(html, encoding="utf-8")
        frames = td / "frames"
        frames.mkdir()
        port = _free_port()
        proc = subprocess.Popen(
            [chrome, "--headless=new", "--no-sandbox", "--disable-gpu",
             "--disable-dev-shm-usage", "--hide-scrollbars",
             f"--window-size={WIDTH},{HEIGHT}",
             f"--remote-debugging-port={port}", "--remote-allow-origins=*",
             f"--user-data-dir={td}/profile", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            ws_url = None
            for _ in range(100):
                try:
                    with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
                        targets = json.load(r)
                    for t in targets:
                        if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                            ws_url = t["webSocketDebuggerUrl"]
                            break
                    if ws_url:
                        break
                except Exception:
                    time.sleep(0.2)
            if not ws_url:
                raise CodeRenderError("渲染步骤失败：chromium CDP 起不来")
            cdp = _CDP(ws_url)
            try:
                cdp.call("Page.enable")
                cdp.call("Emulation.setDeviceMetricsOverride", width=WIDTH,
                         height=HEIGHT, deviceScaleFactor=1, mobile=False)
                cdp.call("Page.navigate", url=page.as_uri())
                # 等页面与 renderFrame 就绪
                ready = False
                for _ in range(50):
                    r = cdp.call("Runtime.evaluate",
                                 expression="typeof window.renderFrame === 'function'",
                                 returnByValue=True)
                    if (r.get("result") or {}).get("value") is True:
                        ready = True
                        break
                    time.sleep(0.2)
                if not ready:
                    raise CodeRenderError("渲染步骤失败：页面里没有 window.renderFrame 函数（脚本可能报错）")
                for i in range(total):
                    p = i / max(1, total - 1)
                    r = cdp.call("Runtime.evaluate",
                                 expression=f"window.renderFrame({p:.6f})",
                                 returnByValue=True, awaitPromise=True)
                    if r.get("exceptionDetails"):
                        raise CodeRenderError(
                            f"渲染步骤失败：第 {i} 帧 renderFrame 报错："
                            f"{str(r['exceptionDetails'])[:300]}")
                    shot = cdp.call("Page.captureScreenshot", format="png",
                                    clip={"x": 0, "y": 0, "width": WIDTH,
                                          "height": HEIGHT, "scale": 1},
                                    captureBeyondViewport=False)
                    (frames / f"{i:05d}.png").write_bytes(
                        base64.b64decode(shot["data"]))
                    if progress and (i % FPS == 0 or i == total - 1):
                        progress(i + 1, total)
            finally:
                cdp.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        # ffmpeg 合成
        cmd = ["ffmpeg", "-y", "-framerate", str(FPS),
               "-i", str(frames / "%05d.png"),
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
               "-preset", "medium", "-movflags", "+faststart",
               "-r", str(FPS), str(out_path)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not out_path.exists():
            raise CodeRenderError(f"合成步骤失败：ffmpeg {r.stderr[-400:]}")
    return out_path
