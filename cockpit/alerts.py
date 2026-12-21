"""alerts.py — 條件通知：判斷、上膛、只觸發一次／不限次、停損停利提醒、發大字／聲音／Telegram／Discord"""
from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Any, Dict, List, Optional

import notify
from core import BASE, CFG, LOCK, STATE, save_settings

log = logging.getLogger("alert")
TYPE_LABEL = {"price_up": "到價（漲到）", "price_down": "到價（跌到）", "pct_up": "漲幅", "pct_down": "跌幅",
              "volume": "爆量", "new_high": "創新高", "ma_up": "站上均線", "ma_down": "跌破均線"}
SOUNDS = {"attention": "注意", "cash": "收銀機", "dingdong": "叮咚", "speak": "唸出文字", "none": "不出聲"}
ALERT_LOG: List[Dict[str, Any]] = []
QUIET = [False]                     # 模擬模式自動示範中
RECENT: Dict[tuple, float] = {}
NEXT_ID = [1]
ARMED: Dict[str, bool] = {}


def fmt(x: Any, nd: int = 2) -> str:
    if x is None:
        return "—"
    if nd == 0 or float(x).is_integer():
        return "{:,.0f}".format(x)
    return "{:,.{}f}".format(x, nd).rstrip("0").rstrip(".")


def describe(a: dict) -> str:
    t, v = a.get("type"), a.get("value")
    return {"price_up": "漲到 %s 以上" % v, "price_down": "跌到 %s 以下" % v, "pct_up": "漲幅超過 %s%%" % v,
            "pct_down": "跌幅超過 %s%%" % v, "volume": "成交量超過 5 日均量 %s 倍" % v,
            "new_high": "突破近 %s 日最高價" % v, "ma_up": "站上 %s 日均線" % int(v or 0),
            "ma_down": "跌破 %s 日均線" % int(v or 0)}.get(t, "?")


def ma_now(code: str, n: int, last: float) -> Optional[float]:
    """今天的 N 日均線：前 N-1 天收盤＋現在成交價（盤中會跟著動）。"""
    closes = BASE.get(code, {}).get("closes") or []
    if n < 2 or len(closes) < n - 1:
        return None
    return (sum(closes[-(n - 1):]) + last) / n


def check(a: dict, q: dict) -> Optional[str]:
    last, t, v = q.get("last"), a.get("type"), float(a.get("value") or 0)
    if not last:
        return None
    if t == "price_up" and v and last >= v:
        return "成交 %s，已漲到 %s 以上" % (fmt(last), fmt(v))
    if t == "price_down" and v and last <= v:
        return "成交 %s，已跌到 %s 以下" % (fmt(last), fmt(v))
    if t == "pct_up" and q.get("pct") is not None and q["pct"] >= v:
        return "漲幅 %+.2f%%（成交 %s）" % (q["pct"], fmt(last))
    if t == "pct_down" and q.get("pct") is not None and q["pct"] <= -v:
        return "跌幅 %+.2f%%（成交 %s）" % (q["pct"], fmt(last))
    base = BASE.get(q["code"], {})
    if t == "volume" and base.get("avg5") and q.get("vol") and q["vol"] >= base["avg5"] * v:
        return "成交量 %s，超過 5 日均量（%s）%s 倍" % (fmt(q["vol"], 0), fmt(base["avg5"], 0), fmt(v))
    if t in ("ma_up", "ma_down"):
        ma = ma_now(q["code"], int(v), last)
        if ma is None:
            return None
        if t == "ma_up" and last > ma:
            return "成交 %s，站上 %d 日均線（%s）" % (fmt(last), int(v), fmt(ma))
        if t == "ma_down" and last < ma:
            return "成交 %s，跌破 %d 日均線（%s）" % (fmt(last), int(v), fmt(ma))
        return None
    if t == "new_high":
        hi = (base.get("highs") or {}).get(int(v)) or (base.get("highs") or {}).get(str(int(v)))
        if hi and last > hi:
            return "成交 %s，突破近 %d 日最高價 %s" % (fmt(last), int(v), fmt(hi))
    return None


def fire(label: str, title: str, detail: str, sound: str = "attention", big: bool = True,
         tg: bool = False, dc: bool = False, test: bool = False, code: str = "") -> None:
    now = dt.datetime.now()
    if QUIET[0] and not test:
        tg = dc = False                       # 模擬模式自動示範：不傳 Telegram／Discord
        key = (code or title.strip().split(" ")[0], label.replace("（模擬示範）", ""))
        if time.time() - RECENT.get(key, 0) < 8:
            return
        RECENT[key] = time.time()
    ev = {"id": NEXT_ID[0], "ts": now.strftime("%H:%M:%S"), "label": label, "title": title.strip(),
          "detail": detail, "sound": sound, "big": big, "tg": tg, "dc": dc, "test": test, "sent": {},
          "code": code or title.strip().split(" ")[0]}
    NEXT_ID[0] += 1
    with LOCK:
        ALERT_LOG.append(ev)
        del ALERT_LOG[:-200]
    log.info("通知 #%d %s %s %s", ev["id"], label, title, detail)
    if tg or dc:
        text = "【%s】%s\n%s\n%s%s" % (label, ev["title"], detail, ev["ts"], "（測試）" if test else "")

        def done(res, ev=ev):
            with LOCK:
                ev["sent"] = res
        notify.send_async(text, tg, dc, done)


def fire_rule(a: dict, q: dict, detail: str, test: bool = False) -> None:
    fire(TYPE_LABEL.get(a.get("type"), "通知"), "%s %s" % (q.get("code", a.get("code")), q.get("name") or ""),
         detail, a.get("sound", "attention"), bool(a.get("big", True)), bool(a.get("tg")), bool(a.get("dc")), test,
         str(a.get("code", "")))


def _armed(key: str, hit: bool) -> bool:
    """剛開始時條件已成立的先不叫；條件從不成立變成成立才叫。回傳要不要叫。"""
    armed = ARMED.get(key)
    if armed is None:
        ARMED[key] = not hit
        return False
    if hit and armed:
        ARMED[key] = False
        return True
    if not hit:
        ARMED[key] = True
    return False


def eval_alerts() -> None:
    with LOCK:
        quotes = dict(STATE["quotes"])
    changed = False
    for i, a in enumerate(CFG["alerts"]):
        if not a.get("on", True):
            continue
        q = quotes.get(str(a.get("code", "")).upper())
        if not q or not q.get("last"):
            continue
        hit = check(a, q)
        if _armed("r%d:%s:%s:%s" % (i, a.get("code"), a.get("type"), a.get("value")), hit is not None):
            fire_rule(a, q, hit)
            if not a.get("repeat"):
                a["on"] = False          # 只觸發一次：叫過就自動關掉
                changed = True
    # 停損停利（庫存設定的）：碰到就提醒，不會自動下單
    for code, st in list(CFG.get("stops", {}).items()):
        q = quotes.get(code)
        if not q or not q.get("last"):
            continue
        last, long_ = q["last"], st.get("side", "多") != "空"
        for k, label, snd in (("stop", "停損提醒", "attention"), ("target", "停利提醒", "cash")):
            v = st.get(k)
            if not v:
                continue
            hit = (last <= v) if (k == "stop") == long_ else (last >= v)
            if _armed("s:%s:%s:%s" % (code, k, v), hit):
                fire(label, "%s %s" % (code, q.get("name") or ""),
                     "成交 %s，已碰到%s價 %s（只是提醒，不會自動下單）" % (fmt(last), "停損" if k == "stop" else "停利", fmt(v)),
                     snd, True, True, True, False, code)
    if changed:
        save_settings()
