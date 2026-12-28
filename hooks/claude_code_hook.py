#!/usr/bin/env python3
"""余温 · Claude Code 钩子（UserPromptSubmit）：每轮你说话前，问一下余温这轮要不要把「此刻身上的痕迹」递给 AI。
递不递由服务端按对话（session_id）决定：新对话第一轮递整张；之后只递它不知道的变化。
它看到的是身体的样子，不是记忆，也不用它记任何东西。服务端不通 / 超时就什么都不输出，不挡你的消息。

环境变量：AFTERGLOW_URL（默认 http://127.0.0.1:7788）、AFTERGLOW_TOKEN（设了口令的话）。
装法见 README「接法 C」。"""
import json
import os
import sys
import urllib.parse
import urllib.request

try:
    inp = json.load(sys.stdin)
except Exception:
    sys.exit(0)
base = os.environ.get("AFTERGLOW_URL", "http://127.0.0.1:7788").rstrip("/")
q = urllib.parse.urlencode({"ch": "tg", "sid": str(inp.get("session_id") or "")[:80]})
req = urllib.request.Request(base + "/api/marks/card?" + q)
if os.environ.get("AFTERGLOW_TOKEN"):
    req.add_header("Authorization", "Bearer " + os.environ["AFTERGLOW_TOKEN"])
try:
    with urllib.request.urlopen(req, timeout=4) as r:
        d = json.loads(r.read().decode("utf-8"))
except Exception:
    sys.exit(0)
if d.get("inject") and d.get("text"):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": d["text"]}}, ensure_ascii=False))
