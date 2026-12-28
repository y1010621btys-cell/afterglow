# -*- coding: utf-8 -*-
"""余温内置的模型调用：只用标准库，支持 Anthropic 格式（/v1/messages）和 OpenAI 格式（/v1/chat/completions）。

环境变量：
  AFTERGLOW_API_BASE    接口地址，比如 https://api.anthropic.com 或你的中转 https://xxx.com
  AFTERGLOW_API_KEY     密钥
  AFTERGLOW_API_FORMAT  anthropic（默认）或 openai
  AFTERGLOW_MODEL       模型名，比如 claude-opus-4-6
不想用这个？在自己的代码里 afterglow.configure(llm=你的函数)，函数签名 (system, user) -> 文本 或 None。
"""
import json
import logging
import os
import urllib.error
import urllib.request


def call(system, user, model=None, max_tokens=700, timeout=90):
    base = (os.environ.get("AFTERGLOW_API_BASE") or "").rstrip("/")
    key = os.environ.get("AFTERGLOW_API_KEY") or ""
    fmt = (os.environ.get("AFTERGLOW_API_FORMAT") or "anthropic").lower()
    model = model or os.environ.get("AFTERGLOW_MODEL") or "claude-opus-4-6"
    if not base or not key:
        logging.warning("[afterglow] 没配 AFTERGLOW_API_BASE / AFTERGLOW_API_KEY，读不了对话")
        return None
    if fmt == "openai":
        url = base + ("" if base.endswith("/chat/completions") else ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions"))
        body = {"model": model, "max_tokens": max_tokens, "stream": False,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    else:
        url = base + ("" if base.endswith("/messages") else ("/messages" if base.endswith("/v1") else "/v1/messages"))
        body = {"model": model, "max_tokens": max_tokens, "system": system, "stream": False,
                "messages": [{"role": "user", "content": user}]}
        headers = {"x-api-key": key, "Authorization": f"Bearer {key}", "anthropic-version": "2023-06-01", "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            js = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        logging.warning(f"[afterglow] 模型 {e.code}: {e.read()[:200]!r}")
        return None
    except Exception as e:
        logging.warning(f"[afterglow] 模型调用失败：{e}")
        return None
    if fmt == "openai":
        return ((js.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return "".join(b.get("text", "") for b in js.get("content", []) if b.get("type") == "text")
