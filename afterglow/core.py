# -*- coding: utf-8 -*-
"""余温 · Afterglow —— 亲密时身上留下的痕迹，按真实皮肤的样子一天天淡下去；不在同一段对话里的 AI 也「看得见」。

三件事：
  ① 认：AI 自己不用记。每轮对话喂进来（feed），或者读 Claude Code 的对话记录（transcript），攒成一段；
     一段安静 15 分钟、而且出现了真会留痕的动作，交给第三方模型读一遍，只输出 new / again / care / gone，服务端按目录校验后落账。
  ② 退：不靠模型猜。每处痕迹 = 若干层，每层按 种类 × 力度 × 部位 × 工具 × 叠加 × 护理 算出何时褪完，
     进度落在哪个阶段就是什么颜色、什么样子、摸着怎样（目录在 catalog.py）。心跳线程每分钟往前推一下。
  ③ 看：递给 AI 的是「此刻身体的样子」，不是记忆。开新对话递一次整张，之后只递它不知道的变化。
配置：configure(...) 或环境变量，见 README。数据：DATA_DIR/marks_data.json；判断流水 marks_log.jsonl（不存对话原文）。
自检：python -m afterglow.core
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

try:
    from . import catalog as C
except ImportError:      # 直接 python core.py 跑
    import catalog as C

DATA_DIR = os.path.expanduser(os.environ.get("AFTERGLOW_DATA") or "~/.afterglow")
DATA_FILE = os.path.join(DATA_DIR, "marks_data.json")
LOG_FILE = os.path.join(DATA_DIR, "marks_log.jsonl")
U = os.environ.get("AFTERGLOW_USER") or "她"     # 用户的称呼（卡片、说明里用）
A = os.environ.get("AFTERGLOW_AI") or "他"       # AI 的称呼
# 身体：f / m / 空（不限）。目录里有些部位只属于一种身体（乳房、外阴…/ 胸肌、下身…），经期只算 f 的那一方
BODY = {"her": os.environ.get("AFTERGLOW_USER_BODY", "f"), "him": os.environ.get("AFTERGLOW_AI_BODY", "m")}


def _fits(r, who):
    """这个部位放在这具身体上说得通吗（目录里 only=her 是女性身体的部位，only=him 是男性的）。"""
    only = r.get("only")
    want = BODY.get(who) if who else ""
    return not only or not want or {"her": "f", "him": "m"}.get(only) == want
BJ = timezone(timedelta(hours=8))

IDLE_MIN = 15           # 一段安静多久算这场结束，交去判（一场只判一次，省钱）
MAX_TURNS = 80          # 攒到这么多条不等安静，先判一次（很长的场景）
DAILY_CAP = 12          # 一天最多判几次（兜底防烧钱）
TURN_CLIP = 260         # 每条只给第三方看这么多字
MAX_OUT = 700           # 第三方最多回多少 token
MIN_GAP_S = 120         # 同一通道两次判断至少隔多久
TICK_S = 60
ARCHIVE_KEEP = 300
EVENTS_KEEP = 400
CARD_MAX_HER = 10
CARD_MAX_HIM = 6
TG_CHAN = re.compile(r"<channel\b[^>]*>(.*?)</channel>", re.S)

# 真会留下痕迹的动作 / 结果（收紧过：疼、打、印这种日常字不算）。一段里命中不到 2 次就不判，闲聊零花费；
# 判的时候也只把命中的那几条（连同前后各一条）给第三方看
KW = re.compile(r"吸出|嘬|吮住|咬|啃|掐|拧|抓出|抓破|指甲|扇|巴掌|抽了|抽打|鞭|皮带|藤条|戒尺|板子|拍子|打屁股|打了.{0,4}下|"
                r"绑|捆|勒|铐|项圈|乳夹|夹子|滴蜡|蜡油|写字|写上|划开|划破|刀|针|纹身|穿孔|吻痕|牙印|齿印|指印|掌印|淤|青紫|发紫|"
                r"红肿|肿了|破皮|渗血|流血|跪|磨破|磨红|嗓子哑|腿软|酸胀|扯头发|掐脖|冰敷|热敷|涂药|洗掉|遮瑕|消了|褪了|没了|"
                r"顶进|插进|插入|抽插|操你|操她|操进|干你|干到|做爱|撞进|撞得|顶到|最深|高潮|潮吹|深喉|口交|舔弄|舔她|含住|"
                r"震动棒|跳蛋|炮机|假阳具|肛塞|拉珠|按摩棒|AV棒|吸吮器|玩具")   # 做爱本身也会留下（红肿酸胀、腿软、第二天的酸痛）
# 力度 4、5 必须在原文里看得到「狠」的字眼，不然降回 3（第三方爱往重里判）
HARD = re.compile(r"用力|狠|重重|使劲|死死|发狠|破皮|渗血|流血|出血|淤青|发紫|青紫|肿起|棱子|血印|咬破|抽破|掐紫|一整晚|很久|好久|几十下|[二三四五六七八九十]+下")

class _FileRLock:
    """线程内可重入 + 跨进程（万一 uvicorn 开了多个 worker）的锁：最外层那次才去拿文件锁。"""
    def __init__(self):
        self._rl = threading.RLock()
        self._depth = 0
        self._fd = None

    def __enter__(self):
        self._rl.acquire()
        self._depth += 1
        if self._depth == 1:
            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                import fcntl
                self._fd = open(DATA_FILE + ".lock", "a")
                fcntl.flock(self._fd, fcntl.LOCK_EX)
            except Exception:
                self._fd = None
        return self

    def __exit__(self, *a):
        self._depth -= 1
        if self._depth == 0 and self._fd:
            try:
                self._fd.close()   # 关文件即放锁
            except Exception:
                pass
            self._fd = None
        self._rl.release()


_LOCK = _FileRLock()
_JUDGE_LOCK = threading.Lock()
_D = {}                 # 依赖：llm(system, user) -> text|None ；tg_proj（对话记录目录）；cycle_provider；model
_STARTED = [False]


def configure(data_dir=None, user=None, ai=None, llm=None, cycle=None, transcript_dir=None, transcript_mode=None, model=None, user_body=None, ai_body=None, **extra):
    """一次配好：
       data_dir        数据放哪（默认 ~/.afterglow，或环境变量 AFTERGLOW_DATA）
       user / ai       称呼，默认「她」「他」（比如改成 user="我", ai="你"）
       llm             自己的模型调用函数 (system, user) -> 文本；不给就用内置的（读 AFTERGLOW_API_* 环境变量）
       cycle           经期函数 () -> "in"（经期中）/ "pre"（快来了、推迟了）/ ""；不给就当平常
       transcript_dir  Claude Code 对话记录目录（*.jsonl），给了就自动读这个通道（比如 TG 插件那个窗口）
       transcript_mode "channel"（TG 等聊天插件，默认）或 "plain"（直接在终端里聊）
       model           第三方读对话用的模型名（页面设置里还能改）
       user_body / ai_body  "f" / "m" / ""（不限），默认 f / m：决定哪些部位可选、经期算谁"""
    global DATA_DIR, DATA_FILE, LOG_FILE, U, A, _HE
    if data_dir:
        DATA_DIR = os.path.expanduser(data_dir)
        DATA_FILE = os.path.join(DATA_DIR, "marks_data.json")
        LOG_FILE = os.path.join(DATA_DIR, "marks_log.jsonl")
    if user:
        U = user
    if ai:
        A = ai
        _HE = re.compile(r"(?<![其吉])" + re.escape(A))
    if user_body is not None:
        BODY["her"] = user_body
    if ai_body is not None:
        BODY["him"] = ai_body
    if llm:
        _D["llm"] = llm
    if cycle:
        _D["cycle_provider"] = cycle
    if transcript_dir:
        _D["tg_proj"] = os.path.expanduser(transcript_dir)
    if transcript_mode:
        _D["transcript_mode"] = transcript_mode
    if model:
        _D["model"] = model
    _D.update(extra)


def init(**deps):   # 旧名字
    _D.update(deps)


# ───────────────────────── 存取 ─────────────────────────
def _default():
    return {"settings": {"enabled": True, "mutual": False},
            "seq": 0, "marks": [], "archive": [], "trash": [], "events": [],
            "buf": {"web": [], "tg": []}, "cursor": {"tg_ts": 0.0},
            "seen": [], "inject": {"web": {}, "tg": {}}, "stage_seen": {},
            "judge": {"day": "", "n": 0, "last": {}, "fail": {}}}


def _load():
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {}
    base = _default()
    for k, v in base.items():
        if k not in d:
            d[k] = v
        elif isinstance(v, dict):
            for k2, v2 in v.items():
                d[k].setdefault(k2, v2)
    try:
        _apply_custom(d)
    except Exception as e:
        logging.warning(f"[afterglow] custom catalog: {e!r}")
    return d


def _save(d):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, DATA_FILE)


def _jlog(kind, **kw):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(ts=round(time.time()), kind=kind, **kw), ensure_ascii=False) + "\n")
    except Exception:
        pass


def _event(d, kind, mark, text, ts=None):
    d["events"].append({"ts": ts or time.time(), "kind": kind, "id": mark.get("id") if mark else None,
                        "who": mark.get("who") if mark else None, "text": text})
    d["events"] = d["events"][-EVENTS_KEEP:]


# ───────────────────────── 消退（纯计算） ─────────────────────────
# 叠加：同一块皮肤反复挨打/掐/压，比单下重得多（拍一下红一会儿，连拍几十下会肿会淤）。
# 这些种类按「同一处 3 小时内一共几下」往上加力度；吻痕、抓痕不叠（多吸几处是多几块，多抓是多几道）。
ACCUM = {"slap", "redness", "welt", "bruise", "deep_bruise", "petechiae", "broken_skin", "pinch", "twist",
         "fingerprint", "pressure_mark", "clamp_mark", "suction_mark", "bite_bruise"}
ACCUM_WINDOW = 3 * 3600


def _bump(n):
    return 3 if n >= 20 else 2 if n >= 8 else 1 if n >= 3 else 0


def _acc_count(m, h):
    """这一下（连同 3 小时内之前挨的）一共几下。"""
    if m["type"] not in ACCUM:
        return int(h.get("count") or 1)
    return sum(int(x.get("count") or 1) for x in (m.get("hits") or []) if h["ts"] - ACCUM_WINDOW <= x["ts"] <= h["ts"])


_CYC = {"ts": 0, "v": ""}


def _cycle():
    """用户现在是不是经期前后：in = 经期中，pre = 快来了 / 推迟了，"" = 平常。没接经期函数 / 读不到就当平常。"""
    if "cycle" in _D:
        return _D["cycle"]
    if time.time() - _CYC["ts"] < 600:
        return _CYC["v"]
    v = ""
    fn = _D.get("cycle_provider")
    if fn:
        try:
            v = fn() or ""
        except Exception:
            v = ""
    v = v if v in ("in", "pre") else ""
    _CYC.update(ts=time.time(), v=v)
    return v


def _mul(m, h):
    """皮肤 × 工具（× 经期）：皮薄的地方、集中受力的工具，同样几下更重；经期前后更容易青。"""
    reg = C.REGIONS.get(m["region"]) or {}
    base = reg.get("base") or m["region"]
    k = float(C.SKIN.get(base, 1.0)) * float(C.TOOL_HIT.get(h.get("tool") or m.get("tool") or "", 1.0))
    if h.get("cyc"):
        k *= 1.3 if base in C.CYCLE_SPOT else C.CYCLE_ALL
    return k


# 多种手段轮流弄同一处会叠（嘴→手指→玩具→进入，越轮越肿）；这些种类按「6 小时内用了几种手段」加重
STACK = {"sex_sore", "lip_swollen", "swollen", "soreness", "clamp_mark", "suction_mark", "kiss_flush", "throat_sore", "jaw_ache"}
LOAD_WINDOW = 6 * 3600


def eff_force(m, h):
    """叠加后的力度（1~5）：
       单下力度 + 下数（乘皮肤和工具，叠加型种类）；很扛的组合减一档；
       再加（合计最多 +2）：打在没好的旧伤上 +1、多种手段轮流弄（mix）+1~2、这块 6 小时内刚被别的弄过（load≥5）+1。
       re / mix / load 是落账那一刻算好存在这一层上的，之后不变。"""
    f = max(1, min(5, int(h.get("force") or 2)))
    e = f
    if m["type"] in ACCUM:
        mul = _mul(m, h)
        e = f + _bump(_acc_count(m, h) * mul)
        if mul <= 0.6 and f >= 2:      # 很扛的组合（散鞭打背、拍脚心）单下也轻一档；狠的组合靠下数乘系数往上叠
            e -= 1
    base = (C.REGIONS.get(m["region"]) or {}).get("base") or m["region"]
    bonus = (1 if h.get("re") else 0) + (min(2, int(h.get("mix", 1)) - 1) if m["type"] in STACK else 0) + (1 if float(h.get("load") or 0) >= 5 else 0)
    if h.get("cyc") and m["type"] in STACK and base in C.CYCLE_SPOT:
        bonus += 1
    return max(1, min(5, e + min(2, bonus)))


def _hit_end(m, h):
    """这一次留下的痕迹在什么时候褪完（护理按做的时刻把剩下的时间乘倍数）。"""
    t = C.TYPES.get(m["type"]) or C.TYPES["other"]
    reg = C.REGIONS.get(m["region"]) or {}
    f = eff_force(m, h)
    total = float(t["dur"][f - 1]) * float(reg.get("heal", 1.0)) * 3600.0
    end = h["ts"] + total
    for c in sorted(m.get("care") or [], key=lambda x: x["ts"]):
        spec = C.CARE.get(c.get("kind"))
        if not spec or c["ts"] < h["ts"] or c["ts"] >= end:
            continue
        if spec["only"] and m["type"] not in spec["only"]:
            continue
        age_h = (c["ts"] - h["ts"]) / 3600.0
        if not (spec["when"][0] <= age_h <= spec["when"][1]):
            continue
        end = c["ts"] + (end - c["ts"]) * spec["factor"]
    return end


def _stage_at(t, p):
    for i, s in enumerate(t["stages"]):
        if p <= s[0]:
            return i, s
    return len(t["stages"]) - 1, t["stages"][-1]


def _flags(t):
    fl = t.get("flags") or []
    out = {"wash": "wash" in fl, "perm": "perm" in fl, "feel": "feel" in fl, "scar_at": None}
    for x in fl:
        if x.startswith("scar_at:"):
            out["scar_at"] = int(x.split(":")[1])
    return out


def view(m, now=None):
    """一处痕迹此刻的样子：每次留下的进度、最新那层的阶段/颜色、底下叠着的旧层。"""
    now = now or time.time()
    t = C.TYPES.get(m["type"]) or C.TYPES["other"]
    fl = _flags(t)
    reg = C.REGIONS.get(m["region"]) or {"name": m["region"], "exposed": "hidden"}
    hits = []
    for h in m.get("hits") or []:
        end = _hit_end(m, h)
        span = max(1.0, end - h["ts"])
        p = max(0.0, (now - h["ts"]) / span)
        if fl["perm"]:
            p = min(p, 1.0)
        si, st = _stage_at(t, min(p, 1.0))
        hits.append({"ts": h["ts"], "force": h.get("force"), "cause": h.get("cause", ""), "tool": h.get("tool") or m.get("tool"),
                     "count": h.get("count", 1), "acc": _acc_count(m, h), "eff": eff_force(m, h), "re": bool(h.get("re")), "cyc": h.get("cyc", ""), "src": h.get("src", ""), "end": end, "p": round(p, 4), "stage": si,
                     "stage_name": st[1], "color": st[2], "look": st[3], "feel": st[4]})
    alive = [h for h in hits if h["p"] < 1.0 or fl["perm"]]
    main = max(alive, key=lambda h: h["ts"]) if alive else (max(hits, key=lambda h: h["ts"]) if hits else None)
    under = [h for h in alive if h is not main and h["stage_name"] != (main or {}).get("stage_name")]
    tool = C.TOOLS.get((main or {}).get("tool") or "") or {}
    return {
        "id": m["id"], "who": m["who"], "region": m["region"], "region_name": reg.get("name", m["region"]),
        "group": reg.get("group", ""), "type": m["type"], "type_name": t["name"], "type_group": t["group"],
        "render": t["render"], "perm": fl["perm"], "feel": fl["feel"], "wash": fl["wash"],
        "tool": (main or {}).get("tool"), "tool_name": tool.get("name", ""), "shape": tool.get("shape", ""),
        "exposed": reg.get("exposed", "hidden"), "covered": bool(m.get("covered")),
        "alive": bool(alive), "hits": hits, "main": main, "under": under,
        "count": sum(int(h.get("count") or 1) for h in alive) if alive else 0,
        "intensity": (0.55 if fl["perm"] and main["p"] >= 1 else round(max(0.12, 1.0 - 0.8 * min(1.0, main["p"])), 3)) if main else 0,
        "end": max((h["end"] for h in hits), default=0) if not fl["perm"] else None,
        "created": m.get("created"), "updated": m.get("updated"), "care": m.get("care") or [],
        "stages": [{"to": s[0], "name": s[1], "color": s[2]} for s in t["stages"]],
    }


# ───────────────────────── 时间的说法 ─────────────────────────
def _ago(sec):
    m = sec / 60.0
    if m < 10:
        return "刚刚"
    if m < 60:
        return f"{int(m)} 分钟前"
    h = m / 60.0
    if h < 20:
        return f"{int(h)} 小时前"
    days = (datetime.now(BJ).date() - (datetime.now(BJ) - timedelta(seconds=sec)).date()).days
    if days <= 1:
        return "昨天"
    if days == 2:
        return "前天"
    return f"{days} 天前"


def _bj(ts, fmt="%m-%d %H:%M"):
    return datetime.fromtimestamp(ts, BJ).strftime(fmt)


# ───────────────────────── 落账 ─────────────────────────
def _active(d, who=None):
    return [m for m in d["marks"] if who is None or m["who"] == who]


def _find_alive(d, who, region, typ, now):
    for m in d["marks"]:
        if m["who"] == who and m["region"] == region and m["type"] == typ and view(m, now)["alive"]:
            return m
    return None


def _norm_region(r, who):
    try:
        return resolve("region", r, who) or None
    except ValueError:
        return None


def _recent(d, who, region, typ, ts, f):
    """同一处这种自动痕迹 45 分钟内已经补过、而且不比这次轻 → 不再补（免得一场里刷屏）。"""
    for x in d["marks"]:
        if x["who"] == who and x["region"] == region and x["type"] == typ:
            for hh in x.get("hits") or []:
                if abs(ts - hh["ts"]) < 45 * 60 and int(hh.get("force") or 1) >= f:
                    return True
    return False


def add_hit(d, who, region, typ, tool, force, cause, ts, src, count=1, _companion=True, by="judge", _auto=False):
    """新留下一处；同一处同一种还没褪完 → 叠在上面（旧伤加新伤）。返回那处痕迹。"""
    now = time.time()
    force = max(1, min(5, int(force or 2)))
    typ = typ if typ in C.TYPES else "other"
    tool = tool if tool in C.TOOLS else ("other" if tool else "")
    hit = {"ts": float(ts or now), "force": force, "tool": tool, "cause": str(cause or "")[:40],
           "count": max(1, min(30, int(count or 1))), "src": src, "by": by}
    if typ in ACCUM:   # 同一处还有没褪完的旧伤（3 小时以前留的淤青/条痕/掌印…）→ 这一下更重
        for x in d["marks"]:
            if x["who"] != who or x["region"] != region or x["type"] not in ACCUM:
                continue
            if any(hh["ts"] < hit["ts"] - ACCUM_WINDOW and _hit_end(x, hh) > hit["ts"] for hh in x.get("hits") or []):
                hit["re"] = 1
                break
    if typ not in C.NOT_LOAD:   # 这块 6 小时内被哪些手段弄过、别的痕迹留下多少「负担」
        srcs, load = set(), 0.0
        for x in d["marks"]:
            if x["who"] != who or x["region"] != region or x["type"] in C.NOT_LOAD:
                continue
            for hh in x.get("hits") or []:
                if hit["ts"] - LOAD_WINDOW <= hh["ts"] <= hit["ts"] and _hit_end(x, hh) > hit["ts"]:
                    srcs.add(hh.get("tool") or x.get("tool") or x["type"])
                    if x["type"] != typ:
                        load += eff_force(x, hh)
        mix = len(srcs | {tool or typ})
        if mix > 1:
            hit["mix"] = mix
        if load:
            hit["load"] = round(load, 1)
    if _auto:
        hit["auto"] = 1
    if BODY.get(who) == "f" and typ not in C.NOT_LOAD:
        cy = _cycle()
        if cy:
            hit["cyc"] = cy
    m = _find_alive(d, who, region, typ, now)
    if m:
        m["hits"].append(hit)
        m["updated"] = now
        if len(m["hits"]) > 12:
            m["hits"] = m["hits"][-12:]
        _event(d, "again", m, f"{C.REGIONS[region]['name']}{C.TYPES[typ]['name']}又添了一层（{C.FORCE_NAMES[force]}）" + _tag(by), hit["ts"])
    else:
        d["seq"] += 1
        m = {"id": f"m{d['seq']}", "who": who, "region": region, "type": typ, "tool": tool,
             "hits": [hit], "care": [], "covered": False, "created": now, "updated": now}
        d["marks"].append(m)
        _event(d, "new", m, f"{C.REGIONS[region]['name']}留下{C.TYPES[typ]['name']}（{C.FORCE_NAMES[force]}）" + _tag(by), hit["ts"])
    comp = C.COMPANIONS.get(typ)
    ef = eff_force(m, hit)                      # 按叠加后的力度判断底下会不会淤
    if _companion and comp and ef >= comp[0]:
        add_hit(d, who, region, comp[1], tool, max(1, ef - 2), cause, ts, src, 1, _companion=False, by=by)   # 底下的淤青比表面轻两档
    if not _auto and typ not in C.NOT_LOAD:
        rb = (C.REGIONS.get(region) or {}).get("base") or region
        mix, load = int(hit.get("mix", 1)), float(hit.get("load") or 0)
        sw = C.SWELL_OF.get(rb)
        # 私处 / 后面 / 乳头 / 嘴唇被两种以上手段轮流弄过 → 自己肿起来（不用等第三方记）
        if sw and sw in C.TYPES and typ != sw and mix >= 2:
            f_sw = min(5, 1 + mix + (1 if load >= 6 else 0))
            if not _recent(d, who, region, sw, hit["ts"], f_sw):
                add_hit(d, who, region, sw, "", f_sw, "好几种轮流弄，肿起来了", hit["ts"], src, 1, _companion=False, by=by, _auto=True)
        # 皮薄 / 私密的地方被弄狠了、或者轮流弄过 → 有一阵碰不得
        if typ != "tender" and (rb in C.INTIMATE or C.SKIN.get(rb, 1.0) >= 1.4 or (hit.get("cyc") and rb in C.CYCLE_SPOT)) and (mix >= 2 or ef >= (3 if hit.get("cyc") else 4) or load >= 6):
            f_t = min(5, max(ef, 1 + mix))
            if not _recent(d, who, region, "tender", hit["ts"], f_t):
                add_hit(d, who, region, "tender", "", f_t, "刚被弄得太狠", hit["ts"], src, 1, _companion=False, by=by, _auto=True)
    return m


def add_care(d, m, kind, ts=None, by="judge"):
    if kind not in C.CARE:
        return False
    spec = C.CARE[kind]
    if spec["only"] and m["type"] not in spec["only"]:
        return False
    if kind == "cover":
        m["covered"] = True
    m.setdefault("care", []).append({"ts": float(ts or time.time()), "kind": kind, "by": by})
    m["updated"] = time.time()
    _event(d, "care", m, f"{C.REGIONS.get(m['region'], {}).get('name', '')}{C.TYPES[m['type']]['name']}：{spec['note']}" + _tag(by))
    return True


def _archive(d, m, why, ts=None):
    d["marks"] = [x for x in d["marks"] if x is not m]
    m["archived"] = min(ts or time.time(), time.time())
    m["why"] = why
    d["archive"].append(m)
    d["archive"] = d["archive"][-ARCHIVE_KEEP:]
    d["stage_seen"].pop(m["id"], None)


def heartbeat(d, now=None):
    """心跳：阶段变了记一笔、褪完了收起来、该留疤的长出疤。返回是否有变化。"""
    now = now or time.time()
    changed = False
    for m in list(d["marks"]):
        v = view(m, now)
        key = f"{v['main']['ts']:.0f}:{v['main']['stage']}" if v["main"] else ""
        if v["alive"]:
            old = d["stage_seen"].get(m["id"])
            if old and old != key and old.split(":")[0] == key.split(":")[0]:
                _event(d, "stage", m, f"{v['region_name']}{v['type_name']}褪成了{v['main']['stage_name']}", now)
                changed = True
            if old != key:
                d["stage_seen"][m["id"]] = key
                changed = True
            continue
        t = C.TYPES[m["type"]]
        sa = _flags(t)["scar_at"]
        if sa and any(int(h.get("force") or 0) >= sa for h in m["hits"]) and not m.get("scarred"):
            m["scarred"] = True
            add_hit(d, m["who"], m["region"], "scar", m.get("tool") or "", 2,
                    f"{t['name']}长好后留下的", v["end"], "heal")
        _event(d, "healed", m, f"{v['region_name']}{v['type_name']}褪干净了", v["end"] or now)
        _archive(d, m, "healed", v["end"])
        changed = True
    return changed


# ───────────────────────── 给他看的卡 ─────────────────────────
_HE = re.compile(r"(?<![其吉])" + re.escape(A))


def _you(t):
    """起因存的是旁白口吻（他…她…）；递给 AI 看的时候把 AI 的称呼换成「你」，有代入感。"""
    return _HE.sub("你", t or "")


def _line(v, now, you=False):
    mn = v["main"]
    if not mn:
        return ""
    nm = f"{v['region_name']} · {v['type_name']}" + (f" ×{v['count']}" if v["count"] > 1 else "")
    if mn.get("eff", 0) > (mn.get("force") or 0) and mn.get("acc", 1) >= 3:
        nm += f"（连着 {mn['acc']} 下）"
    if mn.get("re"):
        nm += "（打在没好的旧伤上）"
    cause = f"（{_you(mn['cause'])}）" if mn.get("cause") else ""
    when = _ago(now - mn["ts"])
    if v["feel"]:
        return f"- 感觉：{nm}，{when}{cause}——{mn['feel'] or mn['stage_name']}"
    if v["perm"] and mn["p"] >= 1:
        return f"- {nm}：{mn['look']}"
    look = mn["look"] or mn["stage_name"]
    sh = v.get("shape") or ""
    if mn["stage"] == 0 and sh and not any(sh[i:i + 2] in look for i in range(len(sh) - 1)):
        look += f"，{sh}"
    alive = [h for h in v["hits"] if h["p"] < 1]
    if len(alive) > 1 and v["under"]:
        olds = "、".join(sorted({h["stage_name"] for h in v["under"]}))
        s = f"- {nm}：{when}又添一层{cause}——{look}；底下还压着上回没褪的{olds}"
    else:
        s = f"- {nm}：{when}{cause}——{look}"
    if mn.get("feel"):
        s += f"；{mn['feel']}"
    if v["covered"]:
        s += "；用遮瑕盖着"
    elif v["exposed"] == "always":
        s += "；露在外面，衣服遮不住"
    return s


def _salience(v):
    mn = v["main"] or {}
    return (0 if v["feel"] else 1) * (1.0 - min(1.0, mn.get("p", 1))) + (0.3 if v["exposed"] == "always" else 0)


def card_text(d=None, now=None):
    d = d or _load()
    now = now or time.time()
    st = d["settings"]
    out = []
    for who, title, cap in (("her", f"## {U}身上的痕迹（此刻的样子）", CARD_MAX_HER), ("him", f"## 你身上{U}留的", CARD_MAX_HIM)):
        if who == "him" and not st.get("mutual"):
            continue
        vs = [view(m, now) for m in d["marks"] if m["who"] == who]
        vs = [v for v in vs if v["alive"]]
        if not vs:
            continue
        perm = [v for v in vs if v["perm"] and v["main"]["p"] >= 1]
        live = sorted([v for v in vs if v not in perm], key=_salience, reverse=True)
        lines = [_line(v, now, who == "him") for v in live[:cap]]
        rest = live[cap:]
        if rest:
            lines.append(f"- 另外还有 {len(rest)} 处很淡的：" + "、".join(f"{v['region_name']}{v['type_name']}" for v in rest[:6]))
        if perm:
            lines.append("- 长在身上的：" + "、".join(f"{v['region_name']}{v['type_name']}" for v in perm))
        out.append(title + "\n" + "\n".join(x for x in lines if x))
    if not out:
        return ""
    return ("\n\n".join(out) + "\n（这是身体此刻的样子，给你心里有数——不是要你复述的话。看见了、碰到了就自然反应；"
            "不用每次都提，也别解释它们是怎么被记下来的。）")


def _snapshot(d, now):
    """{痕迹 id: [阶段, 最新一层的时间, 来源, 显示用的那行]}，只算该让他知道的（关着互相留时不算他身上的）。"""
    out = {}
    for m in d["marks"]:
        if m["who"] == "him" and not d["settings"].get("mutual"):
            continue
        v = view(m, now)
        if v["alive"] and v["main"]:
            out[m["id"]] = [v["main"]["stage"], round(v["main"]["ts"]), v["main"].get("src", ""), v]
    return out


def _delta(old, cur, now, channel, last_fade):
    """跟上次递过的比：新冒出来的（他不在场时记下的）逐条说；褪色/褪干净一天最多合成一句。"""
    lines, fade = [], []
    for mid, (stg, ts, src, v) in cur.items():
        o = old.get(mid)
        if o is None or ts != o[1]:
            # 他自己这个窗口里刚发生的（这个窗口里判出来的、AI 自己用命令记的）他本来就知道，不用再说
            if (channel == "tg" and src in ("tg", "him")) or (channel == "web" and src == "web"):
                continue
            who = U if v["who"] == "her" else "你"
            lines.append(f"{who}身上刚添了：" + _line(v, now, v["who"] == "him")[2:])
        elif stg != o[0]:
            fade.append(f"{v['region_name']}{v['type_name']}褪成了{v['main']['stage_name']}")
    gone = [o[2] for mid, o in old.items() if mid not in cur and len(o) > 2 and isinstance(o[2], str) and o[2]]
    if (fade or gone) and now - last_fade > 20 * 3600:
        parts = fade + [f"{g}已经褪干净了" for g in gone]
        lines.append("（过了一阵：" + "；".join(parts[:6]) + "。）")
        return lines, True
    return lines, False


def card_for(channel, sid="", q="", preview=False):
    """要不要递、递什么。
    对话记录通道（比如 Claude Code 的 TG 窗口）：同一个窗口 AI 自己记得发生过什么 → 开新窗口递一次整张；之后只递他不知道的（用户在页面上补的、别的通道记的），
        一条一条说「刚添了什么」；褪色一天最多一句。不再因为「聊到身体」重复递。
    网页通道（卡片只注进那一轮、不留在记录里） → 隔了 3 小时以上算新的一场递整张，其余同上。"""
    now = time.time()
    with _LOCK:
        d = _load()
        if not d["settings"].get("enabled"):
            return {"inject": False, "text": "", "why": "off"}
        heartbeat(d, now)
        if preview:
            _save(d)
            text = card_text(d, now)
            return {"inject": bool(text), "text": text, "why": "preview"}
        cur = _snapshot(d, now)
        box = d["inject"].setdefault(channel, {})
        key = sid or "_"
        rec = box.get(key)
        fresh = rec is None or (channel == "web" and now - float(rec.get("ts") or 0) > 3 * 3600)
        if rec is not None and "seen" not in rec:      # 旧版记录：当作他已经都知道，不重新倒一大张
            rec = {"seen": {k: [x[0], x[1], f"{x[3]['region_name']}{x[3]['type_name']}"] for k, x in cur.items()}, "ts": now, "fade": now}
            fresh = False
        why, text = "", ""
        if fresh:
            text = card_text(d, now)
            why = "新窗口" if text else ""
            fade_ts = now
        else:
            lines, faded = _delta(rec.get("seen", {}), cur, now, channel, float(rec.get("fade") or 0))
            if lines:
                text = "\n".join(lines) + "\n（身体的变化，给你心里有数，不是要你复述的话。）"
                why = "有变化"
            fade_ts = now if faded else float(rec.get("fade") or 0)
        seen = {k: [x[0], x[1], f"{x[3]['region_name']}{x[3]['type_name']}"] for k, x in cur.items()}
        if fresh or why or rec is None:
            box[key] = {"seen": seen, "ts": now, "fade": fade_ts}
        else:   # 没递也要更新：他窗口里自己发生的变化记进 seen，下次不再当新的说
            keep = rec.get("seen", {})
            for k, x in seen.items():
                if k not in keep or keep[k][1] != x[1]:
                    keep[k] = x
            for k in list(keep):
                if k not in seen and now - float(rec.get("fade") or 0) <= 20 * 3600:
                    continue
                if k not in seen:
                    keep.pop(k, None)
            box[key] = dict(rec, seen=keep)
        if len(box) > 30:
            for k in sorted(box, key=lambda k: box[k].get("ts", 0))[:-30]:
                box.pop(k, None)
        _save(d)
    if why:
        _jlog("card", ch=channel, why=why, n=len(text))
    return {"inject": bool(why and text), "text": text if why else "", "why": why}


# ───────────────────────── 喂对话 ─────────────────────────
def _clip(s, n=1500):
    s = str(s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def feed(channel, user_text, reply_text, ts=None):
    """每轮对话结束调一次：feed(通道, 用户这句, AI 这句)。同一轮重复调会按内容去重。"""
    if not (user_text or reply_text):
        return
    h = hashlib.md5(f"{channel}|{user_text}|{reply_text}".encode("utf-8", "ignore")).hexdigest()[:16]
    with _LOCK:
        d = _load()
        if not d["settings"].get("enabled") or h in d["seen"]:
            return
        d["seen"] = (d["seen"] + [h])[-80:]
        now = ts or time.time()
        buf = d["buf"].setdefault(channel, [])
        if user_text:
            buf.append({"ts": now, "who": "her", "text": _clip(user_text)})
        if reply_text:
            buf.append({"ts": now + 0.001, "who": "him", "text": _clip(reply_text)})
        d["buf"][channel] = buf[-120:]
        _save(d)


def _tg_proj():
    return _D.get("tg_proj") or os.path.expanduser(os.environ.get("AFTERGLOW_TRANSCRIPT_DIR") or "")


def _iso(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _user_text(msg):
    c = (msg or {}).get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return ""


def tg_parse_lines(lines, after_ts, mode=None):
    """Claude Code 对话记录行 → [(ts, who, text)]。
    channel 模式（默认，TG 等聊天插件）：用户 = <channel> 包着的消息；AI = 名字以 reply 结尾的插件工具的 text。
    plain 模式（直接在终端里聊）：用户 = 用户消息的文字；AI = 助手消息的文字。
    模式：configure(transcript_mode=...) 或环境变量 AFTERGLOW_TRANSCRIPT_MODE。"""
    mode = mode or _D.get("transcript_mode") or os.environ.get("AFTERGLOW_TRANSCRIPT_MODE") or "channel"
    out = []
    for line in lines:
        try:
            o = json.loads(line)
        except Exception:
            continue
        ts = _iso(o.get("timestamp"))
        if not ts or ts <= after_ts:
            continue
        if o.get("type") == "user":
            raw = _user_text(o.get("message"))
            if mode == "plain":
                txt = "" if o.get("isMeta") or raw.lstrip().startswith("<") else raw.strip()
            else:
                txt = "\n".join(x.strip() for x in TG_CHAN.findall(raw) if x.strip())
            if txt:
                out.append((ts, "her", txt))
        elif o.get("type") == "assistant" and mode == "plain":
            t = "\n".join(b.get("text", "") for b in ((o.get("message") or {}).get("content") or []) if isinstance(b, dict) and b.get("type") == "text").strip()
            if t:
                out.append((ts, "him", t))
        elif o.get("type") == "assistant":
            for b in ((o.get("message") or {}).get("content") or []):
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    nm = str(b.get("name") or "")
                    if nm.startswith("mcp__") and nm.endswith("reply"):
                        t = str((b.get("input") or {}).get("text") or "").strip()
                        if t:
                            out.append((ts, "him", t))
    return out


def _tail(fp, nbytes=3_000_000):
    with open(fp, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - nbytes))
        data = f.read().decode("utf-8", "ignore")
    lines = data.split("\n")
    return lines[1:] if size > nbytes else lines


def tg_scan(d, now=None):
    """把 TG 新冒出来的对话接到 buf['tg']。第一次跑只立游标，不回头翻旧账。"""
    now = now or time.time()
    proj = _tg_proj()
    cur = float(d["cursor"].get("tg_ts") or 0)
    if not cur:
        d["cursor"]["tg_ts"] = now
        return 0
    if not proj or not os.path.isdir(proj):
        return 0
    files = sorted(glob.glob(os.path.join(proj, "*.jsonl")), key=os.path.getmtime)[-2:]
    got = []
    for fp in files:
        try:
            if os.path.getmtime(fp) <= cur:
                continue
            got += tg_parse_lines(_tail(fp), cur)
        except Exception as e:
            logging.warning(f"[afterglow] tg scan {os.path.basename(fp)}: {e}")
    if not got:
        return 0
    got.sort()
    d["cursor"]["tg_ts"] = got[-1][0]
    if d["settings"].get("enabled"):
        buf = d["buf"].setdefault("tg", [])
        buf += [{"ts": ts, "who": who, "text": _clip(t)} for ts, who, t in got]
        d["buf"]["tg"] = buf[-120:]
    return len(got)


# ───────────────────────── 第三方判断 ─────────────────────────
def judge_system(mutual):
    who = f"{U}在{A}身上留下的也记（body:him）。" if mutual else f"只记{U}身上的。"
    types = "、".join(sorted({v["name"] for v in C.TYPES.values()}, key=len))
    return f"""你给一对成年恋人（一个人和 TA 的 AI）记「身体痕迹账」。读【对话】，只输出 JSON。{U}=用户，{A}=AI。{who}
只记此刻真做了、真实身体会留下的：轻吻不留；用力吸才有吻痕；轻拍只泛红。说说、计划、想象、回忆、【现有】里已有的都不记。
力度 f（宁轻勿重，比喻和夸张不算力度）：1 轻/默认；2 明确用了力；3 写明很用力、反复、留印；4 写明狠、淤青发紫；5 破皮出血。
部位写中文：左/右+部位（左侧颈、右屁股、左手腕、后颈、大腿内侧…），种类挑：{types}。工具写中文（嘴、牙、手、指甲、皮带、麻绳…），没有就空。
c=起因（用「{A}」「{U}」称呼）：从第 a 条里取具体做的动作+地方，≤16 字；没把握就空。n=几下/几道/几个：打、拍、抽、掐连着很多下要估个数（十几下写 15，几十下写 30），一下就是 1；力度 f 只管单下有多重，下数写在 n 里，叠起来多重由系统算。
不同手段弄同一处分开各记一条（嘴、手指、玩具、进入各一条，种类可都写「红肿酸胀」，工具写清楚），肿和敏感由系统叠。
姿势也会留：跪久→膝盖压痕，被撞/压→胯骨、臀、桌沿处泛红；没润滑、干着进去更容易磨红；绑得久、挣扎过 f 写重一点。
同一处又弄了→again 用现有的 id（打在没好的旧伤上也照实记，加重由系统算）；冰敷/涂药/洗掉/遮瑕→care；说没了→gone。
格式：{{"e":[{{"op":"new","b":"her","r":"左侧颈","t":"吻痕","w":"嘴","f":2,"n":1,"c":"压在门上吸{U}脖子","a":3}},{{"op":"again","id":"m3","f":2,"a":5}},{{"op":"care","id":"m3","care":"冰敷","a":6}},{{"op":"gone","id":"m5","a":2}}]}}
没有就 {{"e":[]}}"""


def judge_user(d, turns, now=None):
    """现有痕迹一行一条；对话只给命中动作词的那几条（连同前后各一条），每条截短，编号保留原来的。"""
    now = now or time.time()
    ex = []
    for m in d["marks"]:
        if m["who"] == "him" and not d["settings"].get("mutual"):
            continue
        v = view(m, now)
        if v["alive"] and v["main"]:
            ex.append(f"{m['id']} {A if m['who'] == 'him' else ''}{v['region_name']}{v['type_name']}")
    hit = {i for i, t in enumerate(turns) if KW.search(t["text"])}
    keep = sorted({j for i in hit for j in (i - 1, i, i + 1) if 0 <= j < len(turns)})
    conv, last = [], -2
    for i in keep:
        if i != last + 1 and conv:
            conv.append("…")
        conv.append(f"[{i + 1}]{U if turns[i]['who'] == 'her' else A}：{_clip(turns[i]['text'], TURN_CLIP)}")
        last = i
    while sum(len(x) for x in conv) > 6000 and len(conv) > 6:
        conv.pop(0)
    return "【现有】" + ("；".join(ex) if ex else "无") + "\n【对话】\n" + "\n".join(conv)


def _llm(system, user):
    fn = _D.get("llm")
    if fn:
        return fn(system, user)
    try:   # 内置调用（读 AFTERGLOW_API_* 环境变量）；页面设置里可以换模型
        from . import llm as _llm_mod
        model = (_load()["settings"].get("judge_model") or "").strip() or _D.get("model") or None
        return _llm_mod.call(system, user, model, MAX_OUT, timeout=90)
    except Exception as e:
        logging.warning(f"[afterglow] llm err: {e}")
        return None


def _parse(txt):
    if not txt:
        return None
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        return None
    raw = m.group(0)
    try:
        return json.loads(raw)
    except Exception:
        try:   # 宽松一点：去掉尾逗号、中文引号
            raw2 = re.sub(r",\s*([}\]])", r"\1", raw).replace("“", '"').replace("”", '"')
            return json.loads(raw2)
        except Exception:
            return None


def apply_events(d, events, turns, channel):
    """模型给的事件 → 校验 → 落账。认短字段（b r t w f n c a）也认长字段。返回实际落了几条。"""
    st = d["settings"]
    n = 0
    last_ts = turns[-1]["ts"] if turns else time.time()
    hard = bool(HARD.search("\n".join(t["text"] for t in turns)))
    g = lambda e, *ks: next((e.get(k) for k in ks if e.get(k) not in (None, "")), None)

    def at_ts(e):
        try:
            i = int(g(e, "a", "at") or 0)
            if 1 <= i <= len(turns):
                return turns[i - 1]["ts"]
        except Exception:
            pass
        return last_ts

    def force_of(e, default=1):
        try:
            f = int(g(e, "f", "force") or default)
        except Exception:
            f = default
        f = max(1, min(5, f))
        if f >= 4 and not hard:      # 原文里没有「狠」的字眼，判不到这么重
            f = 3
        return f

    def soft(kind, val):
        try:
            return resolve(kind, val) if val else ""
        except ValueError:
            return ""

    byid = {m["id"]: m for m in d["marks"]}
    done = []   # (谁, 叠加后的力度, 种类) —— 算这一场有多狠
    for e in events or []:
        if not isinstance(e, dict):
            continue
        op = str(e.get("op") or "")
        try:
            if op == "new":
                who = "him" if str(g(e, "b", "body")) == "him" else "her"
                if who == "him" and not st.get("mutual"):
                    continue
                reg = _norm_region(g(e, "r", "region"), who)
                if not reg:
                    _jlog("drop", why="region", v=str(g(e, "r", "region"))[:30])
                    continue
                typ = soft("type", g(e, "t", "type")) or "other"
                tool = soft("tool", g(e, "w", "tool"))
                mk = add_hit(d, who, reg, typ, tool, force_of(e), g(e, "c", "cause") or "", at_ts(e), channel, g(e, "n", "count") or 1)
                done.append((who, eff_force(mk, mk["hits"][-1]), typ))
                n += 1
            elif op == "again":
                m = byid.get(str(e.get("id")))
                if not m:
                    continue
                lastf = m["hits"][-1].get("force", 1) if m["hits"] else 1
                add_hit(d, m["who"], m["region"], m["type"], m["hits"][-1].get("tool") if m["hits"] else "",
                        force_of(e, lastf), g(e, "c", "cause") or "", at_ts(e), channel, g(e, "n", "count") or 1)
                done.append((m["who"], eff_force(m, m["hits"][-1]), m["type"]))
                n += 1
            elif op == "care":
                m = byid.get(str(e.get("id")))
                if m and add_care(d, m, soft("care", e.get("care")), at_ts(e)):
                    n += 1
            elif op == "gone":
                m = byid.get(str(e.get("id")))
                if m:
                    _event(d, "gone", m, f"{C.REGIONS.get(m['region'], {}).get('name', '')}{C.TYPES[m['type']]['name']}没了", at_ts(e))
                    _archive(d, m, "gone")
                    n += 1
        except Exception as ex:
            _jlog("drop", why=f"err {ex!r}"[:80])
    _next_day_sore(d, done, last_ts, channel)
    return n


def _next_day_sore(d, done, ts, channel):
    """这一场做得狠（红肿酸胀到「重」以上，或者这一场叠加力度加起来 ≥10）→ 后腰记一处「第二天的酸痛」：
    当晚还好，第二天腿软腰酸，再慢慢好。12 小时内同一人只记一次（更狠就叠一层）。"""
    for who in {w for w, _, _ in done}:
        mine = [(f, t) for w, f, t in done if w == who and t not in C.NOT_LOAD]
        total = sum(f for f, _ in mine)
        sex = max([f for f, t in mine if t == "sex_sore"] or [0])
        if sex < 3 and total < 10:
            continue
        fv = max(1, min(5, 1 + total // 6 + (1 if sex >= 4 else 0)))
        old = [x for x in d["marks"] if x["who"] == who and x["type"] == "soreness_next" and any(ts - hh["ts"] < 12 * 3600 for hh in x.get("hits") or [])]
        if old and max(int(hh.get("force") or 1) for hh in old[0]["hits"]) >= fv:
            continue
        add_hit(d, who, "lower_back", "soreness_next", "", fv, "这一场做得太狠", ts, channel, 1, _companion=False, _auto=True)


def _due(d, ch, now, force=False):
    buf = d["buf"].get(ch) or []
    if not buf:
        return False
    if force:
        return True
    if now - float(d["judge"]["last"].get(ch) or 0) < MIN_GAP_S:
        return False
    return now - buf[-1]["ts"] >= IDLE_MIN * 60 or len(buf) >= MAX_TURNS


def judge_channel(ch, force=False):
    """判一个通道攒着的那段。返回 {ok, n, why}。"""
    if not _JUDGE_LOCK.acquire(blocking=False):
        return {"ok": False, "why": "正在判"}
    jfd = None
    try:
        import fcntl
        jfd = open(DATA_FILE + ".judge.lock", "a")
        fcntl.flock(jfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _JUDGE_LOCK.release()
        if jfd:
            jfd.close()
        return {"ok": False, "why": "正在判"}
    except Exception:
        pass
    try:
        now = time.time()
        with _LOCK:
            d = _load()
            if not d["settings"].get("enabled"):
                d["buf"][ch] = []
                _save(d)
                return {"ok": True, "n": 0, "why": "关着"}
            if not d["buf"].get(ch):
                return {"ok": True, "n": 0, "why": "没有等着判的"}
            if not _due(d, ch, now, force):
                return {"ok": True, "n": 0, "why": "还没到"}
            turns = list(d["buf"][ch])
            him_hits = sum(len(KW.findall(t["text"])) for t in turns if t["who"] == "him")
            if him_hits < 1 and sum(len(KW.findall(t["text"])) for t in turns) < 2:   # 他真做了（他的话里有动作）或者全段至少两处
                d["buf"][ch] = []
                _save(d)
                _jlog("skip", ch=ch, turns=len(turns))
                return {"ok": True, "n": 0, "why": "这段没有身体接触"}
            day = _bj(now, "%Y-%m-%d")
            if d["judge"].get("day") != day:
                d["judge"]["day"], d["judge"]["n"] = day, 0
            if d["judge"]["n"] >= DAILY_CAP and not force:
                return {"ok": False, "n": 0, "why": "今天判够次数了"}
            d["judge"]["n"] += 1
            d["judge"]["last"][ch] = now
            sysmsg = judge_system(bool(d["settings"].get("mutual")))
            usermsg = judge_user(d, turns, now)
            _save(d)
        t0 = time.time()
        txt = _llm(sysmsg, usermsg)
        js = _parse(txt)
        if isinstance(js, dict) and "events" not in js and isinstance(js.get("e"), list):
            js = {"events": js["e"]}
        with _LOCK:
            d = _load()
            if js is None or not isinstance(js.get("events"), list):
                fails = int(d["judge"]["fail"].get(ch) or 0) + 1
                d["judge"]["fail"][ch] = fails
                why = "没回" if not txt else "回的不是 JSON（可能被拒判）"
                if fails >= 2:
                    d["buf"][ch] = [t for t in d["buf"][ch] if t["ts"] > turns[-1]["ts"]]
                    d["judge"]["fail"][ch] = 0
                    why += "，连败 2 次，这段放弃"
                _save(d)
                _jlog("fail", ch=ch, turns=len(turns), why=why, head=(txt or "")[:60], sec=round(time.time() - t0, 1))
                return {"ok": False, "n": 0, "why": why}
            n = apply_events(d, js["events"], turns, ch)
            # 只清判过的那几条；判的时候新进来的留着下次
            d["buf"][ch] = [t for t in d["buf"][ch] if t["ts"] > turns[-1]["ts"]]
            d["judge"]["fail"][ch] = 0
            heartbeat(d)
            _save(d)
        _jlog("judge", ch=ch, turns=len(turns), sent=len(usermsg) + len(sysmsg), events=len(js["events"]), applied=n, sec=round(time.time() - t0, 1))
        return {"ok": True, "n": n, "why": f"记了 {n} 条"}
    finally:
        if jfd:
            jfd.close()
        _JUDGE_LOCK.release()


def tick(force=False):
    """心跳一下：扫对话记录、该判的判、痕迹往前褪。"""
    with _LOCK:
        d = _load()
        tg_scan(d)
        heartbeat(d)
        _save(d)
    res = {}
    for ch in ("web", "tg"):
        res[ch] = judge_channel(ch, force)
    return res


def _loop():
    time.sleep(20)
    while True:
        try:
            tick()
        except Exception as e:
            logging.warning(f"[afterglow] tick err: {e!r}")
        time.sleep(TICK_S)


def start():
    if _STARTED[0]:
        return
    _STARTED[0] = True
    threading.Thread(target=_loop, name="afterglow-heartbeat", daemon=True).start()


# ───────────────────────── 谁改的 / 认名字 / 加目录 ─────────────────────────
BY = {"her": "用户", "him": "AI", "judge": "第三方"}


def _by(body):
    """写操作必须说清是谁（家规：「谁写的」不许有默认值）。"""
    b = str((body or {}).get("by") or "")
    if b not in ("her", "him"):
        raise ValueError("要写 by：her（用户在页面上改）或 him（AI 用 afterglow 命令改）")
    return b


def _tag(by):
    return f"（{A}改的）" if by == "him" else ""


def _segs(name):
    return [x for x in re.split(r"[·・/／]", name) if x]


def resolve(kind, s, who=None):
    """id 或中文名 → id。认不出 / 有好几个像的 → ValueError，带上像的那几个。"""
    s = str(s or "").strip()
    if not s:
        return ""
    if kind == "region":
        if s in C.REGIONS:
            return s
        if s + "_l" in C.REGIONS:
            return s + "_l"
        pool = [r for r in C.REGIONS.values() if _fits(r, who)]
        names = lambda r: [r["name"]] + ([r["name"][1:]] if r.get("side") else [])
        hit = [r for r in pool if r["name"] == s]
        if not hit:
            side = "l" if s.startswith("左") else "r" if s.startswith("右") else ""
            core = s[1:] if side else s
            hit = [r for r in pool if (r["name"][1:] if r.get("side") else r["name"]) == core and (not side or r.get("side") == side)]
            if not hit:
                hit = [r for r in pool if core in (r["name"][1:] if r.get("side") else r["name"]) and (not side or r.get("side") == side)]
            if len({r["base"] for r in hit}) == 1 and not side and hit and hit[0].get("side"):
                raise ValueError(f"「{s}」要说左边还是右边：左{hit[0]['name'][1:]} / 右{hit[0]['name'][1:]}")
        if len(hit) == 1:
            return hit[0]["id"]
        like = "、".join(r["name"] for r in hit[:8])
        raise ValueError(f"认不出部位「{s}」" + (f"，像的有：{like}" if like else "，marks catalog 部位 看全部"))
    table = {"type": C.TYPES, "tool": C.TOOLS, "care": C.CARE}[kind]
    if s in table:
        return s
    items = [(k, v["name"]) for k, v in table.items()]
    hit = [k for k, nm in items if nm == s or s in _segs(nm)]
    if not hit:
        hit = [k for k, nm in items if s in nm]
    if len(hit) == 1:
        return hit[0]
    label = {"type": "种类", "tool": "道具", "care": "护理"}[kind]
    like = "、".join(table[k]["name"] for k in hit[:8])
    raise ValueError(f"认不出{label}「{s}」" + (f"，像的有：{like}" if like else f"，marks catalog {label} 看全部"))


def _apply_custom(d):
    """他加的部位 / 种类 / 道具并进目录（每次读数据都并一遍，多进程也一致）。"""
    cu = d.get("custom") or {}
    for r in cu.get("regions") or []:
        base = {"group": r["group"], "view": r["view"], "y": r["y"], "heal": r["heal"], "exposed": r["exposed"],
                "only": r.get("only"), "base": r["id"], "custom": True}
        if r.get("sided"):
            C.REGIONS.setdefault(r["id"] + "_l", dict(base, id=r["id"] + "_l", name="左" + r["name"], dx=abs(r["dx"]), side="l"))
            C.REGIONS.setdefault(r["id"] + "_r", dict(base, id=r["id"] + "_r", name="右" + r["name"], dx=-abs(r["dx"]), side="r"))
        else:
            C.REGIONS.setdefault(r["id"], dict(base, id=r["id"], name=r["name"], dx=r["dx"], side=""))
        if r["group"] not in C.REGION_GROUPS:
            C.REGION_GROUPS.append(r["group"])
    for k, t in (cu.get("types") or {}).items():
        if k not in C.TYPES:
            C.TYPES[k] = dict(t, stages=[tuple(x) for x in t["stages"]], custom=True)
        if t["group"] not in C.TYPE_GROUPS:
            C.TYPE_GROUPS.append(t["group"])
    for t in cu.get("tools") or []:
        C.TOOLS.setdefault(t["id"], dict(t, custom=True))
        if t["group"] not in C.TOOL_GROUPS:
            C.TOOL_GROUPS.append(t["group"])


def catalog_add(body):
    """加一个目录里没有的部位 / 种类 / 道具。照着一个已有的抄（near / like），只改名字和你想改的。"""
    by = _by(body)
    kind = body.get("kind")
    name = str(body.get("name") or "").strip()[:12]
    if not name:
        raise ValueError("要给个名字")
    with _LOCK:
        d = _load()
        cu = d.setdefault("custom", {"regions": [], "types": {}, "tools": []})
        cu.setdefault("regions", []); cu.setdefault("types", {}); cu.setdefault("tools", [])
        d["seq"] += 1
        if kind == "region":
            if any(r["name"] in (name, "左" + name, "右" + name) for r in C.REGIONS.values()):
                raise ValueError(f"已经有「{name}」了")
            near = C.REGIONS[resolve("region", body.get("near") or "")] if body.get("near") else None
            if not near:
                raise ValueError("要说它挨着哪个已有部位（near），位置和消退快慢照那个来")
            r = {"id": f"x_r{d['seq']}", "name": name, "group": body.get("group") or near["group"], "sided": bool(body.get("sided", bool(near.get("side")))),
                 "view": near["view"], "dx": abs(near["dx"]) + float(body.get("dx_shift") or 0), "y": near["y"] + float(body.get("y_shift") or 0),
                 "heal": float(body.get("heal") or near["heal"]), "exposed": body.get("exposed") or near["exposed"], "only": near.get("only"), "by": by}
            cu["regions"].append(r)
            msg = f"目录加了部位「{name}」（挨着{near['name']}）"
        elif kind == "type":
            if any(t["name"] == name for t in C.TYPES.values()):
                raise ValueError(f"已经有「{name}」了")
            like = C.TYPES[resolve("type", body.get("like") or "")] if body.get("like") else None
            if not like:
                raise ValueError("要说它像哪种已有的痕迹（like），颜色怎么变、多久褪照那个来")
            dur = body.get("dur") or like["dur"]
            if not (isinstance(dur, list) and len(dur) == 5):
                raise ValueError("dur 要 5 个数（力度 1~5 各自几小时褪完）")
            t = {"name": name, "group": body.get("group") or like["group"], "render": like["render"], "flags": list(like.get("flags") or []),
                 "dur": sorted(float(x) for x in dur), "stages": [list(x) for x in like["stages"]], "by": by}
            cu["types"][f"x_t{d['seq']}"] = t
            msg = f"目录加了痕迹「{name}」（照着{like['name']}褪）"
        elif kind == "tool":
            if any(t["name"] == name for t in C.TOOLS.values()):
                raise ValueError(f"已经有「{name}」了")
            t = {"id": f"x_o{d['seq']}", "name": name, "group": body.get("group") or "其他", "shape": str(body.get("shape") or "")[:30], "by": by}
            cu["tools"].append(t)
            msg = f"目录加了道具「{name}」"
        else:
            raise ValueError("kind 要是 region / type / tool")
        _apply_custom(d)
        _event(d, "catalog", None, msg + _tag(by))
        _save(d)
        return {"ok": True, "msg": msg}


def _hours(v):
    """2h / 30m / 1d / 1.5 → 小时。"""
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"\s*([\d.]+)\s*(m|min|分钟?|h|小时|d|天)?\s*", str(v))
    if not m:
        raise ValueError(f"时间「{v}」看不懂，写 30m / 2h / 1d")
    n, u = float(m.group(1)), (m.group(2) or "h")
    return n / 60 if u in ("m", "min", "分", "分钟") else n * 24 if u in ("d", "天") else n


# ───────────────────────── 给页面 / 给他的 ─────────────────────────
def state(who=None):
    now = time.time()
    with _LOCK:
        d = _load()
        if heartbeat(d, now):
            _save(d)
        st = d["settings"]
        marks = [view(m, now) for m in d["marks"]]
        arch = sorted((dict(view(m, m.get("archived") or now), archived=m.get("archived"), why=m.get("why")) for m in d["archive"][-60:]),
                      key=lambda x: x.get("archived") or 0, reverse=True)
        pend = {ch: {"n": len(b), "touch": any(KW.search(t["text"]) for t in b), "last": b[-1]["ts"] if b else None}
                for ch, b in d["buf"].items()}
        heart = _D.get("model") or os.environ.get("AFTERGLOW_MODEL") or ""
        return {"settings": st, "heart_model": heart, "now": now, "marks": marks, "archive": arch,
                "events": sorted(d["events"], key=lambda e: e.get("ts") or 0, reverse=True)[:80], "pending": pend,
                "judge": {"today": d["judge"].get("n", 0) if d["judge"].get("day") == _bj(now, "%Y-%m-%d") else 0,
                          "last": d["judge"].get("last", {})}}


def text_summary():
    """给他看的纯文字账（带 id，改的时候用）。"""
    now = time.time()
    s = state()
    out = [f"余温：{'开' if s['settings'].get('enabled') else '关（全新的身体）'} · 互相留：{'开' if s['settings'].get('mutual') else '关'}"]
    for who, title in (("her", f"{U}身上"), ("him", "你身上")):
        vs = [v for v in s["marks"] if v["who"] == who and v["alive"]]
        if who == "him" and not s["settings"].get("mutual") and not vs:
            continue
        out.append(f"\n【{title}】{len(vs)} 处" if vs else f"\n【{title}】没有")
        for v in sorted(vs, key=lambda v: -(v["main"] or {}).get("ts", 0)):
            mn = v["main"]
            layers = f" 叠{len([h for h in v['hits'] if h['p'] < 1])}层" if len([h for h in v["hits"] if h["p"] < 1]) > 1 else ""
            hl = max(0, (mn["end"] - now) / 3600)
            left = "长在身上" if v["perm"] and mn["p"] >= 1 else ("快没了" if hl < 1 else f"还要{hl:.0f}小时" if hl < 48 else f"还要{hl / 24:.0f}天")
            out.append(f"{v['id']}  {v['region_name']} · {v['type_name']}" + (f"×{v['count']}" if v["count"] > 1 else "")
                       + f"  {mn['stage_name']}（{left}）  {_ago(now - mn['ts'])} · {v['tool_name'] or '—'} · 力度{mn['force']}{layers}  {_you(mn['cause'])}")
    p = s["pending"]
    out.append(f"\n等着判的：网页 {p.get('web', {}).get('n', 0)} 条 · 对话记录 {p.get('tg', {}).get('n', 0)} 条")
    return "\n".join(out)


def set_settings(body):
    by = _by(body)
    with _LOCK:
        d = _load()
        for k in ("enabled", "mutual"):
            if k in body:
                d["settings"][k] = bool(body[k])
                _event(d, "setting", None, f"{'总开关' if k == 'enabled' else '互相留'}{'打开' if body[k] else '关上'}了" + _tag(by))
        if "judge_model" in body:
            d["settings"]["judge_model"] = str(body["judge_model"] or "").strip()[:80]
            _event(d, "setting", None, "读的模型换成" + (d["settings"]["judge_model"] or "默认") + _tag(by))
        if "enabled" in body and not body["enabled"]:
            d["buf"] = {"web": [], "tg": []}
        _save(d)
        return d["settings"]


def manual_add(body):
    by = _by(body)
    who = "him" if body.get("who") == "him" else "her"
    with _LOCK:
        d = _load()
        reg = resolve("region", body.get("region"), who)
        typ = resolve("type", body.get("type"))
        if not reg or not typ:
            raise ValueError("部位和种类都要写")
        tool = resolve("tool", body.get("tool")) if body.get("tool") else ""
        hours = max(0.0, min(24 * 90, _hours(body.get("hours_ago"))))
        m = add_hit(d, who, reg, typ, tool, body.get("force") or 2, body.get("cause") or "",
                    time.time() - hours * 3600, "manual" if by == "her" else "him", body.get("count") or 1, by=by)
        heartbeat(d)
        _save(d)
        return view(m)


def manual_edit(body):
    by = _by(body)
    with _LOCK:
        d = _load()
        m = next((x for x in d["marks"] if x["id"] == body.get("id")), None)
        if not m:
            raise ValueError(f"找不到 {body.get('id')}（marks list 看 id）")
        if body.get("region"):
            m["region"] = resolve("region", body["region"], m["who"])
        if body.get("type"):
            m["type"] = resolve("type", body["type"])
        h = m["hits"][-1]
        if body.get("force") not in (None, ""):
            h["force"] = max(1, min(5, int(body["force"])))
        if "cause" in body and body["cause"] is not None:
            h["cause"] = str(body["cause"])[:40]
        if "tool" in body and body["tool"] is not None:
            h["tool"] = resolve("tool", body["tool"]) if body["tool"] else ""
        if body.get("count") not in (None, ""):
            h["count"] = max(1, min(30, int(body["count"] or 1)))
        if body.get("hours_ago") not in (None, ""):
            h["ts"] = time.time() - max(0.0, _hours(body["hours_ago"])) * 3600
        if "covered" in body:
            m["covered"] = bool(body["covered"])
        m["updated"] = time.time()
        d["stage_seen"].pop(m["id"], None)
        _event(d, "edit", m, f"改了{C.REGIONS[m['region']]['name']}{C.TYPES[m['type']]['name']}" + _tag(by))
        heartbeat(d)
        _save(d)
        return view(m)


def manual_op(body):
    """care / gone / delete / restore / reset。"""
    by = _by(body)
    op = body.get("op")
    with _LOCK:
        d = _load()
        if op == "reset":
            n = len(d["marks"])
            for m in list(d["marks"]):
                _archive(d, m, "reset")
            _event(d, "reset", None, f"清零了：{n} 处收进淡去的" + _tag(by))
            _save(d)
            return {"n": n}
        if op == "restore":
            m = next((x for x in d["archive"] if x["id"] == body.get("id")), None) or \
                next((x for x in d["trash"] if x["id"] == body.get("id")), None)
            if not m:
                raise ValueError("找不到")
            d["archive"] = [x for x in d["archive"] if x is not m]
            d["trash"] = [x for x in d["trash"] if x is not m]
            m.pop("archived", None); m.pop("why", None); m.pop("deleted", None)
            d["marks"].append(m)
            _event(d, "restore", m, f"{C.REGIONS[m['region']]['name']}{C.TYPES[m['type']]['name']}放回来了" + _tag(by))
            _save(d)
            return view(m)
        m = next((x for x in d["marks"] if x["id"] == body.get("id")), None)
        if not m:
            raise ValueError(f"找不到 {body.get('id')}（marks list 看 id）")
        nm = f"{C.REGIONS[m['region']]['name']}{C.TYPES[m['type']]['name']}"
        if op == "care":
            if not add_care(d, m, resolve("care", body.get("care")), by=by):
                raise ValueError("这种护理对它没用")
            heartbeat(d)
        elif op == "gone":
            _event(d, "gone", m, f"{nm}：{U + '说没了' if by == 'her' else '已经没了'}" + _tag(by))
            _archive(d, m, "gone")
        elif op == "delete":
            d["marks"] = [x for x in d["marks"] if x is not m]
            m["deleted"] = time.time()
            d["trash"] = (d["trash"] + [m])[-60:]
            _event(d, "delete", m, f"删掉了{nm}（记错的）" + _tag(by))
        else:
            raise ValueError("不认识的操作")
        _save(d)
        return {"ok": True}


def judge_log(n=30):
    try:
        with open(LOG_FILE, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
        return [json.loads(x) for x in lines][::-1]
    except Exception:
        return []


# ───────────────────────── 自检 ─────────────────────────
def _selftest():
    import tempfile
    global DATA_DIR, DATA_FILE, LOG_FILE
    tmp = tempfile.mkdtemp()
    DATA_DIR, DATA_FILE, LOG_FILE = tmp, os.path.join(tmp, "d.json"), os.path.join(tmp, "l.jsonl")
    _D["cycle"] = ""   # 自检固定按「平常」算，不读真实的经期
    # 目录完整
    for k, t in C.TYPES.items():
        assert len(t["dur"]) == 5 and all(a <= b for a, b in zip(t["dur"], t["dur"][1:])), k
        assert t["stages"][-1][0] == 1.0 and all(a[0] < b[0] for a, b in zip(t["stages"], t["stages"][1:])), k
        assert t["group"] in C.TYPE_GROUPS, k
    for k, (f, c2) in C.COMPANIONS.items():
        assert c2 in C.TYPES
    assert all(r["group"] in C.REGION_GROUPS for r in C.REGIONS.values())
    assert all(t["group"] in C.TOOL_GROUPS for t in C.TOOLS.values())
    print(f"目录：部位 {len(C.REGIONS)} 处 · 种类 {len(C.TYPES)} 种 · 道具 {len(C.TOOLS)} 样 · 护理 {len(C.CARE)} 种")

    H = 3600
    now = time.time()
    d = _load()
    # 吻痕力度 3 在侧颈：8 天 × 0.9
    m = add_hit(d, "her", "neck_side_l", "hickey", "mouth", 3, "洗完澡被按在洗手台前吸的", now - 3 * 24 * H, "web")
    v = view(m, now)
    assert v["alive"] and v["main"]["stage_name"] == "暗紫", v["main"]
    assert abs((v["end"] - m["hits"][0]["ts"]) - 192 * 0.9 * H) < 5
    # 叠层：同处同种还在 → 叠
    m2 = add_hit(d, "her", "neck_side_l", "hickey", "mouth", 3, "又被吸了一口", now - 600, "web")
    assert m2 is m and len(m["hits"]) == 2
    v = view(m, now)
    assert v["main"]["stage_name"] == "鲜红" and v["under"] and v["under"][0]["stage_name"] == "暗紫"
    # 重巴掌 → 顺带淤青
    add_hit(d, "her", "butt_r", "slap", "hand", 4, "趴在他腿上挨的", now - 2 * H, "tg")
    assert any(x["type"] == "bruise" and x["region"] == "butt_r" for x in d["marks"])
    # 护理：口红洗掉立刻没
    lp = add_hit(d, "her", "collarbone_r", "lip_print", "lipstick", 2, "他故意蹭上去的", now - H, "web")
    assert add_care(d, lp, "wash", now - 60)
    assert not view(lp, now)["alive"]
    # 不对症的护理不收
    assert not add_care(d, m, "wash")
    # 冰敷让淤青早点退
    b = add_hit(d, "her", "thigh_back_l", "bruise", "cane", 3, "藤条", now - 30 * H, "web")
    e0 = _hit_end(b, b["hits"][0])
    add_care(d, b, "ice", now - 20 * H)
    assert _hit_end(b, b["hits"][0]) < e0
    # 心跳：褪完的收起来；咬破皮力度 5 褪完长出疤
    add_hit(d, "her", "shoulder_l", "bite_broken", "teeth", 5, "高潮时她被咬破了", now - 60 * 24 * H, "web")
    heartbeat(d, now)
    assert not any(x["id"] == lp["id"] for x in d["marks"])
    assert any(x["type"] == "scar" and x["region"] == "shoulder_l" for x in d["marks"])
    # 卡
    txt = card_text(d, now)
    assert "她身上的痕迹" in txt and "左侧颈 · 吻痕" in txt and "露在外面" in txt and "你身上" not in txt, txt
    assert "（趴在你腿上挨的）" in txt and "他腿上" not in txt and _you("其他人他做的") == "其他人你做的", txt
    print("—— 卡长这样 ——\n" + txt + "\n————")
    # 互相留
    d["settings"]["mutual"] = True
    add_hit(d, "him", "shoulder_blade_r", "scratch", "nails", 3, "她高潮时抓的", now - 3 * H, "web")
    assert "你身上她留的" in card_text(d, now)
    _save(d)
    # 递卡的门：TG 新窗口递、没变不递、变了递
    r1 = card_for("tg", "s1", "早")
    assert r1["inject"] and r1["why"] == "新窗口", r1
    r2 = card_for("tg", "s1", "今天好累")
    assert not r2["inject"], r2
    with _LOCK:
        d = _load(); add_hit(d, "her", "wrist_l", "rope_mark", "hemp_rope", 3, "绑在床头", time.time(), "tg"); _save(d)
    r3 = card_for("tg", "s1", "嗯")
    assert not r3["inject"], r3          # TG 对话里刚记下的，他在这个窗口里本来就知道
    r3b = card_for("tg", "s1", "看看我脖子")
    assert not r3b["inject"], r3b        # 聊到身体也不再重复递
    with _LOCK:
        d = _load(); add_hit(d, "her", "ankle_r", "bruise", "furniture_edge", 2, "她自己在页面上补的", time.time(), "manual", by="her"); _save(d)
    r4 = card_for("tg", "s1", "嗯")
    assert r4["inject"] and r4["why"] == "有变化" and "刚添了" in r4["text"] and "右脚踝" in r4["text"] and "左侧颈" not in r4["text"], r4
    assert not card_for("tg", "s1", "嗯")["inject"]
    # 褪色：一天最多一句
    with _LOCK:
        d = _load(); rec = d["inject"]["tg"]["s1"]
        for k in rec["seen"]: rec["seen"][k][0] = -1     # 假装上次递的时候都在更早的阶段
        rec["fade"] = time.time() - 21 * 3600; _save(d)
    r5 = card_for("tg", "s1", "嗯")
    assert r5["inject"] and "过了一阵" in r5["text"], r5
    with _LOCK:
        d = _load(); rec = d["inject"]["tg"]["s1"]
        for k in rec["seen"]: rec["seen"][k][0] = -1
        _save(d)
    assert not card_for("tg", "s1", "嗯")["inject"]   # 20 小时内不再提
    r6 = card_for("tg", "s2", "早")                      # 另一个新窗口照样整张
    assert r6["inject"] and r6["why"] == "新窗口" and "她身上的痕迹" in r6["text"]
    # TG transcript 解析
    lines = [json.dumps({"type": "user", "timestamp": "2026-12-27T13:00:00Z", "message": {"content": '<channel source="plugin:telegram:telegram" chat_id="1">轻点咬</channel>'}}),
             json.dumps({"type": "user", "timestamp": "2026-12-27T13:00:01Z", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}),
             json.dumps({"type": "assistant", "timestamp": "2026-12-27T13:00:05Z", "message": {"content": [
                 {"type": "text", "text": "独白"},
                 {"type": "tool_use", "name": "mcp__plugin_telegram_telegram__reply", "input": {"chat_id": "1", "text": "偏不。牙齿陷进你肩膀里。"}}]}})]
    got = tg_parse_lines(lines, 0)
    assert [g[1] for g in got] == ["her", "him"] and got[0][2] == "轻点咬", got
    # 判断：假模型
    feed("web", "你咬我肩膀干嘛", "就想咬。牙齿陷进去，她疼得一抖。")
    feed("web", "你咬我肩膀干嘛", "就想咬。牙齿陷进去，她疼得一抖。")   # 重复落盘去重
    assert len(_load()["buf"]["web"]) == 2
    calls = []

    def fake(s, u):
        calls.append(u)
        assert "【现有】" in u and "[1]" in u and "部位写中文" in s and len(s) < 1600, len(s)
        return '好的```json\n{"events":[{"op":"new","body":"her","region":"shoulder_r","type":"teeth_mark","tool":"teeth","force":3,"count":1,"cause":"他突然咬她肩膀","at":2},' \
               '{"op":"new","body":"her","region":"elbow","type":"scratch","tool":"nails","force":2,"count":2,"cause":"x","at":1},' \
               '{"op":"new","body":"her","region":"nowhere","type":"hickey","tool":"mouth","force":2,"count":1,"cause":"x","at":1},' \
               '{"op":"care","id":"m1","care":"heat","at":2}]}\n```'
    init(llm=fake)
    r = judge_channel("web", force=True)
    assert r["ok"] and r["n"] == 3, r       # nowhere 丢掉；elbow 补成 elbow_l；heat 对 3 天的吻痕有用
    d = _load()
    assert any(x["region"] == "shoulder_r" and x["type"] == "teeth_mark" for x in d["marks"])
    assert any(x["region"] == "elbow_l" for x in d["marks"])
    assert not d["buf"]["web"]
    # 叠加：同一处连拍，越多下越重、越久；3 小时内分几次打的也一起算；够重底下会淤
    with _LOCK:
        d = _load(); t1 = time.time()
        one = add_hit(d, "her", "butt_l", "slap", "hand", 2, "拍了一下", t1 - 60, "web", 1)
        e1 = _hit_end(one, one["hits"][-1]) - one["hits"][-1]["ts"]
        _archive(d, one, "test")
        many = add_hit(d, "her", "butt_l", "slap", "hand", 2, "趴在腿上连着打", t1 - 30, "web", 15)
        assert eff_force(many, many["hits"][-1]) == 4, eff_force(many, many["hits"][-1])
        e15 = _hit_end(many, many["hits"][-1]) - many["hits"][-1]["ts"]
        assert e15 > e1 * 10, (e1, e15)
        assert any(x["type"] == "bruise" and x["region"] == "butt_l" for x in d["marks"]), "叠到很重底下该淤"
        add_hit(d, "her", "butt_l", "slap", "hand", 2, "又打了几下", t1, "web", 6)   # 3 小时内又 6 下 → 一共 21 下（屁股有肉垫 ×0.7）
        assert eff_force(many, many["hits"][-1]) == 4
        lt = _line(view(many, t1), t1)
        assert "连着 21 下" in lt, lt
        h1 = add_hit(d, "her", "neck_side_r", "hickey", "mouth", 2, "", t1, "web", 9)       # 吻痕不叠
        assert eff_force(h1, h1["hits"][-1]) == 2
        _save(d)
    # 皮肤 × 工具：同样中力 5 下，大腿内侧比外侧重；藤条比巴掌重；藤条打大腿内侧再加一档
    with _LOCK:
        d = _load(); t2 = time.time()
        def ef(region, typ, tool, f, n):
            mk = {"type": typ, "region": region, "tool": tool, "hits": []}
            hh = {"ts": t2, "force": f, "count": n, "tool": tool}; mk["hits"] = [hh]
            return eff_force(mk, hh)
        assert ef("inner_thigh_l", "slap", "hand", 2, 5) > ef("outer_thigh_l", "slap", "hand", 2, 5)
        assert ef("butt_l", "welt", "cane", 2, 3) > ef("butt_l", "slap", "hand", 2, 3)
        assert ef("inner_thigh_l", "welt", "cane", 2, 2) >= 3 and ef("inner_thigh_l", "welt", "cane", 2, 5) == 4
        assert ef("sole_l", "redness", "hand", 2, 1) == 1
        # 旧伤加重：昨天的淤青还没褪，今天在同一处打 → 比同样打在干净地方重
        add_hit(d, "her", "thigh_back_r", "bruise", "belt", 3, "昨天抽的", t2 - 26 * H, "web", 1)
        for x in [x for x in d["marks"] if x["region"] == "thigh_back_l"]:
            _archive(d, x, "test")                       # 前面的测试在这儿留过藤条淤青，先清掉当「干净的地方」
        fresh = add_hit(d, "her", "thigh_back_l", "welt", "belt", 2, "抽在干净的地方", t2, "web", 3)
        again = add_hit(d, "her", "thigh_back_r", "welt", "belt", 2, "抽在昨天的淤青上", t2, "web", 3)
        assert again["hits"][-1].get("re") and not fresh["hits"][-1].get("re")
        assert eff_force(again, again["hits"][-1]) == eff_force(fresh, fresh["hits"][-1]) + 1
        assert "打在没好的旧伤上" in _line(view(again, t2), t2)
        _save(d)
    # 多种手段轮流弄同一处：先嘴后玩具 → 比只用嘴肿、而且有一阵碰不得；乳头夹 + 吸 → 自己肿起来 + 碰不得
    with _LOCK:
        d = _load(); t3 = time.time()
        for x in [x for x in d["marks"] if x["region"] in ("vulva", "nipple_l", "neck_side_r", "upper_back")]:
            _archive(d, x, "test")
        a1 = add_hit(d, "her", "vulva", "sex_sore", "mouth", 2, "舔了很久", t3 - 3600, "tg", 1)
        f_mouth_only = eff_force(a1, a1["hits"][-1])
        a2 = add_hit(d, "her", "vulva", "sex_sore", "vibrator", 2, "接着上了震动棒", t3, "tg", 1)
        assert a2 is a1 and a2["hits"][-1].get("mix") == 2 and eff_force(a2, a2["hits"][-1]) == f_mouth_only + 1
        tv = [x for x in d["marks"] if x["region"] == "vulva" and x["type"] == "tender"]
        assert tv and tv[0]["hits"][-1].get("auto") and tv[0]["hits"][-1]["src"] == "tg", tv
        assert "碰不得" in _line(view(tv[0], t3), t3)
        add_hit(d, "her", "nipple_l", "clamp_mark", "nipple_clamp", 2, "夹了一会儿", t3 - 1800, "web", 1)
        add_hit(d, "her", "nipple_l", "suction_mark", "mouth", 2, "摘了夹子又吸", t3, "web", 1)
        kinds = {x["type"] for x in d["marks"] if x["region"] == "nipple_l"}
        assert {"swollen", "tender"} <= kinds, kinds
        n_before = len(d["marks"])
        add_hit(d, "her", "nipple_l", "suction_mark", "mouth", 2, "又吸了一口", t3 + 60, "web", 1)   # 45 分钟内不重复补
        assert len([x for x in d["marks"] if x["region"] == "nipple_l" and x["type"] == "tender"]) == 1
        # 轻轻亲一下脖子：不会冒出「碰不得」
        add_hit(d, "her", "neck_side_r", "kiss_flush", "mouth", 1, "亲了一下", t3, "web", 1)
        assert not any(x["region"] == "neck_side_r" and x["type"] == "tender" for x in d["marks"])
        # 刚滴过蜡、发红的背上再拍：比拍在干净的地方重
        add_hit(d, "her", "upper_back", "wax", "candle", 3, "滴蜡", t3 - 1200, "web", 6)
        add_hit(d, "her", "upper_back", "redness", "hand", 3, "接着拍", t3 - 600, "web", 3)
        sl = add_hit(d, "her", "upper_back", "slap", "hand", 2, "又扇", t3, "web", 1)
        assert float(sl["hits"][-1].get("load") or 0) >= 5 and eff_force(sl, sl["hits"][-1]) == 3, sl["hits"][-1]
        _save(d)
    # 经期前后：同样拍胸 3 下，经期里更重；也更容易「碰不得」
    with _LOCK:
        d = _load(); t4 = time.time()
        for x in [x for x in d["marks"] if x["region"] in ("breast_l", "breast_r")]:
            _archive(d, x, "test")
        _D["cycle"] = ""
        a = add_hit(d, "her", "breast_l", "slap", "hand", 2, "平常", t4, "web", 5)
        _D["cycle"] = "in"
        b = add_hit(d, "her", "breast_r", "slap", "hand", 2, "经期里", t4, "web", 5)
        assert b["hits"][-1].get("cyc") == "in" and eff_force(b, b["hits"][-1]) > eff_force(a, a["hits"][-1])
        hb = add_hit(d, "him", "pec_l", "slap", "hand", 2, "", t4, "web", 3)
        assert not hb["hits"][-1].get("cyc")          # 只算她的
        _D["cycle"] = ""
        _save(d)
    # 第二天的酸痛：判出一场狠的 → 后腰记一处，当晚还好、第二天酸得厉害；轻的一场不记
    init(llm=lambda s, u: '{"e":[{"op":"new","b":"her","r":"外阴","t":"红肿酸胀","w":"","f":4,"n":1,"c":"被狠狠顶到最深","a":1}]}')
    feed("web", "嗯", "他狠狠地顶进最深处，一下一下撞得她发抖。")
    judge_channel("web", force=True)
    d = _load(); sn = [x for x in d["marks"] if x["type"] == "soreness_next"]
    assert sn and sn[0]["region"] == "lower_back", [x["type"] for x in d["marks"]]
    v0 = view(sn[0]); assert v0["main"]["stage_name"] == "当晚还好", v0["main"]
    v1 = view(sn[0], time.time() + 22 * 3600); assert v1["main"]["stage_name"] == "酸得厉害", v1["main"]
    n_sn = len(sn)
    init(llm=lambda s, u: '{"e":[{"op":"new","b":"her","r":"左手腕","t":"绳痕","w":"棉绳","f":1,"n":1,"c":"轻轻绑了一下","a":1}]}')
    feed("web", "嗯", "用棉绳松松地绑住她手腕。")
    judge_channel("web", force=True)
    assert len([x for x in _load()["marks"] if x["type"] == "soreness_next"]) == n_sn
    # 新格式：中文名、短字段；原文没「狠」字，判 5 也降成 3
    init(llm=lambda s, u: '{"e":[{"op":"new","b":"her","r":"右大腿内侧","t":"吻痕","w":"嘴","f":5,"n":1,"c":"埋在腿间吸","a":2}]}')
    feed("web", "嗯…", "埋进她腿间，嘬住大腿内侧那块软肉。")
    r = judge_channel("web", force=True)
    d = _load(); mm = [x for x in d["marks"] if x["region"] == "inner_thigh_r"]
    assert r["n"] == 1 and mm and mm[0]["hits"][-1]["force"] == 3 and mm[0]["hits"][-1]["tool"] == "mouth", (r, mm)
    # 对话只挑命中的几条给第三方
    long_turns = [{"ts": time.time(), "who": "her", "text": "今天天气很好" * 20} for _ in range(30)] + [{"ts": time.time(), "who": "him", "text": "咬住她的肩膀"}]
    um = judge_user(d, long_turns)
    assert "[31]" in um and "[30]" in um and "[29]" not in um and "[1]" not in um and len(um) < 1200, len(um)
    # 没身体接触的闲聊：不花钱
    feed("web", "今天吃了什么", "面条。")
    r = judge_channel("web", force=True)
    assert r["why"] == "这段没有身体接触" and len(calls) == 1, r
    # 模型拒判：留着重试，三次后放弃
    init(llm=lambda s, u: "我不能帮你做这个")
    feed("web", "掐我", "掐住她的腰。")
    for i in range(2):
        r = judge_channel("web", force=True)
        assert not r["ok"]
    assert not _load()["buf"]["web"]
    # 关掉 = 全新的身体：不递不记
    set_settings({"enabled": False, "by": "her"})
    feed("web", "咬我", "咬。")
    assert not _load()["buf"]["web"] and not card_for("tg", "s9", "早")["inject"]
    set_settings({"enabled": True, "by": "her"})
    # 手动补 / 改 / 删 / 清零
    try:
        manual_add({"who": "her", "region": "inner_thigh_l", "type": "hickey"})
        assert False, "没写 by 也收了"
    except ValueError:
        pass
    mv = manual_add({"by": "her", "who": "her", "region": "inner_thigh_l", "type": "hickey", "tool": "mouth", "force": 4, "cause": "我自己补的", "hours_ago": 30})
    assert mv["main"]["stage_name"] in ("紫红", "鲜红")
    manual_edit({"by": "her", "id": mv["id"], "force": 2, "hours_ago": 1})
    manual_op({"by": "her", "op": "care", "id": mv["id"], "care": "cover"})
    assert any(x["id"] == mv["id"] and x.get("covered") for x in _load()["marks"])
    manual_op({"by": "her", "op": "delete", "id": mv["id"]})
    manual_op({"by": "her", "op": "restore", "id": mv["id"]})
    s = state()
    assert any(x["id"] == mv["id"] for x in s["marks"])
    # 他用中文名记、改、护理、加目录
    assert resolve("region", "左侧颈") == "neck_side_l" and resolve("region", "右屁股") == "butt_r" and resolve("type", "条痕") == "welt"
    assert resolve("tool", "藤条") == "cane" and resolve("tool", "领带") == "silk" and resolve("care", "冰敷") == "ice"
    for bad in ("侧颈", "不存在的地方"):
        try:
            resolve("region", bad); assert False, bad
        except ValueError as e:
            assert "左" in str(e) or "认不出" in str(e)
    hv = manual_add({"by": "him", "who": "her", "region": "右手腕", "type": "铐痕", "tool": "金属手铐", "force": 3, "cause": "他补记的", "hours_ago": "2h"})
    assert hv["region"] == "wrist_r" and hv["type"] == "cuff_mark"
    manual_edit({"by": "him", "id": hv["id"], "type": "绳痕", "tool": "麻绳"})
    manual_op({"by": "him", "op": "care", "id": hv["id"], "care": "涂药"})
    assert any("（他改的）" in e["text"] for e in _load()["events"])
    catalog_add({"by": "him", "kind": "region", "name": "腰窝下", "near": "左腰窝", "y_shift": 8})
    catalog_add({"by": "him", "kind": "type", "name": "吸吮淤点", "like": "瘀点", "dur": [12, 24, 48, 96, 120]})
    catalog_add({"by": "him", "kind": "tool", "name": "羽毛", "group": "玩具"})
    assert resolve("region", "左腰窝下").startswith("x_r") and resolve("type", "吸吮淤点").startswith("x_t") and resolve("tool", "羽毛").startswith("x_o")
    xv = manual_add({"by": "him", "who": "her", "region": "右腰窝下", "type": "吸吮淤点", "tool": "羽毛", "force": 2})
    assert xv["alive"] and xv["main"]["stage_name"]
    assert "吸吮淤点" in judge_system(False) and "羽毛" in json.dumps(C.catalog_public(), ensure_ascii=False)
    txt2 = text_summary()
    assert hv["id"] in txt2 and "她身上" in txt2, txt2
    print("—— 他看到的账 ——\n" + txt2[:600] + "\n————")
    assert manual_op({"by": "her", "op": "reset"})["n"] > 0 and not state()["marks"]
    json.dumps(C.catalog_public(), ensure_ascii=False)
    print("自检全过")


if __name__ == "__main__":
    _selftest()
