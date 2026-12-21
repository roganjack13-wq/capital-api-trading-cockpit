"""app.py — 群益 API 看盤＋下單示範儀表板（星系小教室 2026-12-16）

    雙擊「啟動儀表板.bat」（真的連群益），或「啟動儀表板_模擬模式.bat」（不連群益，假資料，晚上也能示範）
    python app.py [--demo] [--no-browser]       網頁 http://127.0.0.1:8796/（模擬模式 8797）

功能：群益證券期貨／美股 CFD 兩個登入頁（可記住帳密）、證券／期貨／海期／CFD 四個燈號、斷線自動重連、
     自選報價（股票、期貨近月或指定月份、海期、美股 CFD）、國際盤、七巨頭盤前／盤中、K 線回補、分時（開盤／均價／平盤）、
     成交明細、大盤／櫃買分時、新聞跑馬燈、庫存（點了看圖、設停損停利＋溫度計）、到價通知（一次／不限次）、
     大字、聲音、Telegram、Discord、系統 LOG 分頁、短打／長打切換、圖表右側下單（確認視窗、唯讀模式、單筆上限、記錄）。

檔案分工：core 共用狀態／記錄、real_tw 群益證券期貨（主執行緒）、real_cfd 美股 CFD（背景執行緒；真正的 TE 連線在子程式 cfd_worker.py）、demo 模擬、
         alerts 通知、orders 下單、news 新聞、notify Telegram/Discord。
"""
from __future__ import annotations

import ctypes
import datetime as dt
import json
import urllib.request
import os
import re
import secrets
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

import alerts  # noqa: E402
import trades  # noqa: E402
import news  # noqa: E402
import notify  # noqa: E402
import orders  # noqa: E402
import real_cfd  # noqa: E402
from core import (BARS, CFD_CMD, CFD_LOGIN, CFG, CMD, CODE_RX, DEMO, ID_RX, INDEX, INTL, INTRA, LOCK, LOGIN,  # noqa: E402
                  LOGOUT, MAG7, RING, SHUTDOWN, STATE, TICKS, agg, is_tw_future, kind_of, log, save_settings,
                  session_start, set_status, tw_ts)
from urllib.parse import parse_qs, urlparse  # noqa: E402

# 模擬模式 8797、真連線 8796：兩個同時開也不會互相搶，也不會開到另一個的畫面
PORT = int(next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--port=")),
                os.environ.get("DASH_PORT", "8797" if DEMO else "8796")))
TOKEN = secrets.token_urlsafe(18)
FUT_ROOTS = [("TX", "台指期"), ("MTX", "小台指"), ("TMF", "微台指"), ("TE", "電子期"), ("TF", "金融期"),
             ("CDF", "台積電期"), ("QFF", "小型台積電期"), ("DHF", "鴻海期"), ("DVF", "聯發科期")]
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg"}


# ---------------------------------------------------------------- 期貨月份
def third_wed(y: int, m: int) -> dt.date:
    d = dt.date(y, m, 15)
    return d + dt.timedelta(days=(2 - d.weekday()) % 7)


def fut_months(root: str) -> List[dict]:
    """近月（代碼 XX00，會自動換月）＋接下來幾個月份（代碼 XX＋兩位數月份）。"""
    today = dt.date.today()
    y, m = today.year, today.month
    if today > third_wed(y, m):                 # 過了這個月結算日，近月就是下個月
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out = [{"code": root + "00", "label": "近月（自動換月）"}]
    for i in range(3):
        mm = (m - 1 + i) % 12 + 1
        yy = y + (m - 1 + i) // 12
        out.append({"code": "%s%02d" % (root, mm), "label": "%d 年 %d 月" % (yy, mm)})
    for q in (3, 6, 9, 12):                     # 再補季月
        yy = y if q > m + 2 else y + 1
        c = "%s%02d" % (root, q)
        if all(o["code"] != c for o in out) and len(out) < 6:
            out.append({"code": c, "label": "%d 年 %d 月（季月）" % (yy, q)})
    return out


# ---------------------------------------------------------------- 網頁 API
def api_state(since: int) -> dict:
    with LOCK:
        st = {k: STATE[k] for k in ("mode", "status", "need_login", "logged_in", "uid", "lights", "cfd", "inv_stock",
                                     "inv_fut", "inv_at", "inv_msg", "accounts", "reconnects", "demo_auto")}
        st = json.loads(json.dumps(st, ensure_ascii=False))
        q = STATE["quotes"]
        st["quotes"] = [q[c] for c in CFG["watch"] if c in q]
        st["intl"] = [q.get(c) or {"code": c, "name": n} for c, n in INTL]
        st["index"] = [q.get(c) or {"code": c, "name": n} for c, n in INDEX]
        st["alerts_new"] = [dict(e) for e in alerts.ALERT_LOG if e["id"] > since]
        st["alerts_recent"] = [dict(e) for e in alerts.ALERT_LOG[-30:]]
        st["orders"] = list(STATE["orders"][-20:])
        st["all_quotes"] = {c: {"last": v.get("last"), "bid": v.get("bid"), "ask": v.get("ask"), "name": v.get("name"),
                                "ref": v.get("ref"), "pct": v.get("pct")} for c, v in q.items()}
    st["mag7"] = real_cfd.mag7_rows()
    st["us_phase"] = real_cfd.us_phase()
    st["watch"] = CFG["watch"]
    st["alerts"] = [dict(a, desc=alerts.describe(a), label=alerts.TYPE_LABEL.get(a.get("type"), ""))
                    for a in CFG["alerts"]]
    st["stops"] = CFG["stops"]
    st["order_cfg"] = CFG["order"]
    st["style"] = CFG["style"]
    st["notify"] = notify.status()
    st["sounds"] = alerts.SOUNDS
    st["log_last"] = RING.seq
    return st


def tw_hist(code: str, res: str, days: int = 3) -> List[dict]:
    if DEMO:
        import demo
        return demo.bars(code, res)
    import real_tw
    return real_tw.real_bars(code, res, days)


def api_bars(code: str, res: str, days: int = 3) -> dict:
    if not CODE_RX.match(code):
        raise ValueError("代碼格式不對")
    k, hist, note = kind_of(code), [], ""
    try:
        if k == "cfd" and (DEMO or STATE["cfd"]["logged_in"]):
            holder: Dict[str, Any] = {"ev": threading.Event()}
            CFD_CMD.put(("bars", code, res, holder))
            if holder["ev"].wait(60):
                hist = holder.get("bars") or []
                note = holder.get("err", "")
            else:
                note = "CFD 歷史 K 線逾時"
        elif k == "cfd":
            note = "美股 CFD 還沒登入"
        elif k == "os":
            note = "海期這個示範只畫開程式後累積的 K 棒" if res != "D" else "海期日 K 這個示範沒有回補"
        else:
            hist = tw_hist(code, res, days)
    except Exception as e:   # noqa: BLE001
        log.warning("K 線 %s 回補失敗：%s", code, e)
        note = "K 線回補失敗：%s" % e
    if res != "D":
        live = sorted(BARS.get(code, {}).values(), key=lambda b: b["time"])
        if live:
            t0 = live[0]["time"]
            hist = [b for b in hist if b["time"] < t0] + [dict(b) for b in live]
        hist = agg(hist, 5 if res == "5" else 1)
    return {"code": code, "res": res, "bars": hist[-2000:], "note": note}


def api_intraday(code: str) -> dict:
    """分時：這一盤每分鐘的價格、均價（VWAP）、量；附開盤、平盤（昨收）、盤別開始時間。"""
    if not CODE_RX.match(code):
        raise ValueError("代碼格式不對")
    t0 = tw_ts(session_start(code))
    rows = sorted((b for b in INTRA.get(code, {}).values() if b["time"] >= t0), key=lambda b: b["time"])
    src = "ticks"
    if not rows:            # 沒有逐筆（海期、CFD、或剛開）：用 1 分 K 代替
        rows = [{"time": b["time"], "p": b["c"], "v": b["v"], "amt": b["c"] * b["v"], "o": b["o"]}
                for b in sorted(BARS.get(code, {}).values(), key=lambda b: b["time"]) if b["time"] >= t0]
        src = "bars"
    out, cv, ca = [], 0.0, 0.0
    for b in rows:
        cv += b["v"]
        ca += b["amt"]
        out.append({"time": b["time"], "p": b["p"], "v": b["v"], "avg": (ca / cv) if cv else b["p"]})
    with LOCK:
        q = dict(STATE["quotes"].get(code) or {})
    start = session_start(code)
    return {"code": code, "rows": out, "ref": q.get("ref"), "open": q.get("open") or (rows[0].get("o") if rows else None),
            "start": tw_ts(start), "start_text": start.strftime("%H:%M"), "src": src, "name": q.get("name", "")}


def api_ticks(code: str) -> dict:
    with LOCK:
        rows = list(TICKS.get(code, []))[-80:]
    return {"code": code, "ticks": rows[::-1],
            "note": "" if rows or kind_of(code) == "tw" else "海期、美股 CFD 這個示範沒有逐筆成交明細"}


def api_news(code: str) -> dict:
    with LOCK:
        name = (STATE["quotes"].get(code) or {}).get("name", "")
    return news.for_code(code, name)


def submit_login(b: dict) -> dict:
    with LOCK:
        need = STATE["need_login"]
    if not need:
        raise ValueError("現在不需要登入（已經登入或登入中）")
    uid = str(b.get("id") or "").strip().upper()
    pwd = str(b.get("password") or "")
    if not DEMO:
        if not ID_RX.match(uid):
            raise ValueError("身分證字號格式不對（第一個字是英文字母，共 10 碼）")
        if not pwd or len(pwd) > 64:
            raise ValueError("請輸入密碼")
    LOGIN.update(uid=uid, pwd=pwd, remember=bool(b.get("remember", True)) and not DEMO)
    LOGIN["ev"].set()
    return {"ok": True}


def submit_cfd_login(b: dict) -> dict:
    with LOCK:
        need = STATE["cfd"]["need_login"]
    if not need:
        raise ValueError("美股 CFD 現在不需要登入（已經登入、連線中，或剛登出 3 分鐘內）")
    if b.get("skip"):
        CFD_LOGIN.update(skip=True)
        CFD_LOGIN["ev"].set()
        return {"ok": True}
    uid = str(b.get("id") or "").strip().upper()
    pwd = str(b.get("password") or "")
    if not DEMO:
        if not ID_RX.match(uid):
            raise ValueError("身分證字號格式不對")
        if not pwd or len(pwd) > 64:
            raise ValueError("請輸入密碼")
    CFD_LOGIN.update(uid=uid, pwd=pwd, remember=bool(b.get("remember", True)) and not DEMO, skip=False)
    CFD_LOGIN["ev"].set()
    return {"ok": True}


def clean_alert(a: dict) -> dict:
    t = a.get("type")
    if t not in alerts.TYPE_LABEL:
        raise ValueError("條件類型不對")
    code = str(a.get("code") or "").strip().upper()
    if not CODE_RX.match(code):
        raise ValueError("代碼格式不對：%s" % code)
    try:
        v = float(a.get("value"))
    except (TypeError, ValueError):
        raise ValueError("%s 的數字不對" % code)
    if t == "new_high":
        v = int(v) if int(v) in (5, 10, 20, 60) else 20
    if t in ("ma_up", "ma_down"):
        v = int(v) if int(v) in (5, 10, 20, 60) else 20
    snd = a.get("sound") if a.get("sound") in alerts.SOUNDS or str(a.get("sound", "")).startswith("file:") else "attention"
    return {"code": code, "type": t, "value": v, "sound": snd, "big": bool(a.get("big", True)), "tg": bool(a.get("tg")),
            "dc": bool(a.get("dc")), "on": bool(a.get("on", True)), "repeat": bool(a.get("repeat"))}


def clean_stop(b: dict) -> dict:
    code = str(b.get("code") or "").strip().upper()
    if not CODE_RX.match(code):
        raise ValueError("代碼格式不對")
    if b.get("clear"):
        CFG["stops"].pop(code, None)
        save_settings()
        return {"ok": True}

    def num(k):
        v = b.get(k)
        if v in (None, ""):
            return None
        v = float(v)
        if v <= 0:
            raise ValueError("價格要大於 0")
        return v
    stop, target, cost = num("stop"), num("target"), num("cost")
    side = "空" if b.get("side") == "空" else "多"
    if stop and target and cost:
        bad = (stop >= cost or target <= cost) if side == "多" else (stop <= cost or target >= cost)
        if bad:
            raise ValueError("多單：停損要低於成本、停利要高於成本；空單相反")
    CFG["stops"][code] = {"stop": stop, "target": target, "cost": cost, "side": side, "qty": b.get("qty"),
                          "point": b.get("point")}
    save_settings()
    alerts.ARMED.clear()
    return {"ok": True}


def list_sound_files() -> List[str]:
    return sorted(p.name for p in (HERE / "sounds").glob("*") if p.suffix.lower() in (".mp3", ".wav", ".ogg"))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _host_ok(self) -> bool:
        h = (self.headers.get("Host") or "").split(":")[0]
        return h in ("127.0.0.1", "localhost")

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def _file(self, p: Path) -> None:
        if not p.is_file():
            return self._send(404, b"not found", "text/plain")
        self._send(200, p.read_bytes(), STATIC_TYPES.get(p.suffix.lower(), "application/octet-stream"))

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        u = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        code = qs.get("code", "").upper()
        try:
            if u.path in ("/", "/index.html"):
                html = (HERE / "static" / "index.html").read_text("utf-8").replace("__TOKEN__", TOKEN)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if u.path == "/ping":
                return self._send(200, b"dash-ok", "text/plain")
            if re.match(r"^/static/[\w.-]+$", u.path):
                return self._file(HERE / "static" / u.path[8:])
            if u.path == "/vendor/lightweight-charts.js":
                return self._file(HERE / "vendor" / "lightweight-charts.js")
            if u.path.startswith("/sounds/"):
                name = u.path[8:]
                return self._file(HERE / "sounds" / name) if name in list_sound_files() else self._send(404, b"", "text/plain")
            if u.path == "/api/state":
                return self._json(api_state(int(qs.get("since") or 0)))
            if u.path == "/api/bars":
                return self._json(api_bars(code, qs.get("res", "1"), max(1, min(30, int(qs.get("days") or 3)))))
            if u.path == "/api/intraday":
                return self._json(api_intraday(code))
            if u.path == "/api/ticks":
                return self._json(api_ticks(code))
            if u.path == "/api/news":
                return self._json(api_news(code) if CODE_RX.match(code) else {})
            if u.path == "/api/logs":
                return self._json({"rows": RING.query(qs.get("q", ""), qs.get("level", ""), int(qs.get("since") or 0)),
                                   "last": RING.seq})
            if u.path == "/api/futmonths":
                root = qs.get("root", "TX").upper()
                if not re.match(r"^[A-Z]{2,3}$", root):
                    raise ValueError("期貨代碼是 2～3 個英文字母，例如 TX、MTX、QFF")
                return self._json({"roots": FUT_ROOTS, "months": fut_months(root)})
            if u.path == "/api/trades":
                return self._json(trades.summary())
            if u.path == "/api/sounds":
                return self._json({"files": list_sound_files()})
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        except Exception:   # noqa: BLE001
            log.error("GET %s 出錯：\n%s", u.path, traceback.format_exc())
            return self._json({"error": "程式出錯，請看「系統 LOG」分頁"}, 500)
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Token") != TOKEN:
            return self._send(403, b"forbidden", "text/plain")
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(min(n, 12_000_000)) or b"{}")
            if u.path == "/api/login":
                return self._json(submit_login(b))
            if u.path == "/api/logout":
                if not DEMO and b.get("forget"):
                    import real_tw
                    real_tw.forget_credentials()
                LOGOUT.set()
                return self._json({"ok": True})
            if u.path == "/api/cfd_login":
                return self._json(submit_cfd_login(b))
            if u.path == "/api/cfd_logout":
                CFD_CMD.put(("logout", bool(b.get("forget"))))
                return self._json({"ok": True})
            if u.path == "/api/watch":
                codes = [str(c).strip().upper() for c in (b.get("codes") or [])]
                codes = [c for c in dict.fromkeys(codes) if CODE_RX.match(c)][:60]
                if not codes:
                    raise ValueError("清單不能是空的")
                if sum(1 for c in codes if c.endswith(".US")) > 13:
                    raise ValueError("美股 CFD 一條連線最多 20 檔（七巨頭已用 7 檔），自選最多再加 13 檔")
                CFG["watch"] = codes
                save_settings()
                CMD.put(("resub",))
                CFD_CMD.put(("resub",))
                return self._json({"ok": True, "watch": codes})
            if u.path == "/api/focus":
                if CODE_RX.match(code := str(b.get("code", "")).upper()):
                    CMD.put(("focus", code))
                return self._json({"ok": True})
            if u.path == "/api/alerts":
                CFG["alerts"] = [clean_alert(a) for a in (b.get("alerts") or [])][:50]
                save_settings()
                alerts.ARMED.clear()
                return self._json({"ok": True})
            if u.path == "/api/alert_test":
                a = CFG["alerts"][int(b.get("idx", -1))]
                with LOCK:
                    q = dict(STATE["quotes"].get(a["code"]) or {"code": a["code"], "name": ""})
                alerts.fire_rule(a, q, "（測試）" + alerts.describe(a), test=True)
                return self._json({"ok": True})
            if u.path == "/api/stops":
                return self._json(clean_stop(b))
            if u.path == "/api/order":
                return self._json(orders.submit(b))
            if u.path == "/api/order_cfg":
                return self._json({"ok": True, "order": orders.set_config(b)})
            if u.path == "/api/style":
                CFG["style"] = "long" if b.get("style") == "long" else "short"
                save_settings()
                return self._json({"ok": True})
            if u.path == "/api/demo_auto":
                if not DEMO:
                    raise ValueError("只有模擬模式能用")
                with LOCK:
                    STATE["demo_auto"] = bool(b.get("on"))
                return self._json({"ok": True, "on": STATE["demo_auto"]})
            if u.path == "/api/demo_push":
                if not DEMO:
                    raise ValueError("只有模擬模式能用")
                c = str(b.get("code", "")).upper()
                if not CODE_RX.match(c):
                    raise ValueError("代碼格式不對")
                CMD.put(("push", c, str(b.get("kind", "volume"))))
                return self._json({"ok": True})
            if u.path == "/api/trades_upload":
                import base64
                name = re.sub(r"[\\/:*?\"<>|]", "_", str(b.get("name") or "upload"))[:80]
                res = trades.parse_file(name, base64.b64decode(b.get("data") or ""))
                trades.save(res["rows"], name)
                log.info("上傳 %s：%s %d 筆", name, res["kind"], len(res["rows"]))
                return self._json({"ok": True, "msg": "%s：讀到 %d 筆（%s）" % (name, len(res["rows"]), res["kind"]),
                                   **trades.summary()})
            if u.path == "/api/trades_fetch":
                holder: Dict[str, Any] = {"ev": threading.Event()}
                CMD.put(("fills", holder))
                if not holder["ev"].wait(150):
                    raise ValueError("群益沒有回應（還在登入或斷線中？）")
                r = holder["res"]
                if r["rows"]:
                    trades.save(r["rows"], "群益 API 成交回報", "群益 API 成交回報")
                msg = "從群益抓到 %d 筆成交（今天＋T+1 盤）" % len(r["rows"])
                if not r["rows"]:
                    msg = "群益回報裡沒有成交" + ("（" + "；".join(r["notes"]) + "）" if r["notes"] else "（今天還沒有成交，或格式還沒對上：請看系統 LOG）")
                return self._json({"ok": True, "msg": msg, **trades.summary()})
            if u.path == "/api/trades_clear":
                trades.clear()
                return self._json({"ok": True, **trades.summary()})
            if u.path == "/api/inventory":
                CMD.put(("inv",))
                return self._json({"ok": True})
            if u.path == "/api/notify":
                return self._json({"ok": True, "notify": notify.save(b)})
            if u.path == "/api/notify_test":
                msg = "【測試】群益 API 儀表板通知正常 %s" % dt.datetime.now().strftime("%H:%M:%S")
                r = notify.send_telegram(msg) if b.get("channel") == "telegram" else notify.send_discord(msg)
                return self._json({"ok": r == "ok", "msg": "已送出" if r == "ok" else r})
            if u.path == "/api/tg_chatid":
                return self._json({"ok": True, "msg": notify.find_chat_id(), "notify": notify.status()})
        except (ValueError, IndexError, KeyError) as e:
            return self._json({"error": str(e) or "參數不對"}, 400)
        except Exception:   # noqa: BLE001
            log.error("POST %s 出錯：\n%s", u.path, traceback.format_exc())
            return self._json({"error": "程式出錯，請看「系統 LOG」分頁"}, 500)
        self._send(404, b"not found", "text/plain")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 的 SO_REUSEADDR 會讓第二個程式「搶到」同一個埠（兩個都在聽，瀏覽器卻連到舊的）：
    # 關掉它，改用獨占模式，埠被占用就一定會報錯。
    allow_reuse_address = False

    def server_bind(self):
        import socket as _s
        if hasattr(_s, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(_s.SOL_SOCKET, _s.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


_CTRL = []


def hook_console_close() -> None:
    """按黑色視窗的 X 關掉時，先登出美股 CFD 再結束（不登出會鎖帳號）。"""
    if os.name != "nt":
        return

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
    def handler(ev):
        SHUTDOWN.set()
        LOGOUT.set()
        time.sleep(4)          # 給 CFD 執行緒時間登出（Windows 大約給 5 秒）
        return False
    _CTRL.append(handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)


def main() -> int:
    try:
        srv = Server(("127.0.0.1", PORT), H)
    except OSError:
        other = ""
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/state?since=0" % PORT, timeout=3) as r:
                other = "模擬" if json.loads(r.read().decode("utf-8")).get("mode") == "demo" else "真連線"
        except Exception:   # noqa: BLE001
            pass
        if other and other != ("模擬" if DEMO else "真連線"):
            print("埠 %d 被另一個「%s模式」的黑色視窗占用：請先關掉那個黑色視窗，再重新雙擊這個 bat。" % (PORT, other))
            input("按 Enter 關閉…")
            return 1
        print("埠 %d 已經被占用：駕駛艙可能已經開著了，直接打開 http://127.0.0.1:%d/" % (PORT, PORT))
        if "--no-browser" not in sys.argv:
            webbrowser.open("http://127.0.0.1:%d/" % PORT)
        return 0
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    hook_console_close()
    log.info("儀表板 http://127.0.0.1:%d/（%s）", PORT, "模擬模式，假資料" if DEMO else "連群益")
    if "--no-browser" not in sys.argv:
        webbrowser.open("http://127.0.0.1:%d/" % PORT)
    cfd_thread = None
    try:
        if DEMO:
            import demo
            return demo.run(demo.Demo())
        cfd_thread = threading.Thread(target=real_cfd.run_cfd, daemon=True, name="cfd")
        cfd_thread.start()
        import real_tw
        return real_tw.run()
    except KeyboardInterrupt:
        return 0
    except Exception:   # noqa: BLE001
        log.error("主程式出錯：\n%s", traceback.format_exc())
        set_status("程式出錯", ok=False, error="請看「系統 LOG」分頁，或截圖黑色視窗（先遮住身分證字號）。")
        import real_tw
        return real_tw.idle_until_logout()
    finally:
        SHUTDOWN.set()
        if cfd_thread:
            cfd_thread.join(10)        # 等 CFD 登出
        srv.shutdown()


if __name__ == "__main__":
    sys.exit(main())
