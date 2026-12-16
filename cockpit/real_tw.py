"""real_tw.py — 群益證券期貨（SKCOM）：登入、國內報價、海期報價、成交明細、分時、庫存、下單、斷線自動重連。

群益元件只能在主執行緒呼叫，這個檔案的 run() 跑在主執行緒；網頁要它做事一律經過 core.CMD 佇列。
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import queue
import threading
import time
from typing import Any, Dict, List, Optional

from alerts import eval_alerts
from core import (BASE, CFG, CMD, DATA, HERE, INDEX, INTL, LOCK, LOGIN, LOGOUT, RESTART_CODE, SHUTDOWN, STATE, add_tick,
                  is_tw_future, kind_of, mask_acc, mask_id, put_quote, quote_row, set_light, set_status, tw_ts,
                  update_bar)

log = logging.getLogger("skcom")
KEYRING_SERVICE = "skcom"          # 跟群益學員包、看盤工具同一組
FUT_POINT = {"TXF": 200, "MXF": 50, "TMF": 10, "TE": 4000, "TF": 1000}
FUT_QUOTE = {"TXF": "TX00", "MXF": "MTX00", "TMF": "TM0000"}
FOCUS = {"code": "", "page": 2}


def save_credentials(uid: str, pwd: str) -> None:
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, "id", uid)
        keyring.set_password(KEYRING_SERVICE, "password", pwd)
        log.info("已記住帳密（Windows 認證管理員 %s）", KEYRING_SERVICE)
    except Exception as e:   # noqa: BLE001
        log.warning("沒辦法記住帳密：%s", type(e).__name__)


def forget_credentials() -> None:
    try:
        import keyring
        for k in ("id", "password"):
            try:
                keyring.delete_password(KEYRING_SERVICE, k)
            except Exception:   # noqa: BLE001
                pass
    except ImportError:
        pass


def idle_until_logout() -> int:
    while not LOGOUT.wait(1):
        if SHUTDOWN.is_set():
            return 0
    return RESTART_CODE


def wait_login(s, err: str, title: str = "") -> tuple:
    LOGIN["ev"].clear()
    with LOCK:
        STATE["need_login"] = True
    set_status(title or "請登入群益", ok=False, error=err)
    while not LOGIN["ev"].is_set():
        s.pump(0.3)
        if SHUTDOWN.is_set():
            raise SystemExit(0)
    with LOCK:
        STATE["need_login"] = False
    out = (LOGIN["uid"], LOGIN["pwd"])
    remember = LOGIN["remember"]
    LOGIN.update(uid="", pwd="")
    return out, remember


def tw_session(code: str, now: dt.datetime) -> bool:
    """國內商品現在是不是交易時段：股票／指數 09:00–13:30；期貨日盤 08:45–13:45、夜盤 15:00–05:00。"""
    t = now.hour * 60 + now.minute
    if code[:1].isdigit() or code in ("TSEA", "OTCA"):
        return now.weekday() < 5 and 9 * 60 <= t <= 13 * 60 + 30
    day = now.weekday() < 5 and 8 * 60 + 45 <= t <= 13 * 60 + 45
    night = (now.weekday() < 5 and t >= 15 * 60) or (0 < now.weekday() <= 5 and t <= 5 * 60)
    return day or night


def run() -> int:
    from hints import dll_path, hint
    from skcom_base import SkcomError, SkcomSession, credentials_from_env, real_price
    import kline

    if not os.path.exists(dll_path()):
        set_status("找不到群益 API 元件", ok=False, error="請先完成群益 API 串接（學員包），或改用「模擬模式」示範。")
        return idle_until_logout()
    try:
        creds: Optional[tuple] = credentials_from_env()
        saved = True
    except SystemExit:
        creds, saved = None, False
    remember = True
    eng = kline.ENGINE

    with SkcomSession(dll_path(), log_dir=str(HERE / "CapitalLog"), authority=0, need_order=True,
                      need_quote=True, need_osquote=True) as s:
        s.on("quote.OnNotifyKLineData", eng.on_data)
        s.on("quote.OnKLineComplete", eng.on_complete)
        err, title, fails = "", "", 0
        while True:
            if creds is None:
                creds, remember = wait_login(s, err, title)
                saved = False
            set_status("登入群益中…")
            try:
                s.login(creds[0], creds[1])
                break
            except SkcomError as e:
                fails += 1
                title, err = "登入失敗（代碼 %s）" % e.code, hint(e.code)
                creds = None
                if e.code in (307, 9997, 5019) or fails >= 4:
                    set_status(title, ok=False, error=err + "（為了避免密碼被鎖，請先關掉黑色視窗，確認帳密後再開）")
                    return idle_until_logout()
                s.pump(5.0)
        if not saved and remember:
            save_credentials(creds[0], creds[1])
        uid = creds[0]
        creds = None
        with LOCK:
            STATE.update(logged_in=True, uid=mask_id(uid))

        # ---------------- 交易帳號（只在記憶體；網頁只看到遮過的）
        ts_acc: List[str] = []
        tf_acc: List[str] = []
        of_acc: List[str] = []
        cert_ok = [False]
        try:
            s.init_order()
            try:
                s.read_cert()            # 查庫存、下單前都要先驗憑證
                cert_ok[0] = True
            except Exception as e:   # noqa: BLE001
                log.warning("憑證驗章失敗：%s", getattr(e, "code", type(e).__name__))
            for a in s.get_accounts(3.0):
                m = str(a.get("market", "")).upper()[:2]
                if m == "TS":
                    ts_acc.append(a["full_account"])
                elif m == "TF":
                    tf_acc.append(a["full_account"])
                elif m == "OF":
                    of_acc.append(a["full_account"])
            s.accounts = []
        except Exception as e:   # noqa: BLE001
            log.warning("查交易帳號失敗：%s %s", type(e).__name__, getattr(e, "code", ""))
        has = {"stock": bool(ts_acc), "fut": bool(tf_acc)}
        with LOCK:
            STATE["accounts"] = {"stock": [mask_acc(a) for a in ts_acc], "fut": [mask_acc(a) for a in tf_acc]}
        log.info("交易帳號：證券 %d 個、期貨 %d 個", len(ts_acc), len(tf_acc))

        # ---------------- 庫存回報
        inv_buf: Dict[str, Any] = {"stock": [], "fut": [], "_pending": True}
        inv_done: Dict[str, bool] = {"stock": True, "fut": True}
        inv_left: Dict[str, int] = {"stock": 0, "fut": 0}

        def _end(k: str) -> None:
            inv_left[k] -= 1
            if inv_left[k] <= 0:
                inv_done[k] = True

        def on_bal(data) -> None:
            line = str(data)
            if line.startswith("##"):
                _end("stock")
            else:
                inv_buf["stock"].append(line)

        def on_oi(data) -> None:
            line = str(data)
            if line.startswith("##") or line.startswith("001,"):
                _end("fut")
            else:
                inv_buf["fut"].append(line)
        s.on("order.OnRealBalanceReport", on_bal)
        s.on("order.OnOpenInterest", on_oi)

        # ---------------- 國內報價
        last_quote: Dict[str, float] = {}

        def on_quote(market_no, index) -> None:
            last_quote["stock" if str(market_no).strip() in ("0", "1", "4") else "fut"] = time.time()
        s.on("quote.OnNotifyQuoteLONG", on_quote)

        def on_conn(kind, code) -> None:
            k = int(kind)
            if k in (3002, 3021, 3022, 3033):
                s.quote_stocks_ready = False
                log.warning("國內報價斷線（事件 %s）", k)
        s.on("quote.OnConnection", on_conn)

        def connect() -> bool:
            for n in range(3):
                set_status("連線群益報價主機（第 %d 次）…" % (n + 1))
                try:
                    s.enter_quote_monitor()
                except SkcomError as e:
                    set_status("報價連線失敗", ok=False, error="代碼 %s：%s" % (e.code, hint(e.code)))
                    s.pump(5)
                    continue
                if s.wait_quote_ready(40):
                    s.pump(1.0)
                    return True
                s.try_call("LeaveMonitor", s.quote.SKQuoteLib_LeaveMonitor)
                s.pump(5)
            return False

        if not connect():
            set_status("連不上群益報價（會每 30 秒自動重試）", ok=False, error="請先關掉策略王和其他群益看盤程式。")
        else:
            set_status("已連線群益", ok=True)
            eng.ready = True

        products = {"stock": False, "fut": False}

        def check_products() -> None:
            for k, code in (("stock", "2330"), ("fut", "TX00")):
                st, rc = s.get_stock(code)
                products[k] = rc == 0 and bool(getattr(st, "bstrStockNo", ""))
        check_products()

        # ---------------- 成交明細、分時（逐筆）：page 0 加權、1 櫃買、2 目前選的商品
        tick_map: Dict[tuple, tuple] = {}      # (market, index) → (code, 小數位)

        def map_code(code: str) -> None:
            try:
                st, rc = s.get_stock(code)
                if rc == 0 and getattr(st, "bstrStockNo", ""):
                    mk = getattr(st, "bstrMarketNo", None)        # SKSTOCKLONG 是 bstrMarketNo（字串）
                    if mk in (None, ""):
                        mk = getattr(st, "sMarketNo", 0)
                    tick_map[(int(str(mk).strip() or 0), int(st.nStockIdx))] = (code, int(st.sDecimal))
            except Exception as e:   # noqa: BLE001
                log.warning("成交明細 %s 對照失敗：%s", code, e)

        def on_tick(market_no, index, ptr, date, hms, ms, bid, ask, close, qty, simulate) -> None:
            if simulate:
                return
            hit = tick_map.get((int(market_no), int(index)))
            if not hit:
                return
            code, dec = hit
            d, t = str(int(date)), int(hms)
            if len(d) != 8:
                return
            f = 10 ** dec
            p = close / f
            side = "B" if ask and close >= ask else "S" if bid and close <= bid else ""
            ts = tw_ts(dt.datetime(int(d[:4]), int(d[4:6]), int(d[6:]), t // 10000, t // 100 % 100))
            add_tick(code, ts, "%02d:%02d:%02d" % (t // 10000, t // 100 % 100, t % 100), p, float(qty), side, True)
        s.on("quote.OnNotifyTicksLONG", on_tick)
        s.on("quote.OnNotifyHistoryTicksLONG", on_tick)

        def sub_ticks(code: str, page: int) -> None:
            map_code(code)
            try:
                s.subscribe_ticks(code, page=page)
            except SkcomError as e:
                log.warning("成交明細 %s 訂閱失敗：%s", code, e.code)

        def ticks_init() -> None:
            for i, (c, _) in enumerate(INDEX):
                sub_ticks(c, i)
            if FOCUS["code"]:
                sub_ticks(FOCUS["code"], 2)

        # ---------------- 海期報價（小那斯達克、小 S&P、小道瓊、小羅素＋自選的海期）
        os_state = {"tried": 0.0, "fails": 0, "sub": ""}
        os_seen: Dict[str, float] = {}

        def os_codes() -> List[str]:
            return list(dict.fromkeys([c for c, _ in INTL] + [c for c in CFG["watch"] if kind_of(c) == "os"]))

        def os_match(ex: str, no: str) -> Optional[str]:
            for c in os_codes():
                e, r = c.split(",")
                root = r.rstrip("0") if r.endswith("0000") else r
                if e == ex and (no == r or (no.startswith(root) and no[len(root):].isdigit())):
                    return c
            return None

        def on_os_quote(index) -> None:
            try:
                st = s.sk.SKFOREIGN_9LONG()
                res = s.osquote.SKOSQuoteLib_GetStockByIndexNineDigitLONG(int(index), st)
                st, rc = (res[0], int(res[-1])) if isinstance(res, (tuple, list)) else (st, int(res))
                if rc != 0:
                    return
                code = os_match(str(st.bstrExchangeNo).strip(), str(st.bstrStockNo).strip())
                if not code:
                    return
                d = int(st.sDecimal)
                p = lambda v: real_price(v, d) if v else None    # noqa: E731
                now = dt.datetime.now()
                name = dict(INTL).get(code) or str(st.bstrStockName).strip()
                row = quote_row(code, name, p(st.nClose), p(st.nRef), p(st.nOpen), p(st.nHigh), p(st.nLow),
                                int(st.nTQty), now, p(st.nBid), p(st.nAsk), "os")
                put_quote(row)
                update_bar(code, row["last"], row["vol"], now)
                os_seen[code] = time.time()
            except Exception as e:   # noqa: BLE001
                log.debug("海期報價解析：%s", e)
        s.on("osquote.OnNotifyQuoteLONG", on_os_quote)

        def os_subscribe(force: bool = False) -> None:
            sub = "#".join(os_codes())
            if force or sub != os_state["sub"]:
                rc = s.try_call("SKOSQuoteLib_RequestStocks", s.osquote.SKOSQuoteLib_RequestStocks, 1, sub)
                if rc == 0:
                    os_state["sub"] = sub

        def os_connect() -> None:
            os_state["tried"] = time.time()
            set_light("os", "warn", "海期：連線中…")
            try:
                s.enter_osquote_monitor()
            except SkcomError as e:
                set_light("os", "bad", "海期：連線失敗（代碼 %s）%s" % (e.code, hint(e.code)))
                os_state["fails"] += 1
                return
            if s.wait_osquote_ready(25):
                s.pump(1.0)
                os_subscribe(force=True)
                os_state["fails"] = 0
                set_light("os", "ok", "海期：已連線")
            else:
                os_state["fails"] += 1
                s.try_call("LeaveMonitor", s.osquote.SKOSQuoteLib_LeaveMonitor)
                set_light("os", "bad", "海期：連不上（可能沒有海期帳戶或還沒簽海期 API 聲明書），稍後自動重試")
        os_connect()

        # ---------------- 燈號
        def lights() -> None:
            now, n = time.time(), dt.datetime.now()
            wd, t = n.weekday() < 5, n.time()
            hours = {"stock": wd and dt.time(9, 0) <= t <= dt.time(13, 30),
                     "fut": (wd and dt.time(8, 45) <= t <= dt.time(13, 45)) or t >= dt.time(15, 0) or t <= dt.time(5, 0)}
            for k, name in (("stock", "證券"), ("fut", "期貨")):
                age = now - last_quote[k] if k in last_quote else None
                if not s.quote_stocks_ready:
                    set_light(k, "bad", "%s：斷線（自動重連中，已重連 %d 次）" % (name, STATE["reconnects"]["tw"]))
                elif not has[k]:
                    set_light(k, "off", "%s：這個身分證沒有群益%s戶" % (name, name))
                elif not products[k]:
                    set_light(k, "bad", "%s：API 還沒開通（同意書／聲明書未簽或審核中）" % name)
                elif age is not None and age < 120:
                    set_light(k, "ok", "%s：連線正常（%s 收到報價）" % (name, time.strftime("%H:%M:%S", time.localtime(last_quote[k]))))
                elif hours[k]:
                    set_light(k, "warn", "%s：已連線，但盤中超過 2 分鐘沒收到報價" % name)
                else:
                    set_light(k, "ok", "%s：已連線（非交易時段）" % name)
            if getattr(s, "osquote_connected", False):
                last = max(os_seen.values()) if os_seen else 0
                set_light("os", "ok", "海期：連線正常" + ("（%s 收到報價）" % time.strftime("%H:%M:%S", time.localtime(last)) if last else "（等報價）"))
            elif STATE["lights"]["os"]["level"] == "ok":
                set_light("os", "bad", "海期：斷線（自動重連中）")

        # ---------------- 國內訂閱與讀報價
        sub_str = [""]

        def tw_codes() -> List[str]:
            inv = [r["code"] for r in STATE["inv_stock"]] + [r.get("qcode") for r in STATE["inv_fut"] if r.get("qcode")]
            extra = [FOCUS["code"]] if FOCUS["code"] and kind_of(FOCUS["code"]) == "tw" else []
            return list(dict.fromkeys([c for c in CFG["watch"] if kind_of(c) == "tw"] + inv + extra + [c for c, _ in INDEX]))[:95]

        def subscribe() -> None:
            sub = ",".join(tw_codes())
            if sub and sub != sub_str[0]:
                try:
                    s.subscribe_stocks(sub, page=1)
                    sub_str[0] = sub
                except SkcomError as e:
                    set_status("報價訂閱失敗（代碼 %s）" % e.code, ok=False, error=hint(e.code))

        def read_quotes() -> None:
            now = dt.datetime.now()
            out = {}
            for c in tw_codes():
                st, rc = s.get_stock(c)
                if rc != 0 or not getattr(st, "bstrStockNo", ""):
                    continue
                d = int(st.sDecimal)
                p = lambda v: real_price(v, d) if v else None    # noqa: E731
                row = quote_row(c, str(st.bstrStockName).strip(), p(st.nClose), p(st.nRef), p(st.nOpen),
                                p(st.nHigh), p(st.nLow), int(st.nTQty), now, p(st.nBid), p(st.nAsk), "tw")
                out[c] = row
                if tw_session(c, now):          # 收盤後的盤後／試撮量不要畫成一根新 K 棒
                    update_bar(c, row["last"], row["vol"], now)
            with LOCK:
                for c, row in out.items():
                    STATE["quotes"][c] = row
                for r in STATE["inv_stock"]:
                    q = out.get(r["code"])
                    if q and q["last"]:
                        r.update(last=q["last"], ref=q["ref"], value=r["qty"] * q["last"],
                                 day_pnl=r["qty"] * (q["last"] - q["ref"]) if q["ref"] else None,
                                 pnl=r["qty"] * (q["last"] - r["cost"]) if r.get("cost") else r.get("pnl"))
                for r in STATE["inv_fut"]:
                    q = out.get(r.get("qcode") or "")
                    if q and q["last"]:
                        r["last"] = q["last"]
                        if r.get("point"):
                            r["pnl"] = (q["last"] - r["avg"]) * (1 if r["side"] == "多" else -1) * r["qty"] * r["point"]

        # ---------------- 庫存
        def ask_inventory() -> None:
            for k, accs, name, fn, extra in (("stock", ts_acc, "GetRealBalanceReport", s.order.GetRealBalanceReport, ()),
                                             ("fut", tf_acc, "GetOpenInterestGW", s.order.GetOpenInterestGW, (1,))):
                if not accs or not inv_done[k]:
                    continue
                inv_buf[k], inv_done[k], inv_left[k] = [], False, 0
                for a in accs:
                    rc = -1
                    for _ in range(3):
                        rc = s.try_call(name, fn, uid, a, *extra)
                        if rc != 1019:
                            break
                        s.pump(1.0)
                    if rc == 0:
                        inv_left[k] += 1
                        t0 = time.time()
                        while inv_left[k] > 0 and time.time() - t0 < 5:
                            s.pump(0.1)
                inv_done[k], inv_left[k] = True, 0
            inv_buf["_pending"] = True

        def name_of(code: str) -> tuple:
            st, rc = s.get_stock(code)
            if rc == 0 and getattr(st, "bstrStockNo", ""):
                d = int(st.sDecimal)
                return str(st.bstrStockName).strip(), real_price(st.nClose, d) if st.nClose else None, \
                    real_price(st.nRef, d) if st.nRef else None
            return "", None, None

        def build_inventory() -> None:
            stk = []
            for line in inv_buf["stock"]:
                f = [x.strip() for x in line.split(",")]
                if len(f) < 15 or not f[0]:
                    continue
                try:
                    qty = int(float(f[14] or 0))
                except ValueError:
                    continue
                if qty <= 0:
                    continue
                kind = {"T": "現股", "C": "融資", "L": "融券"}.get(f[1], f[1])
                name, last, ref = name_of(f[0])
                stk.append({"code": f[0], "name": name, "kind": kind, "qty": qty, "last": last, "ref": ref,
                            "value": qty * last if last else None,
                            "day_pnl": qty * (last - ref) if (last and ref) else None})
            fut = []
            for line in inv_buf["fut"]:
                f = [x.strip() for x in line.split(",")]
                if len(f) < 7 or not f[2]:
                    continue
                try:
                    qty, avg = int(float(f[4] or 0)), float(f[6] or 0)
                except ValueError:
                    continue
                if qty <= 0:
                    continue
                prod, ocode = f[2], (f[10] if len(f) > 10 else "")
                qcode, name, last = "", "", None
                for cand in [ocode, prod, FUT_QUOTE.get(prod[:3], ""), prod[:3] + "00", prod[:2] + "00"]:
                    if cand:
                        nm, lp, _ = name_of(cand)
                        if nm:
                            qcode, name, last = cand, nm, lp
                            break
                pt = FUT_POINT.get(prod[:3])
                if pt is None and len(prod) >= 3 and prod[2] == "F" and name:
                    pt = 100 if name.startswith("小") else 2000      # 股票期貨：小型 100 股、一般 2000 股
                sign = 1 if f[3].upper().startswith("B") else -1
                fut.append({"code": prod, "qcode": qcode, "name": name or prod, "side": "多" if sign > 0 else "空",
                            "qty": qty, "avg": avg, "last": last, "point": pt,
                            "pnl": (last - avg) * sign * qty * pt if (last and pt) else None})
            msg = []
            if not ts_acc:
                msg.append("沒有證券戶")
            if not tf_acc:
                msg.append("沒有期貨戶")
            with LOCK:
                STATE.update(inv_stock=stk, inv_fut=fut, inv_at=time.time(), inv_msg="、".join(msg))

        def baselines(codes: List[str]) -> None:
            """背景：抓日 K 算 5 日均量、近 N 日最高（爆量、創新高用）。"""
            today = dt.date.today().isoformat()
            for c in codes:
                if c in BASE or kind_of(c) != "tw":
                    continue
                try:
                    rows = [r for r in kline.daily(c, years=1) if r["date"] < today]
                except Exception as e:   # noqa: BLE001
                    log.warning("日 K %s 失敗：%s", c, e)
                    continue
                if len(rows) >= 5:
                    BASE[c] = {"avg5": sum(r["v"] for r in rows[-5:]) / 5,
                               "highs": {n: max(r["h"] for r in rows[-n:]) for n in (5, 10, 20, 60) if len(rows) >= n},
                               "closes": [r["c"] for r in rows[-60:]]}

        # ---------------- 成交回報（給圖上標進出場）：今天＋T+1 盤
        def get_fills() -> Dict[str, Any]:
            import trades
            rows, raw_n, notes = [], 0, []
            get_fills.called = False
            codes_msg = {"M003": "查無資料"}
            for mk, accs in (("證券", ts_acc), ("期貨", tf_acc), ("海期", of_acc)):
                for a in accs:
                    for fmt_ in (1, 5):
                        if raw_n >= 0 and (rows or notes or getattr(get_fills, "called", False)):
                            s.pump(5.5)          # 群益規定：查詢之間要隔 5 秒，不然回 M999
                        get_fills.called = True
                        try:
                            raw = s.order.GetFulfillReport(uid, a, fmt_)
                        except Exception as e:   # noqa: BLE001
                            notes.append("%s %s：%s" % (mk, mask_acc(a), type(e).__name__))
                            continue
                        raw = raw if isinstance(raw, str) else str(raw)
                        raw_n += len(raw)
                        safe = raw.replace(a, mask_acc(a)).replace(a[-7:], "***")
                        log.info("成交回報 %s %s 格式%d：%d 字，前段：%s", mk, mask_acc(a), fmt_, len(raw), safe[:300])
                        try:
                            (DATA / ("fills_raw_%s_%d.txt" % (mk, fmt_))).write_text(safe, "utf-8")
                        except Exception:   # noqa: BLE001
                            pass
                        head = raw.strip()[:4]
                        if head in ("M003", "M999") or (head.startswith("M") and len(raw.strip()) < 60):
                            notes.append("%s%s：%s" % (mk, "（T+1）" if fmt_ == 5 else "", codes_msg.get(head, raw.strip()[:40])))
                            continue
                        rows += trades.parse_api(raw, mk)
            if not (ts_acc or tf_acc or of_acc):
                notes.append("沒有交易帳號")
            return {"rows": rows, "notes": notes, "raw": raw_n}

        # ---------------- 下單（每筆都是網頁確認後才進來）
        def send_order(o: Dict[str, Any]) -> Dict[str, Any]:
            if not cert_ok[0]:
                try:
                    s.read_cert()
                    cert_ok[0] = True
                except Exception as e:   # noqa: BLE001
                    return {"ok": False, "msg": "憑證驗章失敗（代碼 %s），不能下單" % getattr(e, "code", "?")}
            accs = tf_acc if o["fut"] else ts_acc
            acc = accs[o["acc"]]
            if o["fut"]:
                fo = s.sk.FUTUREORDER()
                fo.bstrFullAccount = acc
                fo.bstrStockNo = o["code"]
                fo.sBuySell = 0 if o["side"] == "B" else 1
                fo.sDayTrade = 0
                fo.sNewClose = 2                       # 自動（新倉／平倉由主機判斷）
                fo.nQty = o["qty"]
                fo.sReserved = 0
                if o["ptype"] == "MKT":
                    fo.sTradeType, fo.bstrPrice = 1, "M"     # 市價只能 IOC
                else:
                    fo.sTradeType, fo.bstrPrice = 0, o["price"]
                res = s.order.SendFutureOrderCLR(uid, False, fo)
            else:
                so = s.sk.STOCKORDER()
                so.bstrFullAccount = acc
                so.bstrStockNo = o["code"]
                so.sPrime, so.sPeriod, so.sFlag = 0, 0, 0     # 上市櫃、盤中、現股
                so.sBuySell = 0 if o["side"] == "B" else 1
                so.nQty = o["qty"]
                if o["ptype"] == "MKT":
                    so.bstrPrice, so.nTradeType, so.nSpecialTradeType = "0", 1, 1   # 市價 IOC
                else:
                    so.bstrPrice, so.nTradeType, so.nSpecialTradeType = o["price"], 0, 2   # 限價 ROD
                res = s.order.SendStockOrder(uid, False, so)
            msg, code = s._split_result(res)
            code = int(code or 0)
            if code == 0:
                return {"ok": True, "msg": "群益已收單：%s" % (msg or ""), "acc": mask_acc(acc)}
            return {"ok": False, "msg": "群益回 %s：%s %s" % (code, s.message(code), msg or ""), "acc": mask_acc(acc)}

        # ---------------- 主迴圈
        subscribe()
        ticks_init()
        threading.Thread(target=baselines, args=(list(CFG["watch"]),), daemon=True).start()
        ask_inventory()
        last_read = last_inv = last_ka = last_light = 0.0
        down_since = 0.0
        while not LOGOUT.is_set() and not SHUTDOWN.is_set():
            s.pump(0.05)
            eng.tick(s)
            now = time.time()
            if inv_done["stock"] and inv_done["fut"] and inv_buf.get("_pending"):
                build_inventory()
                inv_buf["_pending"] = False
                subscribe()
            if now - last_read >= 1.0:
                last_read = now
                if s.quote_stocks_ready:
                    read_quotes()
                eval_alerts()
            if now - last_light >= 2.0:
                last_light = now
                if not all(products.values()) and int(now) % 10 == 0:
                    check_products()
                lights()
            if now - last_ka >= 15:
                last_ka = now
                try:
                    s.quote.SKQuoteLib_RequestServerTime()
                except Exception:   # noqa: BLE001
                    pass
                # 斷線自動重連：國內
                if not s.quote_stocks_ready:
                    eng.ready = False
                    if not down_since:
                        down_since = now
                    if now - down_since >= 15:
                        with LOCK:
                            STATE["reconnects"]["tw"] += 1
                        log.warning("國內報價自動重連（第 %d 次）", STATE["reconnects"]["tw"])
                        s.try_call("LeaveMonitor", s.quote.SKQuoteLib_LeaveMonitor)
                        if connect():
                            eng.ready = True
                            down_since = 0.0
                            sub_str[0] = ""
                            subscribe()
                            ticks_init()
                            set_status("已重新連上群益", ok=True)
                        else:
                            set_status("網路或群益主機斷線，自動重連中…", ok=False, error="不用重開程式，連上後會自己恢復。")
                # 斷線自動重連：海期（失敗越多次隔越久，最多 5 分鐘）
                if not getattr(s, "osquote_connected", False):
                    wait = min(60 * (os_state["fails"] + 1), 300)
                    if now - os_state["tried"] >= wait:
                        with LOCK:
                            STATE["reconnects"]["os"] += 1
                        os_connect()
            if now - last_inv >= 60:
                last_inv = now
                ask_inventory()
            try:
                while True:
                    cmd = CMD.get_nowait()
                    if cmd[0] == "resub":
                        subscribe()
                        if getattr(s, "osquote_connected", False):
                            os_subscribe()
                        threading.Thread(target=baselines, args=(list(CFG["watch"]),), daemon=True).start()
                    elif cmd[0] == "inv":
                        ask_inventory()
                    elif cmd[0] == "focus":
                        code = cmd[1]
                        if kind_of(code) == "tw" and code != FOCUS["code"]:
                            FOCUS["code"] = code
                            subscribe()
                            sub_ticks(code, 2)
                            threading.Thread(target=baselines, args=([code],), daemon=True).start()
                    elif cmd[0] == "fills":
                        holder = cmd[1]
                        try:
                            holder["res"] = get_fills()
                        except Exception as e:   # noqa: BLE001
                            log.exception("查成交回報出錯")
                            holder["res"] = {"rows": [], "notes": ["程式出錯：%s" % type(e).__name__], "raw": 0}
                        holder["ev"].set()
                    elif cmd[0] == "order":
                        holder = cmd[2]
                        try:
                            holder["res"] = send_order(cmd[1])
                        except Exception as e:   # noqa: BLE001
                            log.exception("下單出錯")
                            holder["res"] = {"ok": False, "msg": "程式出錯：%s（請到群益確認委託狀態）" % type(e).__name__}
                        log.info("下單結果：%s", holder["res"]["msg"])
                        holder["ev"].set()
            except queue.Empty:
                pass
    return 0 if SHUTDOWN.is_set() else RESTART_CODE


def real_bars(code: str, res: str, days: int = 3) -> List[dict]:
    import kline
    if kind_of(code) != "tw":
        return []
    if res == "D":
        rows = kline.daily(code, years=1)
        return [{"time": r["date"], "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"], "v": r["v"]} for r in rows]
    return kline.minutes(code, days=max(3, days))
