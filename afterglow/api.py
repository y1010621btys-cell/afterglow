# -*- coding: utf-8 -*-
"""接口层：跟框架无关。handle(方法, 路径, 查询参数, 请求体) -> (状态码, 内容)。
内容是 dict 就当 JSON，是 str 就当纯文字。fastapi_router.py 和 server.py 都只是把请求转到这里。

GET  /api/marks/state      页面用的全部数据
GET  /api/marks/text       给 AI 看的纯文字账（带 id）
GET  /api/marks/catalog    目录（部位 / 种类 / 道具 / 护理）+ 称呼
GET  /api/marks/card       ?ch=web|tg&sid=对话id  这一轮要不要递卡、递什么
GET  /api/marks/log        第三方判断流水
GET  /api/marks/models     页面「读的模型」可选项（AFTERGLOW_MODELS）
POST /api/marks/feed       {"user": 用户这句, "ai": AI 这句, "ch": "web"}  喂一轮对话
POST /api/marks/settings | add | edit | op | catalog/add | judge   都要带 "by": "her"（用户）/ "him"（AI）
"""
import json
import os

from . import core
from . import catalog as C

P = "/api/marks/"


def _models():
    raw = os.environ.get("AFTERGLOW_MODELS") or ""
    try:
        v = json.loads(raw) if raw else []
    except Exception:
        v = [x.strip() for x in raw.split(",") if x.strip()]
    return {"models": [x if isinstance(x, str) else str(x.get("id") or x.get("name") or "") for x in v if x]}


def _catalog():
    with core._LOCK:
        core._load()
    out = C.catalog_public()
    out["names"] = {"user": core.U, "ai": core.A}
    out["body"] = dict(core.BODY)
    return out


def handle(method, path, q=None, body=None):
    q = q or {}
    body = body if isinstance(body, dict) else {}
    if not path.startswith(P):
        return 404, {"ok": False, "error": "not found"}
    p = path[len(P):].strip("/")
    try:
        if method == "GET":
            if p == "state":
                return 200, core.state()
            if p == "text":
                return 200, core.text_summary()
            if p == "catalog":
                return 200, _catalog()
            if p == "card":
                ch = "tg" if q.get("ch") == "tg" else "web"
                return 200, core.card_for(ch, str(q.get("sid") or "")[:80], str(q.get("q") or "")[:600], str(q.get("preview") or "0") not in ("0", ""))
            if p == "log":
                return 200, {"log": core.judge_log()}
            if p == "models":
                return 200, _models()
        elif method == "POST":
            if p == "feed":
                ch = str(body.get("ch") or "web")
                if ch not in ("web", "tg"):
                    ch = "web"
                core.feed(ch, str(body.get("user") or ""), str(body.get("ai") or ""))
                return 200, {"ok": True}
            if p == "settings":
                return 200, {"ok": True, "settings": core.set_settings(body)}
            if p == "add":
                return 200, {"ok": True, "mark": core.manual_add(body)}
            if p == "edit":
                return 200, {"ok": True, "mark": core.manual_edit(body)}
            if p == "op":
                return 200, {"ok": True, "res": core.manual_op(body)}
            if p == "catalog/add":
                return 200, core.catalog_add(body)
            if p == "judge":
                core._by(body)
                with core._LOCK:
                    d = core._load()
                    core.tg_scan(d)
                    core._save(d)
                return 200, {"ok": True, "res": {ch: core.judge_channel(ch, True) for ch in ("web", "tg")}}
    except Exception as e:
        return 400, {"ok": False, "error": str(e)}
    return 404, {"ok": False, "error": "not found"}
