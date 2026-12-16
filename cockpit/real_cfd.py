"""real_cfd.py — 群益美股 CFD（TE API）：登入頁、連線燈號、七巨頭盤前／盤中漲跌、自選 CFD 報價、K 線、斷線自動重連。

注意（群益 TE API 規則）：
- 一個帳號只能一條連線：同帳號的 cfd_desk、quote_server、CFD_SPX500_daily（06:30）會被踢或踢掉這裡。
- 一定要登出再結束（直接關掉不登出會鎖帳號約 12 小時）；登出後同一個程式 3 分鐘內不能再登入（304）。
- 帳密只存 Windows 認證管理員（cfte_cfd），不寫檔、不寫記錄。
- 這裡只看報價，不下 CFD 單。
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import socket
import sys
import threading
import time
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from core import (BARS, CFD_CMD, CFD_LOGIN, CFG, HERE, LOCK, MAG7, SHUTDOWN, STATE, put_quote, quote_row, set_light,
                  update_bar)

log = logging.getLogger("cfd")
CFD_DIR = HERE / "cfd"
SERVICE = "cfte_cfd"
class _USEastern(dt.tzinfo):
    """沒有 tzdata 時的美東時間（夏令：3 月第 2 個週日 02:00 ～ 11 月第 1 個週日 02:00）。"""
    @staticmethod
    def _sun(y: int, m: int, n: int) -> dt.datetime:
        d = dt.datetime(y, m, 1)
        d += dt.timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))
        return d.replace(hour=2)

    def dst(self, d):
        if d is None:
            return dt.timedelta(0)
        n = d.replace(tzinfo=None)
        return dt.timedelta(hours=1) if self._sun(n.year, 3, 2) <= n < self._sun(n.year, 11, 1) else dt.timedelta(0)

    def utcoffset(self, d):
        return dt.timedelta(hours=-5) + self.dst(d)

    def tzname(self, d):
        return "EDT" if self.dst(d) else "EST"

    def fromutc(self, d):
        std = d.replace(tzinfo=None) - dt.timedelta(hours=5)          # 先換成美東標準時間
        on = self._sun(std.year, 3, 2) <= std < self._sun(std.year, 11, 1) - dt.timedelta(hours=1)
        return (std + dt.timedelta(hours=1 if on else 0)).replace(tzinfo=self)


try:
    NY = ZoneInfo("America/New_York")
except Exception:   # noqa: BLE001  Windows 沒裝 tzdata 套件時
    NY = _USEastern()
TPE = 8 * 3600
BUSY_PORTS = (8770, 8771)          # cfd_desk、quote_server（同一個 CFD 帳號）
MAG = {}                           # 代碼 → 七巨頭狀態
HIST_CALLS: List[float] = []       # get_history_bar 每分鐘 60 次


def _cfd_state(**kw) -> None:
    with LOCK:
        STATE["cfd"].update(kw)


def us_phase(now_ny: Optional[dt.datetime] = None) -> str:
    n = now_ny or dt.datetime.now(NY)
    if n.weekday() >= 5:
        return "休市"
    t = n.time()
    if dt.time(4, 0) <= t < dt.time(9, 30):
        return "盤前"
    if dt.time(9, 30) <= t < dt.time(16, 0):
        return "盤中"
    if dt.time(16, 0) <= t < dt.time(20, 0):
        return "盤後"
    return "休市"


def port_busy(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def saved_creds() -> Optional[tuple]:
    try:
        import keyring
        uid, pwd = keyring.get_password(SERVICE, "id"), keyring.get_password(SERVICE, "password")
        return (uid, pwd) if uid and pwd else None
    except Exception:   # noqa: BLE001
        return None


def save_creds(uid: str, pwd: str) -> None:
    try:
        import keyring
        keyring.set_password(SERVICE, "id", uid)
        keyring.set_password(SERVICE, "password", pwd)
        log.info("已記住美股 CFD 帳密（Windows 認證管理員 %s）", SERVICE)
    except Exception as e:   # noqa: BLE001
        log.warning("沒辦法記住 CFD 帳密：%s", type(e).__name__)


def forget_creds() -> None:
    try:
        import keyring
        for k in ("id", "password"):
            try:
                keyring.delete_password(SERVICE, k)
            except Exception:   # noqa: BLE001
                pass
    except ImportError:
        pass


def wait_web_login(msg: str) -> Optional[tuple]:
    CFD_LOGIN["ev"].clear()
    CFD_LOGIN["skip"] = False
    _cfd_state(need_login=True, status=msg or "請登入群益美股 CFD", logged_in=False)
    set_light("cfd", "off", "美股 CFD：" + (msg or "未登入（可在上方按「登入美股 CFD」）"))
    while not CFD_LOGIN["ev"].wait(0.5):
        if SHUTDOWN.is_set():
            return None
    _cfd_state(need_login=False)
    if CFD_LOGIN["skip"]:
        return None
    out = (CFD_LOGIN["uid"], CFD_LOGIN["pwd"])
    if CFD_LOGIN["remember"]:
        save_creds(*out)
    CFD_LOGIN.update(uid="", pwd="")
    return out


class CfdLink:
    """一條 TE 連線：連線 → 憑證 → 登入 → 帳戶 → 訂閱。"""

    def __init__(self, creds: tuple) -> None:
        sys.path.insert(0, str(CFD_DIR))
        import cfte_messages as msg   # noqa: F401
        from cfte_client import CfteSession
        self.msg = msg
        self.creds = creds
        os.chdir(CFD_DIR)             # SDK 用目前資料夾找 DLL 與 logs；設定檔要用相對路徑（中文絕對路徑會失敗）
        from cfte_cli import tcp_precheck
        try:
            tcp_precheck("./client.config.toml")
        except SystemExit as e:
            raise RuntimeError("連不到群益 CFD 主機（網路斷了或主機維護）") from e
        self.s = CfteSession("./client.config.toml")
        self.qa = 0
        self.ids: Dict[str, int] = {}
        self.names: Dict[int, str] = {}
        self.subs: set = set()
        self.q: "list" = []
        self.qlk = threading.Lock()

    def open(self) -> None:
        s, (uid, pwd) = self.s, self.creds
        s.__enter__()
        s.connect(timeout=30)
        try:
            s.ensure_cert(uid, pwd, renew_before_days=7, otp_provider=None)
        except Exception as e:   # noqa: BLE001
            why = str(e).strip()[:80] or type(e).__name__
            if "otp" in why.lower() or "cert" in why.lower() or "憑證" in why:
                raise RuntimeError("CFD 憑證要重新申請／展期（需要簡訊 OTP），請先用 cfd_bot 的工具完成：%s" % why) from e
            # 剛登出 3 分鐘內再登入，群益也會在這一步拒絕：不要誤報成憑證過期
            raise RuntimeError("CFD 主機暫時拒絕登入（剛登出的話請等 3 分鐘再按「登入美股 CFD」）：%s" % why) from e
        s.login(uid, pwd)
        accounts = (s.request(self.msg.get_accounts()).get("d") or {}).get("accounts") or []
        live = [a for a in accounts if a.get("type") == "live" and a.get("status") == "ACTIVE"]
        act = live or [a for a in accounts if a.get("status") == "ACTIVE"]
        if not act:
            raise RuntimeError("沒有可用的 CFD 交易帳戶（ACTIVE）")
        self.qa = int(act[0]["id"])
        env = s.request(self.msg.get_instruments(self.qa))
        for i in (env.get("d") or {}).get("instruments") or []:
            self.ids[i["name"]] = int(i["tradableInstrumentId"])
        self.names = {v: k for k, v in self.ids.items()}
        s.add_stream_handler(self._on_stream)
        log.info("美股 CFD 已登入，商品 %d 檔", len(self.ids))

    def _on_stream(self, obj: Dict[str, Any]) -> None:
        if obj.get("st") == "level1":                # SDK 的執行緒：只排進佇列，不做事
            with self.qlk:
                self.q.append(obj.get("d") or {})

    def drain(self) -> List[dict]:
        with self.qlk:
            out, self.q = self.q, []
        return out

    def subscribe(self, codes: List[str]) -> None:
        want = [c for c in codes if c in self.ids][:20]          # 一條連線最多 20 檔
        for c in list(self.subs):
            if c not in want:
                try:
                    self.s.subscribe_and_wait(self.msg.unsubscribe_quotes(self.ids[c], self.qa, "level1"), timeout=8)
                except Exception:   # noqa: BLE001
                    pass
                self.subs.discard(c)
        for c in want:
            if c not in self.subs:
                try:
                    self.s.subscribe_and_wait(self.msg.subscribe_quotes(self.ids[c], self.qa, "level1"), timeout=8)
                    self.subs.add(c)
                except Exception as e:   # noqa: BLE001
                    log.warning("CFD 訂閱 %s 失敗：%s", c, e)
        missing = [c for c in codes if c not in self.ids]
        if missing:
            log.warning("CFD 商品檔找不到：%s", "、".join(missing))

    def snapshot(self, code: str) -> Optional[dict]:
        try:
            raw = self.s.request_raw(self.msg.get_quotes(self.qa, self.ids[code]), timeout=8)
            return (raw.get("data") or {}).get("d") or None
        except Exception:   # noqa: BLE001
            return None

    def history(self, code: str, res: str, days: float) -> List[dict]:
        now = time.time()
        HIST_CALLS[:] = [t for t in HIST_CALLS if now - t < 60]
        if len(HIST_CALLS) >= 55:
            raise RuntimeError("CFD 歷史 K 線每分鐘最多 60 次，請稍等")
        HIST_CALLS.append(now)
        ms = int(now * 1000)
        raw = self.s.request_raw(self.msg.get_history_bar(self.qa, self.ids[code], res, ms - int(days * 86400_000), ms),
                                 timeout=60)
        rows = ((raw.get("data") or {}).get("d") or {}).get("barDetails") or []
        seen, out = set(), []
        for b in sorted(rows, key=lambda b: b["t"]):
            t = int(b["t"]) // 1000
            if t in seen:
                continue
            seen.add(t)
            out.append({"t": t, "o": float(b["o"]), "h": float(b["h"]), "l": float(b["l"]), "c": float(b["c"]),
                        "v": float(b.get("v") or 0)})
        return out

    @property
    def alive(self) -> bool:
        try:
            return bool(self.s.is_connected)
        except Exception:   # noqa: BLE001
            return False

    def close(self, logout: bool = True) -> None:
        try:
            if logout and self.s.logged_in and self.s.is_connected:
                self.s.logout()
                log.info("美股 CFD 已登出")
        except Exception as e:   # noqa: BLE001
            log.warning("CFD 登出失敗：%s", e)
        try:
            self.s.close()
        except Exception:   # noqa: BLE001
            pass


def cfd_codes() -> List[str]:
    return list(dict.fromkeys([c for c, _ in MAG7] + [c for c in CFG["watch"] if c.endswith(".US")]))


def load_mag7(link: CfdLink) -> None:
    """昨收（日 K）＋今天盤前最後一價（1 分 K），開程式時抓一次。"""
    today_ny = dt.datetime.now(NY).date()
    for code, name in MAG7:
        m = MAG.setdefault(code, {"code": code, "name": name})
        if code not in link.ids:
            m["err"] = "商品檔沒有"
            continue
        try:
            days = link.history(code, "1D", 12)
            prev = [b for b in days if dt.datetime.fromtimestamp(b["t"], NY).date() < today_ny]
            if prev:
                m["prev"] = prev[-1]["c"]
            mins = link.history(code, "1m", 1.2)
            pre = [b for b in mins if dt.datetime.fromtimestamp(b["t"], NY).date() == today_ny
                   and dt.time(4, 0) <= dt.datetime.fromtimestamp(b["t"], NY).time() < dt.time(9, 30)]
            if pre:
                m["pre_last"] = pre[-1]["c"]
            bars = BARS.setdefault(code, {})
            for b in mins:
                tt = b["t"] + TPE
                tt -= tt % 60
                bars[tt] = {"time": tt, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]}
        except Exception as e:   # noqa: BLE001
            log.warning("七巨頭 %s 歷史資料失敗：%s", code, e)


def on_level1(link: CfdLink, d: dict) -> None:
    code = link.names.get(int(d.get("tiId") or 0))
    if not code:
        return
    bp, ap = float(d.get("bp") or 0), float(d.get("ap") or 0)
    if not (bp and ap):
        return
    mid = round((bp + ap) / 2, 4)
    now = dt.datetime.now()
    m = MAG.get(code, {})
    name = m.get("name") or dict(MAG7).get(code) or code
    row = quote_row(code, name, mid, m.get("prev"), None, None, None, 0, now, bp, ap, "cfd")
    put_quote(row)
    update_bar(code, mid, 0, now)
    if code in MAG:
        ph = us_phase()
        m["last"], m["phase"] = mid, ph
        if ph == "盤前":
            m["pre_last"] = mid
        elif ph in ("盤中", "盤後"):
            m["reg_last"] = mid


def mag7_rows() -> List[dict]:
    out = []
    for code, name in MAG7:
        m = dict(MAG.get(code) or {"code": code, "name": name})
        prev = m.get("prev")
        for k in ("pre", "reg"):
            v = m.get(k + "_last")
            m[k + "_pct"] = (v / prev - 1) * 100 if (v and prev) else None
        out.append(m)
    return out


def cfd_ready() -> str:
    """檢查美股 CFD 需要的東西；缺了回傳說明（空字串＝可以連）。"""
    try:
        import capitalfutures_te_api  # noqa: F401
    except Exception:   # noqa: BLE001
        return "沒有安裝群益 TE API 套件（capitalfutures_te_api），美股 CFD 先略過；要用請找你的群益營業員拿安裝檔"
    for name in ("SKWebCALib.dll", "SecuCompx64.dll"):
        if not (CFD_DIR / name).exists():
            try:                                  # 群益 API 元件資料夾（元件\x64）裡就有這兩個檔
                sys.path.insert(0, str(HERE / "lib"))
                from hints import dll_path
                src = os.path.join(os.path.dirname(dll_path()), name)
                if os.path.exists(src):
                    import shutil
                    shutil.copy2(src, CFD_DIR / name)
                    log.info("已從群益 API 元件資料夾複製 %s", name)
            except Exception as e:   # noqa: BLE001
                log.debug("複製 %s 失敗：%s", name, e)
        if not (CFD_DIR / name).exists():
            return "cfd 資料夾少了 %s：請從群益 API 壓縮檔的「元件\\x64」複製過來" % name
    return ""


def run_cfd() -> None:
    """背景執行緒：一直維持 CFD 連線，斷線就重連。"""
    why = cfd_ready()
    if why:
        log.warning("美股 CFD：%s", why)
        _cfd_state(need_login=False, status="未啟用", logged_in=False, error=why)
        set_light("cfd", "off", "美股 CFD：" + why)
        return
    creds = saved_creds()
    fails, link = 0, None
    while not SHUTDOWN.is_set():
        busy = [p for p in BUSY_PORTS if port_busy(p)]
        if busy:
            set_light("cfd", "warn", "美股 CFD：同帳號的 CFD 看盤程式（port %s）正在用，先關掉它再按登入" % busy[0])
            creds = wait_web_login("同一個 CFD 帳號只能一條連線，請先關掉 cfd_desk／quote_server") or None
            if not creds:
                continue
        if not creds:
            creds = wait_web_login("")
            if not creds:
                continue
        set_light("cfd", "warn", "美股 CFD：連線中…")
        _cfd_state(status="連線中…", error="")
        try:
            link = CfdLink(creds)
            link.open()
        except Exception as e:   # noqa: BLE001
            fails += 1
            text = str(e) if isinstance(e, RuntimeError) else "%s：%s" % (type(e).__name__, getattr(e, "message", "") or e)
            log.warning("美股 CFD 連線失敗（第 %d 次）：%s", fails, text)
            if link:
                link.close(logout=True)
                link = None
            bad_pwd = any(k in text for k in ("密碼", "password", "1001", "1002", "憑證"))
            if bad_pwd or fails >= 3:
                creds = None
                _cfd_state(error=text)
                forget_creds() if "密碼" in text else None
                creds = wait_web_login("登入失敗：" + text)
                fails = 0
            else:
                set_light("cfd", "bad", "美股 CFD：連不上，%d 秒後自動重試（%s）" % (30 * fails, text[:40]))
                SHUTDOWN.wait(30 * fails)
            continue
        fails = 0
        uid = creds[0]
        _cfd_state(logged_in=True, status="已連線", uid=uid[:3] + "****" + uid[-3:], error="")
        set_light("cfd", "ok", "美股 CFD：已連線（%s）" % us_phase())
        load_mag7(link)
        link.subscribe(cfd_codes())
        for c in cfd_codes():               # 先拿一次快照，休市時也有數字
            d = link.snapshot(c) if c in link.ids else None
            if d and d.get("bp") and d.get("ap"):
                on_level1(link, dict(d, tiId=link.ids[c]))
        last_seen = time.time()
        while not SHUTDOWN.is_set():
            items = link.drain()
            for d in items:
                on_level1(link, d)
            if items:
                last_seen = time.time()
                with LOCK:
                    STATE["last_seen"]["cfd"] = last_seen
            if not link.alive:
                log.warning("美股 CFD 斷線：%s", getattr(link.s, "disconnect_reason", ""))
                set_light("cfd", "bad", "美股 CFD：斷線，自動重連中")
                with LOCK:
                    STATE["reconnects"]["cfd"] += 1
                link.close(logout=False)
                link = None
                SHUTDOWN.wait(15)
                break
            age = time.time() - last_seen
            set_light("cfd", "ok", "美股 CFD：連線正常（%s%s）" % (
                us_phase(), "，%s 收到報價" % time.strftime("%H:%M:%S", time.localtime(last_seen)) if age < 600 else ""))
            try:
                cmd = CFD_CMD.get(timeout=0.3)
            except Exception:   # noqa: BLE001
                continue
            if cmd[0] == "resub":
                link.subscribe(cfd_codes())
            elif cmd[0] == "bars":
                code, res, holder = cmd[1], cmd[2], cmd[3]
                try:
                    rows = link.history(code, "1D" if res == "D" else "1m", 365 if res == "D" else 2)
                    if res == "D":
                        holder["bars"] = [{"time": dt.datetime.fromtimestamp(b["t"], NY).date().isoformat(), "o": b["o"],
                                           "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]} for b in rows]
                    else:
                        holder["bars"] = [{"time": b["t"] + TPE - (b["t"] % 60), "o": b["o"], "h": b["h"], "l": b["l"],
                                           "c": b["c"], "v": b["v"]} for b in rows]
                except Exception as e:   # noqa: BLE001
                    holder["err"] = str(e)
                holder["ev"].set()
            elif cmd[0] == "logout":
                link.close(logout=True)
                link = None
                forget_creds() if cmd[1] else None
                creds = None
                _cfd_state(logged_in=False, uid="", status="已登出")
                set_light("cfd", "off", "美股 CFD：已登出（3 分鐘後才能再登入）")
                SHUTDOWN.wait(180)
                break
    if link:
        link.close(logout=True)        # 一定要登出再結束，不然帳號會被鎖
