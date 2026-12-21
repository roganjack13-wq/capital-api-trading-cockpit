"""demo.py — 模擬模式：不連群益，所有報價、成交明細、分時、庫存、下單回覆都是假的（畫面會標「模擬」）。"""
from __future__ import annotations

import datetime as dt
import logging
import queue
import random
import re
import time
from typing import Dict, List, Optional

import alerts
from alerts import eval_alerts, fire
from core import (BARS, BASE, CFD_LOGIN, CFG, CMD, CFD_CMD, INDEX, INTL, INTRA, LOCK, LOGIN, LOGOUT, MAG7,
                  RESTART_CODE, SHUTDOWN, STATE, TICKS, add_tick, is_tw_future, kind_of, mask_id, put_quote, quote_row,
                  session_start, set_light, set_status, tw_ts, update_bar)
import real_cfd

log = logging.getLogger("demo")
NAMES = {"2330": "台積電", "2317": "鴻海", "2454": "聯發科", "2382": "廣達", "3231": "緯創", "2308": "台達電",
         "2303": "聯電", "2412": "中華電", "2881": "富邦金", "2603": "長榮", "TX00": "台指近", "MTX00": "小台近",
         "TSEA": "加權指數", "OTCA": "櫃買指數", "QFF00": "小台積電期近", "CDF00": "台積電期近"}
REF = {"2330": 2110, "2317": 213, "2454": 3795, "2382": 268, "3231": 156.5, "2308": 1045, "2303": 88.1, "2412": 169,
       "2881": 123, "2603": 259.5, "TX": 38880, "MTX": 38880, "TMF": 38880, "TSEA": 38880, "OTCA": 330,
       "QFF": 2110, "CDF": 2110,
       "CME,NQ0000": 26322, "CME,ES0000": 7068, "CBOT,YM0000": 49032, "CME,RTY0000": 2646,
       "AAPL.US": 354, "MSFT.US": 476.9, "NVDA.US": 129.9, "GOOGL.US": 284.5, "AMZN.US": 259.4, "META.US": 660.6,
       "TSLA.US": 364.7}          # 備用：抓不到最新價時才用（2026-12-16 前後的價位）
LIVE: Dict[str, float] = {}       # 啟動時抓到的最新成交價（模擬就從這附近開始跳）
YAHOO = {"TSEA": "^TWII", "CME,NQ0000": "NQ=F", "CME,ES0000": "ES=F", "CBOT,YM0000": "YM=F", "CME,RTY0000": "RTY=F"}
PT = {"TX": 200, "MTX": 50, "QFF": 100, "CDF": 2000}


def _get_json(url: str, timeout: float = 6.0):
    import json
    import ssl
    import urllib.request
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)      # 證交所憑證在 Python 3.13 會被嚴格檢查擋掉
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return json.loads(r.read())


def fetch_live(codes: List[str]) -> None:
    """模擬模式也要像真的：啟動時抓一次最新價（證交所盤中資訊＋Yahoo），抓不到就用上面的備用價。
    只拿來決定模擬價格從哪裡開始，之後跳動都是假的。結果存 data/demo_ref.json，下次沒網路也能用。"""
    import json
    import threading
    from core import DATA
    cache = DATA / "demo_ref.json"
    got: Dict[str, tuple] = {}
    tw = [c for c in codes if re.match(r"^\d{4,6}$", c)]

    def twse():
        ex = "|".join(["tse_%s.tw" % c for c in tw] + ["otc_%s.tw" % c for c in tw] + ["tse_t00.tw", "otc_o00.tw"])
        try:
            j = _get_json("https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch=" + ex)
        except Exception as e:   # noqa: BLE001
            log.info("模擬：證交所最新價抓不到（%s），用備用價", type(e).__name__)
            return
        for m in j.get("msgArray") or []:
            c = {"t00": "TSEA", "o00": "OTCA"}.get(m.get("c"), m.get("c"))
            try:
                y = float(m.get("y"))
                z = m.get("z")
                z = float(z) if z not in (None, "", "-") else float((m.get("b") or "").split("_")[0] or y)
                got[c] = (y, z)
            except (TypeError, ValueError):
                continue

    def yahoo(code, sym):
        try:
            mt = _get_json("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=1d" % sym)["chart"]["result"][0]["meta"]
            if mt.get("regularMarketPrice") and mt.get("chartPreviousClose"):
                got.setdefault(code, (float(mt["chartPreviousClose"]), float(mt["regularMarketPrice"])))
        except Exception:   # noqa: BLE001
            pass
    th = [threading.Thread(target=twse)]
    for c, sym in list(YAHOO.items()) + [(c, c[:-3]) for c, _ in MAG7]:
        th.append(threading.Thread(target=yahoo, args=(c, sym)))
    for c in tw:
        th.append(threading.Thread(target=yahoo, args=(c, c + ".TW")))
    for t in th:
        t.daemon = True
        t.start()
    for t in th:
        t.join(8)
    if got:
        try:
            cache.write_text(json.dumps({k: list(v) for k, v in got.items()}), "utf-8")
        except Exception:   # noqa: BLE001
            pass
    else:
        try:
            got = {k: tuple(v) for k, v in json.loads(cache.read_text("utf-8")).items()}
            log.info("模擬：用上次存的價位 demo_ref.json")
        except Exception:   # noqa: BLE001
            pass
    for c, (y, z) in got.items():
        REF[c], LIVE[c] = y, z
    if "TSEA" in got:                    # 台指期跟著加權指數
        for r in ("TX", "MTX", "TMF"):
            REF[r], LIVE[r] = got["TSEA"]
    if "2330" in got:                    # 台積電期跟著台積電
        for r in ("QFF", "CDF"):
            REF[r], LIVE[r] = got["2330"]
    log.info("模擬：已抓最新價 %d 檔（例：台積電 %s、加權 %s）", len(got), LIVE.get("2330", "—"), LIVE.get("TSEA", "—"))


def live_of(code: str) -> Optional[float]:
    if code in LIVE:
        return LIVE[code]
    if is_tw_future(code) and kind_of(code) == "tw":
        root = fut_root(code)
        return LIVE.get(root) or LIVE.get(root[:2])
    return None


def fut_root(code: str) -> str:
    return re.sub(r"\d+$", "", code)


class Demo:
    def __init__(self) -> None:
        self.rng = random.Random(1216)
        self.px: Dict[str, dict] = {}
        self.daily: Dict[str, List[dict]] = {}
        self.cfd_on = False
        self.fills: List[dict] = []

    def ref_of(self, code: str) -> float:
        if code in REF:
            return REF[code]
        if is_tw_future(code) and kind_of(code) == "tw":
            root, mm = fut_root(code), code[-2:]
            base = REF.get(root, REF.get(root[:2], 0)) or random.Random(code).uniform(50, 900)
            return round(base * (1 + 0.0012 * (int(mm) % 12 if mm != "00" else 0)))
        return round(random.Random(code).uniform(20, 600), 1)

    def name_of(self, code: str) -> str:
        if code in NAMES:
            return NAMES[code]
        if "," in code:
            return dict(INTL).get(code, code.split(",")[1])
        if code.endswith(".US"):
            return dict(MAG7).get(code, code[:-3])
        if is_tw_future(code):
            root, mm = fut_root(code), code[-2:]
            base = NAMES.get(root + "00", root)[:-1] if root + "00" in NAMES else root
            return base + ("近" if mm == "00" else mm)
        return "示範" + code

    @staticmethod
    def tick(p: float, code: str) -> float:
        k = kind_of(code)
        if k == "cfd":
            return 0.01
        if k == "os":
            return 0.25 if "NQ" in code or "ES" in code else 1.0 if "YM" in code else 0.1
        if code in ("TSEA", "OTCA"):
            return 0.01
        if is_tw_future(code):
            return 1.0 if fut_root(code) in ("TX", "MTX") else 0.5 if p >= 500 else 0.1
        for lim, t in ((10, .01), (50, .05), (100, .1), (500, .5), (1000, 1)):
            if p < lim:
                return t
        return 5.0

    def ensure(self, code: str) -> dict:
        if code in self.px:
            return self.px[code]
        ref = self.ref_of(code)
        r = random.Random(code + "x")
        vol_unit = 30000 if code == "2330" else 400000 if code == "TSEA" else 8000
        days, p, d = [], ref * r.uniform(0.85, 0.95), dt.date.today() - dt.timedelta(days=380)
        while d < dt.date.today():
            d += dt.timedelta(days=1)
            if d.weekday() >= 5 or d >= dt.date.today():
                continue
            o = p
            c = max(o * (1 + r.gauss(0.0008, 0.016)), 0.01)
            h, l = max(o, c) * (1 + abs(r.gauss(0, .006))), min(o, c) * (1 - abs(r.gauss(0, .006)))
            days.append({"date": d.isoformat(), "o": o, "h": h, "l": l, "c": c, "v": round(r.uniform(.6, 1.4) * vol_unit)})
            p = c
        k = ref / days[-1]["c"]
        for b in days:
            b["o"], b["h"], b["l"], b["c"] = b["o"] * k, b["h"] * k, b["l"] * k, b["c"] * k
        days[-8]["h"] = max(days[-8]["h"], ref * 1.025)
        for b in days[-5:]:
            b["h"] = max(b["h"], ref * 1.008)
        self.daily[code] = days
        BASE[code] = {"avg5": sum(b["v"] for b in days[-5:]) / 5,
                      "highs": {n: max(b["h"] for b in days[-n:]) for n in (5, 10, 20, 60)},
                      "closes": [b["c"] for b in days[-60:]]}
        # 這一盤：從開盤（期貨 08:45、股票 09:00）到現在的每分鐘，進分時＋1 分 K
        now = dt.datetime.now().replace(second=0, microsecond=0)
        t0 = session_start(code, now)
        end = now
        if kind_of(code) == "tw" and not is_tw_future(code):
            end = min(now, t0.replace(hour=13, minute=30))
        elif kind_of(code) == "tw" and t0.hour == 8:
            end = min(now, t0.replace(hour=13, minute=45))
        if end <= t0:
            end = t0 + dt.timedelta(minutes=270)          # 盤前打開：先畫上一盤
        t, p, cum = t0, ref * (1 + r.gauss(0, 0.003)), 0.0
        mins = []
        while t < end:
            o = p
            c = o * (1 + r.gauss(0, 0.0009))
            h, l = max(o, c) * (1 + abs(r.gauss(0, .0006))), min(o, c) * (1 - abs(r.gauss(0, .0006)))
            v = r.uniform(.3, 1.6) * (BASE[code]["avg5"] / 270) * 0.9
            mins.append([t, o, h, l, c, v])
            cum += v
            p, t = c, t + dt.timedelta(minutes=1)
        target = live_of(code) or ref * (1 + r.uniform(-0.01, 0.01))
        if code not in LIVE and live_of(code):            # 指定月份的期貨：跟近月差一點
            target *= ref / (REF.get(fut_root(code)) or ref)
        kk = target / p if mins else 1
        bars, intra = BARS.setdefault(code, {}), INTRA.setdefault(code, {})
        for t, o, h, l, c, v in mins:
            o, h, l, c = o * kk, h * kk, l * kk, c * kk
            ts = tw_ts(t)
            bars[ts] = {"time": ts, "o": o, "h": h, "l": l, "c": c, "v": round(v)}
            intra[ts] = {"time": ts, "p": c, "v": round(v), "amt": (o + c) / 2 * round(v), "o": o, "h": h, "l": l}
        last = mins[-1][4] * kk if mins else ref
        tk = self.tick(last, code)
        last = round(last / tk) * tk
        st = {"code": code, "name": self.name_of(code), "ref": ref, "last": last, "anchor": last,
              "open": mins[0][1] * kk if mins else ref, "high": max([m[2] * kk for m in mins] or [ref]),
              "low": min([m[3] * kk for m in mins] or [ref]), "vol": round(cum * 0.45)}
        LAST = st["vol"]
        from core import LASTVOL
        LASTVOL[code] = LAST
        self.px[code] = st
        if code.endswith(".US"):
            m = real_cfd.MAG.setdefault(code, {"code": code, "name": self.name_of(code)})
            m["prev"] = ref
            m["pre_last"] = round(ref * (1 + r.gauss(0, 0.008)), 2)
        return st

    def step(self, codes: List[str]) -> None:
        now = dt.datetime.now()
        ts = tw_ts(now.replace(second=0, microsecond=0))
        for c in codes:
            if kind_of(c) == "cfd" and not self.cfd_on:
                continue
            st = self.ensure(c)
            fair = st.setdefault("fair", st["last"])
            fair *= 1 + self.rng.gauss(0, 0.00035)
            fair += (st.get("anchor", st["ref"]) - fair) * 0.002
            st["fair"] = fair
            tk = self.tick(fair, c)
            prev = st["last"]
            st["last"] = max(round(fair / tk) * tk, tk)
            st["high"], st["low"] = max(st["high"], st["last"]), min(st["low"], st["last"])
            q = max(1, round(self.rng.expovariate(1 / 3)))
            st["vol"] += q
            bid, ask = st["last"] - tk, st["last"] + tk
            if self.rng.random() < 0.5:
                bid, ask = st["last"], st["last"] + tk
            row = quote_row(c, st["name"], round(st["last"], 4), st["ref"], st["open"], st["high"], st["low"],
                            st["vol"], now, round(bid, 4), round(ask, 4), kind_of(c))
            put_quote(row)
            update_bar(c, st["last"], st["vol"], now)
            side = "B" if st["last"] > prev else "S" if st["last"] < prev else self.rng.choice("BS")
            add_tick(c, ts, now.strftime("%H:%M:%S"), st["last"], q, side, True)
            if c in real_cfd.MAG:
                m = real_cfd.MAG[c]
                m["last"], m["phase"] = st["last"], real_cfd.us_phase()
                if m["phase"] in ("盤中", "盤後"):
                    m["reg_last"] = st["last"]
                elif m["phase"] == "盤前":
                    m["pre_last"] = st["last"]
                else:
                    m["reg_last"] = st["last"]          # 休市時示範也有數字

    def push(self, code: str, kind: str) -> None:
        st = self.ensure(code)
        if kind == "volume":
            st["vol"] = round(BASE[code]["avg5"] * 2.3)
        elif kind == "up":
            st["fair"] = st["anchor"] = st["ref"] * 1.035
        elif kind == "down":
            st["fair"] = st["anchor"] = st["ref"] * 0.965
        elif kind == "high":
            st["fair"] = st["anchor"] = BASE[code]["highs"][20] * 1.012

    def inventory(self) -> None:
        stk = []
        for code, qty, k in (("2330", 1000, 0.97), ("2382", 2000, 1.02), ("2308", 500, 0.95)):
            st = self.ensure(code)
            cost = round(st["ref"] * k, 1)          # 成本跟著現在價位（不會差太多）
            stk.append({"code": code, "name": st["name"], "kind": "現股", "qty": qty, "last": st["last"],
                        "ref": st["ref"], "value": qty * st["last"], "day_pnl": qty * (st["last"] - st["ref"]),
                        "cost": cost, "pnl": qty * (st["last"] - cost)})
        fut = []
        for code, side, qty, off in (("TX00", "多", 1, -30), ("QFF00", "多", 2, -12)):
            st = self.ensure(code)
            avg = st["ref"] + off
            pt = PT.get(fut_root(code), 200)
            fut.append({"code": code, "qcode": code, "name": st["name"], "side": side, "qty": qty, "avg": avg,
                        "last": st["last"], "point": pt, "pnl": (st["last"] - avg) * qty * pt})
        for f in self.fills:          # 模擬下單成交的部位
            st = self.ensure(f["code"])
            if f["fut"]:
                pt = PT.get(fut_root(f["code"]), 200)
                sign = 1 if f["side"] == "B" else -1
                fut.append({"code": f["code"], "qcode": f["code"], "name": st["name"] + "（模擬單）",
                            "side": "多" if sign > 0 else "空", "qty": f["qty"], "avg": f["px"], "last": st["last"],
                            "point": pt, "pnl": (st["last"] - f["px"]) * sign * f["qty"] * pt})
            elif f["side"] == "B":
                q = f["qty"] * 1000
                stk.append({"code": f["code"], "name": st["name"] + "（模擬單）", "kind": "現股", "qty": q,
                            "last": st["last"], "ref": st["ref"], "value": q * st["last"],
                            "day_pnl": q * (st["last"] - st["ref"]), "cost": f["px"], "pnl": q * (st["last"] - f["px"])})
        with LOCK:
            STATE.update(inv_stock=stk, inv_fut=fut, inv_at=time.time(), inv_msg="模擬庫存（假資料）")

    def order(self, o: dict) -> dict:
        st = self.ensure(o["code"])
        q = STATE["quotes"].get(o["code"]) or {}
        ask, bid = q.get("ask") or st["last"], q.get("bid") or st["last"]
        if o["ptype"] == "MKT":
            px = ask if o["side"] == "B" else bid
        else:
            lp = float(o["price"])
            ok = lp >= ask if o["side"] == "B" else lp <= bid
            if not ok:
                return {"ok": True, "msg": "模擬：委託已掛出（限價 %s 還沒成交，示範不會再撮合）" % o["price"], "acc": "模擬帳號"}
            px = lp
        self.fills.append(dict(o, px=px, at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        self.inventory()
        return {"ok": True, "msg": "模擬：已成交 %s（假的，沒有送到群益）" % px, "acc": "模擬帳號"}


def _fake_fills(self) -> dict:
    """模擬「從群益抓成交回報」：在今天的 1 分 K 上挑幾個點當成交（假的），加上剛才模擬下單的成交。"""
    rows = []
    for code in ("TX00", "2330"):
        self.ensure(code)
        bars = sorted(BARS.get(code, {}).values(), key=lambda b: b["time"])
        if len(bars) < 40:
            continue
        rr = random.Random(code + dt.date.today().isoformat())
        idx = sorted(rr.sample(range(5, len(bars) - 5), 4))
        for j, i in enumerate(idx):
            b = bars[i]
            t = dt.datetime(1970, 1, 1) + dt.timedelta(seconds=b["time"] + rr.randint(0, 59))
            side = "B" if j % 2 == 0 else "S"
            rows.append({"dt": t.strftime("%Y-%m-%d %H:%M:%S"), "day": t.strftime("%Y-%m-%d"), "side": side,
                         "price": round(b["c"], 2), "qty": 1, "product": code, "pcode": code,
                         "tag": "新倉" if j % 2 == 0 else "平倉", "src": "群益 API（模擬）"})
    for f in self.fills:
        rows.append({"dt": f.get("at", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")), "day": dt.date.today().isoformat(),
                     "side": f["side"], "price": f["px"], "qty": f["qty"], "product": f["code"], "pcode": f["code"],
                     "tag": "成交", "src": "群益 API（模擬）"})
    return {"rows": rows, "notes": ["模擬資料（假的成交）"], "raw": 0}


Demo.fake_fills = _fake_fills
DEMO_OBJ: List[Optional[Demo]] = [None]


def demo_cfd(d: Demo) -> None:
    """模擬 CFD 登入頁（輸入什麼都可以，不存帳密）。"""
    while not SHUTDOWN.is_set():
        CFD_LOGIN["ev"].clear()
        with LOCK:
            STATE["cfd"].update(need_login=True, logged_in=False, status="請登入群益美股 CFD（模擬）")
        set_light("cfd", "off", "美股 CFD：未登入（模擬，可在上方按「登入美股 CFD」）")
        while not CFD_LOGIN["ev"].wait(0.5):
            if SHUTDOWN.is_set():
                return
        with LOCK:
            STATE["cfd"]["need_login"] = False
        if CFD_LOGIN["skip"]:
            set_light("cfd", "off", "美股 CFD：略過（可再按「登入美股 CFD」）")
            CFD_LOGIN["skip"] = False
            while not SHUTDOWN.is_set() and not CFD_LOGIN["ev"].is_set():
                time.sleep(0.5)
            continue
        uid = CFD_LOGIN["uid"]
        CFD_LOGIN.update(uid="", pwd="")
        with LOCK:
            STATE["cfd"].update(logged_in=True, status="已連線（模擬）", uid=mask_id(uid) or "DEMO")
        for c, _ in MAG7:
            d.ensure(c)
        d.cfd_on = True
        set_light("cfd", "ok", "美股 CFD：模擬連線正常（%s）" % real_cfd.us_phase())
        while not SHUTDOWN.is_set():
            try:
                cmd = CFD_CMD.get(timeout=0.5)
            except queue.Empty:
                continue
            if cmd[0] == "logout":
                d.cfd_on = False
                break
            if cmd[0] == "bars":
                cmd[3]["bars"] = bars(cmd[1], cmd[2])
                cmd[3]["ev"].set()


# 模擬模式自動示範：輪流觸發四種警示，不用按按鈕（每輪約 40 秒）
AUTO_EVERY = 40
AUTO_STEPS = [("2330", "volume"), ("2454", "up"), ("2317", "high"), ("2382", "down")]


class AutoDemo:
    def __init__(self, d: "Demo") -> None:
        self.d, self.i, self.next_at, self.pending, self.restore = d, 0, time.time() + 12, None, None

    def tick(self) -> None:
        now = time.time()
        with LOCK:
            on = STATE.get("demo_auto")
        alerts.QUIET[0] = bool(on)
        if self.restore and now >= self.restore[0]:          # 示範完把價格拉回原本的位置
            _, code, fair, anchor = self.restore
            st = self.d.px.get(code)
            if st:
                st["fair"], st["anchor"] = fair, anchor
            self.restore = None
        if not on:
            self.pending = None
            return
        if self.pending and now >= self.pending[0]:
            self.announce(self.pending[1], self.pending[2])
            self.pending = None
        if now < self.next_at or self.restore:
            return
        code, kind = AUTO_STEPS[self.i % len(AUTO_STEPS)]
        self.i += 1
        st = self.d.ensure(code)
        if kind != "volume":
            self.restore = (now + 22, code, st["fair"], st["anchor"])
        self.d.push(code, kind)
        self.pending = (now + 4, code, kind)                 # 等價格走過去再跳通知
        self.next_at = now + AUTO_EVERY

    def announce(self, code: str, kind: str) -> None:
        st = self.d.px.get(code) or {}
        last, ref, name = st.get("last") or 0, st.get("ref") or 0, st.get("name", "")
        pct = (last / ref - 1) * 100 if ref else 0
        if kind == "volume":
            label, snd = "爆量", "cash"
            text = "成交量 %s 張，超過 5 日均量 2 倍" % format(int(st.get("vol") or 0), ",")
        elif kind == "up":
            label, snd = "漲幅", "attention"
            text = "成交 %s，漲 %.2f%%" % (fmt_px(last), pct)
        elif kind == "high":
            label, snd = "創新高", "dingdong"
            text = "成交 %s，創 20 日新高" % fmt_px(last)
        else:
            label, snd = "停損提醒", "attention"
            text = "成交 %s，跌 %.2f%%，碰到停損價（只是提醒，不會自動下單）" % (fmt_px(last), abs(pct))
        fire(label + "（模擬示範）", "%s %s" % (code, name), text, snd, True, False, False, False, code)


def fmt_px(v: float) -> str:
    return ("%.2f" % v).rstrip("0").rstrip(".") if v else "—"


def run(d: Demo) -> int:
    import threading
    DEMO_OBJ[0] = d
    live_th = threading.Thread(target=fetch_live, args=(list(dict.fromkeys(CFG["watch"] + list(NAMES))),), daemon=True,
                               name="demo-live")
    live_th.start()
    set_status("模擬模式：請登入（輸入什麼都可以，不會連群益、不會存帳密）", ok=None)
    with LOCK:
        STATE["need_login"] = True
    while not LOGIN["ev"].wait(0.5):
        if SHUTDOWN.is_set():
            return 0
    live_th.join(10)                         # 等最新價抓完，模擬價格才會貼近現在
    with LOCK:
        STATE.update(need_login=False, logged_in=True, uid=mask_id(LOGIN["uid"]) or "DEMO",
                     accounts={"stock": ["模擬證券戶"], "fut": ["模擬期貨戶"]})
    LOGIN.update(uid="", pwd="")
    set_light("stock", "ok", "證券：模擬連線正常")
    set_light("fut", "ok", "期貨：模擬連線正常")
    set_light("os", "ok", "海期：模擬連線正常")
    set_status("模擬模式（假資料）", ok=True)
    threading.Thread(target=demo_cfd, args=(d,), daemon=True, name="demo-cfd").start()
    base = [c for c, _ in INDEX] + [c for c, _ in INTL]
    for c in CFG["watch"] + base + ["2330", "2382", "2308", "TX00", "QFF00"]:
        if kind_of(c) != "cfd":
            d.ensure(c)
    d.inventory()
    for code, sp in list(CFG.get("stops", {}).items()):       # 舊的停損停利離現價太遠（價位改過）：等比例搬過來
        last = (d.px.get(code) or {}).get("last")
        if last and sp.get("cost") and abs(sp["cost"] / last - 1) > 0.15:
            k = last * 0.985 / sp["cost"]
            for f in ("cost", "stop", "target"):
                if sp.get(f):
                    sp[f] = round(sp[f] * k, 1)
            log.info("模擬：%s 停損停利跟著新價位調整", code)
    last_inv = time.time()
    auto = AutoDemo(d)
    while not LOGOUT.is_set() and not SHUTDOWN.is_set():
        codes = list(dict.fromkeys(CFG["watch"] + base + [c for c, _ in MAG7] + [r["code"] for r in STATE["inv_stock"]]
                                   + [r["qcode"] for r in STATE["inv_fut"]]))
        d.step(codes)
        auto.tick()
        eval_alerts()
        if time.time() - last_inv > 5:
            d.inventory()
            last_inv = time.time()
        try:
            while True:
                cmd = CMD.get_nowait()
                if cmd[0] == "push":
                    d.push(cmd[1], cmd[2])
                elif cmd[0] == "inv":
                    d.inventory()
                elif cmd[0] == "focus":
                    d.ensure(cmd[1])
                elif cmd[0] == "order":
                    cmd[2]["res"] = d.order(cmd[1])
                    cmd[2]["ev"].set()
                elif cmd[0] == "fills":
                    cmd[1]["res"] = d.fake_fills()
                    cmd[1]["ev"].set()
        except queue.Empty:
            pass
        time.sleep(1.0)
    return 0 if SHUTDOWN.is_set() else RESTART_CODE


def bars(code: str, res: str) -> List[dict]:
    d = DEMO_OBJ[0]
    if d is None:
        return []
    d.ensure(code)
    if res == "D":
        return [{"time": b["date"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]} for b in d.daily[code]]
    return sorted(BARS.get(code, {}).values(), key=lambda b: b["time"])
