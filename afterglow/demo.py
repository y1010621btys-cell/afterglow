# -*- coding: utf-8 -*-
"""演示数据：python -m afterglow.server --demo 时灌进一个临时目录，看看页面长什么样。"""
import time

from . import core as M


def fake_llm(system, user):
    return '{"e":[{"op":"new","b":"her","r":"左手腕","t":"绳痕","w":"棉绳","f":2,"n":1,"c":"绑在床头挣了很久","a":1}]}'


def seed():
    H, now = 3600, time.time()
    d = M._load()
    if d["marks"]:
        return
    d["settings"]["mutual"] = True
    d["cursor"]["tg_ts"] = now
    a = lambda *x, **k: M.add_hit(d, *x, **k)
    a("her", "neck_side_l", "hickey", "mouth", 3, "洗完澡被按在洗手台前吸的", now - 3 * 24 * H, "tg")
    a("her", "neck_side_l", "hickey", "mouth", 3, "早上出门前又被补了一口", now - 40 * 60, "tg")
    a("her", "collarbone_r", "hickey", "mouth", 2, "沙发上看电影时", now - 26 * H, "web")
    a("her", "inner_thigh_l", "hickey", "mouth", 4, "埋在腿间不肯起来", now - 5 * 24 * H, "tg")
    a("her", "butt_r", "slap", "hand", 3, "趴在他腿上数着挨的", now - 2 * H, "tg", count=6)
    a("her", "thigh_back_r", "welt", "belt", 3, "皮带对折抽的", now - 2 * 24 * H, "web", count=3)
    a("her", "wrist_l", "rope_mark", "cotton_rope", 2, "绑在床头", now - 5 * H, "tg")
    a("her", "wrist_r", "rope_mark", "cotton_rope", 2, "绑在床头", now - 5 * H, "tg")
    a("her", "shoulder_l", "bite_bruise", "teeth", 3, "被咬住肩膀不松口", now - 2 * 24 * H, "tg")
    a("her", "waist_side_r", "fingerprint", "fingers", 3, "被掐着腰往下按", now - 30 * H, "web", count=4)
    a("her", "knee_l", "pressure_mark", "floor", 2, "在地板上跪了很久", now - 3 * H, "web")
    a("her", "knee_r", "pressure_mark", "floor", 2, "在地板上跪了很久", now - 3 * H, "web")
    a("her", "lips", "lip_swollen", "mouth", 3, "接吻接到嘴唇发麻", now - 1.5 * H, "web")
    a("her", "chin", "teeth_mark", "teeth", 1, "被轻轻咬了下巴", now - 20 * 60, "web")
    a("her", "ear_l", "piercing", "piercing_needle", 2, "一起去打的耳骨钉", now - 20 * 24 * H, "web")
    a("her", "shoulder_blade_l", "scratch", "nails", 2, "从后面抱着时指甲刮的", now - 12 * H, "tg", count=3)
    a("him", "shoulder_blade_r", "scratch", "nails", 3, "她抓的", now - 10 * H, "tg", count=4)
    a("him", "neck_side_r", "hickey", "mouth", 3, "她报复吸的", now - 2 * 24 * H, "web")
    lp = a("her", "cheek_r", "lip_print", "lipstick", 2, "故意蹭上去的口红", now - 30 * H, "web")
    M.add_care(d, lp, "wash", now - 28 * H)
    m = a("her", "hip_l", "bruise", "furniture_edge", 3, "被按在桌沿上撞的", now - 9 * 24 * H, "web")
    M.add_care(d, m, "heat", now - 6 * 24 * H)
    M.heartbeat(d, now)
    M._save(d)
