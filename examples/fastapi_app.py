"""接法 A 的最小例子：已有 FastAPI 后端，挂上余温。

    pip install fastapi uvicorn
    AFTERGLOW_API_BASE=https://api.anthropic.com AFTERGLOW_API_KEY=sk-... uvicorn examples.fastapi_app:app --port 8000
"""
import os

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import afterglow
from afterglow.fastapi_router import router

afterglow.configure(data_dir="./data/afterglow", user="她", ai="他")

app = FastAPI()
app.include_router(router)
app.mount("/marks", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "..", "web"), html=True), name="marks")


@app.on_event("startup")
def _start():
    afterglow.start()          # 心跳线程：每分钟褪色 + 安静了就判


# 你自己的聊天接口里，每轮这样接两下：
def build_system_prompt(session_id: str, base_prompt: str) -> str:
    card = afterglow.card_for("web", session_id)       # 这轮要不要递卡（新对话递整张，之后只递变化）
    return base_prompt + ("\n\n" + card["text"] if card["inject"] else "")


def after_reply(user_text: str, ai_text: str):
    afterglow.feed("web", user_text, ai_text)           # 喂进去，攒够一段安静了第三方自己读
