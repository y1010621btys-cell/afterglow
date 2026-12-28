# -*- coding: utf-8 -*-
"""自带的小服务器（只用标准库，不用装任何东西）：页面 + 接口 + 心跳线程。

    python -m afterglow.server                 # http://127.0.0.1:7788/
    python -m afterglow.server --demo          # 演示数据 + 假模型，先看看长什么样
    python -m afterglow.server --port 7788 --host 127.0.0.1

环境变量见 README（AFTERGLOW_API_BASE / AFTERGLOW_API_KEY / AFTERGLOW_MODEL / AFTERGLOW_DATA / AFTERGLOW_TOKEN …）。
放到公网时一定设 AFTERGLOW_TOKEN：打开 http://…/?token=你的口令 一次，浏览器记住（cookie），之后直接进；
别的程序调接口带头 Authorization: Bearer 你的口令。
"""
import argparse
import hmac
import json
import os
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import api, core

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
TOKEN = os.environ.get("AFTERGLOW_TOKEN") or ""
TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}


class Handler(BaseHTTPRequestHandler):
    server_version = "afterglow"

    def log_message(self, *a):
        pass

    def _send(self, code, obj, ctype=None, extra=None):
        if isinstance(obj, bytes):
            body = obj
        elif isinstance(obj, str):
            body, ctype = obj.encode("utf-8"), ctype or "text/plain; charset=utf-8"
        else:
            body, ctype = json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"
        self.send_response(code)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authed(self, q):
        if not TOKEN:
            return True
        got = ""
        h = self.headers.get("Authorization") or ""
        if h.startswith("Bearer "):
            got = h[7:].strip()
        if not got:
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "afterglow_token":
                    got = v
        got = got or q.get("token", "")
        return hmac.compare_digest(got.encode(), TOKEN.encode())

    def _q(self):
        u = urlparse(self.path)
        return u, {k: v[0] for k, v in parse_qs(u.query).items()}

    def do_GET(self):
        u, q = self._q()
        if not self._authed(q):
            return self._send(401, "需要口令：打开 /?token=你的口令")
        extra = {}
        if TOKEN and q.get("token"):
            extra["Set-Cookie"] = f"afterglow_token={TOKEN}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000"
        if u.path.startswith(api.P):
            code, res = api.handle("GET", u.path, q)
            return self._send(code, res, extra=extra)
        rel = u.path.lstrip("/") or "index.html"
        fp = os.path.normpath(os.path.join(WEB, rel))
        if fp.startswith(WEB + os.sep) and os.path.isfile(fp):
            with open(fp, "rb") as f:
                return self._send(200, f.read(), TYPES.get(os.path.splitext(fp)[1].lower()), extra)
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        u, q = self._q()
        if not self._authed(q):
            return self._send(401, {"ok": False, "error": "unauthorized"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        code, res = api.handle("POST", u.path, q, body)
        self._send(code, res)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="afterglow", description="余温 · Afterglow 自带服务器")
    ap.add_argument("--host", default=os.environ.get("AFTERGLOW_HOST") or "127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("AFTERGLOW_PORT") or 7788))
    ap.add_argument("--demo", action="store_true", help="演示数据 + 假模型（数据放临时目录，不碰你的）")
    a = ap.parse_args(argv)
    if a.demo:
        from . import demo
        core.configure(data_dir=os.path.join(tempfile.gettempdir(), "afterglow-demo"), llm=demo.fake_llm)
        demo.seed()
    else:
        core.configure()
    if a.host not in ("127.0.0.1", "localhost", "::1") and not TOKEN:
        print("⚠ 监听在非本机地址但没设 AFTERGLOW_TOKEN，谁都能看。", file=sys.stderr)
    core.start()
    print(f"余温 · Afterglow  http://{a.host}:{a.port}/   数据 {core.DATA_DIR}")
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
