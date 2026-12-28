# -*- coding: utf-8 -*-
"""已经有 FastAPI 后端的，挂上就行：

    import afterglow
    from afterglow.fastapi_router import router
    afterglow.configure(data_dir="./data/afterglow", user="她", ai="他")
    app.include_router(router)
    afterglow.start()        # 心跳线程：每分钟褪色 + 该判的判

页面：把 web/index.html 当静态文件挂到 /marks/（或者任何路径，接口地址在页面里 ?api= 可改）。
"""
import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from . import api

router = APIRouter()


def _out(code, res):
    if isinstance(res, str):
        return PlainTextResponse(res, status_code=code)
    return JSONResponse(res, status_code=code)


@router.get("/api/marks/{path:path}")
async def _get(path: str, request: Request):
    code, res = await asyncio.to_thread(api.handle, "GET", api.P + path, dict(request.query_params))
    return _out(code, res)


@router.post("/api/marks/{path:path}")
async def _post(path: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    code, res = await asyncio.to_thread(api.handle, "POST", api.P + path, dict(request.query_params), body)
    return _out(code, res)
