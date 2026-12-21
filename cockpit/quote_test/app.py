"""群益 API 測試儀表板 — 示範用：登入群益證券期貨（SKCOM）與群益美股 CFD（TE API），看四檔報價有沒有在跳。

四檔：台股 2330、小型台積電期貨 QFF00、CME 那斯達克期貨 NQ、輝達 CFD NVDA.US。
- 帳密只在網頁輸入，勾「儲存」且登入成功後才存進 Windows 認證管理員（skcom／cfte_cfd），不寫檔、不寫記錄。
- 只看報價，沒有任何下單功能。
- 群益 COM 元件只能在主執行緒呼叫；網頁伺服器與 CFD 各跑一條背景執行緒。

用法：雙擊專案資料夾的「0_測試群益報價.bat」，瀏覽器開 http://127.0.0.1:8798
測試通過後按網頁上的「下一步：開啟交易駕駛艙」，會登出、關掉這裡，再開「2_啟動交易駕駛艙.bat」。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
COCKPIT = HERE.parent                     # 跟交易駕駛艙共用 lib、cfd
ROOT = COCKPIT.parent
sys.path.insert(0, str(COCKPIT / "lib"))
CFD_DIR = COCKPIT / "cfd"
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)
RESTART_CODE = 10
NEXT_CODE = 11                            # 按了「下一步」：bat 收到就結束
NEXT = threading.Event()
PORT = 8798

# 四檔測試商品：代碼、顯示名稱、來源
SYMBOLS = [
    {"code": "2330", "name": "台積電", "src": "tw", "label": "台股現股"},
    {"code": "QFF00", "name": "小型台積電期貨（近月）", "src": "tw", "label": "國內股票期貨"},
    {"code": "CME,NQ0000", "name": "那斯達克 100 期貨 NQ（近月）", "src": "os", "label": "海外期貨"},
    {"code": "NVDA.US", "name": "輝達 NVIDIA", "src": "cfd", "label": "美股 CFD"},
]
TW_CODES = [s["code"] for s in SYMBOLS if s["src"] == "tw"]
OS_CODES = [s["code"] for s in SYMBOLS if s["src"] == "os"]
CFD_CODES = [s["code"] for s in SYMBOLS if s["src"] == "cfd"]
SVC_TW, SVC_CFD = "skcom", "cfte_cfd"          # 跟其他群益程式共用同一組 Windows 認證
CFD_BUSY_PORTS = (8796, 8770, 8771)            # 同一個 CFD 帳號只能一條連線：交易駕駛艙、cfd_desk、quote_server

LOCK = threading.RLock()
SHUTDOWN = threading.Event()
STATE: Dict[str, Any] = {
    "started": time.time(),
    "tw": {"logged_in": False, "busy": False, "status": "請登入群益證券期貨", "error": "", "uid": "",
           "quote": "off", "os": "off"},
    "cfd": {"logged_in": False, "busy": False, "status": "請登入群益美股 CFD", "error": "", "uid": ""},
    "quotes": {s["code"]: dict(s, last=None, ref=None, bid=None, ask=None, vol=None, high=None, low=None,
                               updates=0, changes=0, t_update=0.0, t_change=0.0, dir=0) for s in SYMBOLS},
}
# 網頁送來的登入要求（主執行緒／CFD 執行緒取走後立刻清掉密碼）
REQ = {"tw": {"ev": threading.Event(), "uid": "", "pwd": "", "save": False, "logout": False},
       "cfd": {"ev": threading.Event(), "uid": "", "pwd": "", "save": False, "logout": False}}


# ------------------------------------------------------------------ 記錄（遮身分證）
class _Mask(logging.Filter):
    PAT = re.compile(r"\b([A-Z])[12]\d{8}\b")

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.PAT.sub(lambda m: m.group(1) + "*********", str(record.msg))
        return True


def setup_log() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(DATA / "app.log", encoding="utf-8")):
        h.setFormatter(fmt)
        h.addFilter(_Mask())
        root.addHandler(h)


log = logging.getLogger("test")


def mask_id(uid: str) -> str:
    uid = (uid or "").strip()
    return uid[:3] + "****" + uid[-3:] if len(uid) >= 7 else "****"


def set_side(k: str, **kw: Any) -> None:
    with LOCK:
        STATE[k].update(kw)


# ------------------------------------------------------------------ 帳密（Windows 認證管理員）
def kr_get(svc: str) -> Optional[tuple]:
    try:
        import keyring
        uid, pwd = keyring.get_password(svc, "id"), keyring.get_password(svc, "password")
        return (uid.strip().upper(), pwd) if uid and pwd else None
    except Exception:   # noqa: BLE001
        return None


def kr_set(svc: str, uid: str, pwd: str) -> None:
    try:
        import keyring
        keyring.set_password(svc, "id", uid)
        keyring.set_password(svc, "password", pwd)
        log.info("已儲存帳密到 Windows 認證管理員（%s）", svc)
        _SAVED["t"] = 0.0
    except Exception as e:   # noqa: BLE001
        log.warning("沒辦法儲存帳密：%s", type(e).__name__)


def kr_del(svc: str) -> None:
    try:
        import keyring
        for k in ("id", "password"):
            try:
                keyring.delete_password(svc, k)
            except Exception:   # noqa: BLE001
                pass
        log.info("已清除儲存的帳密（%s）", svc)
    except ImportError:
        pass


def take_request(k: str, timeout: float) -> Optional[dict]:
    r = REQ[k]
    if not r["ev"].wait(timeout):
        return None
    r["ev"].clear()
    out = {"uid": r["uid"], "pwd": r["pwd"], "save": r["save"], "logout": r["logout"]}
    r.update(uid="", pwd="", logout=False)
    return out


# ------------------------------------------------------------------ 報價
def put_quote(code: str, last, ref=None, bid=None, ask=None, vol=None, high=None, low=None) -> None:
    if not last:
        return
    now = time.time()
    with LOCK:
        q = STATE["quotes"][code]
        sig = (last, bid, ask, vol)              # 台股是每 0.4 秒主動讀一次：內容沒變就不算「更新」
        if q.get("_sig") == sig:
            return
        q["_sig"] = sig
        if q["last"] is not None and last != q["last"]:
            q["changes"] += 1
            q["t_change"] = now
            q["dir"] = 1 if last > q["last"] else -1
        elif q["last"] is None:
            q["t_change"] = now
        q.update(last=last, updates=q["updates"] + 1, t_update=now)
        for k, v in (("ref", ref), ("bid", bid), ("ask", ask), ("vol", vol), ("high", high), ("low", low)):
            if v is not None:
                q[k] = v


# ------------------------------------------------------------------ 群益證券期貨（主執行緒）
def run_tw(auto: bool) -> int:
    from hints import dll_path, hint
    from skcom_base import SkcomError, SkcomSession, real_price

    if not os.path.exists(dll_path()):
        set_side("tw", status="找不到群益 API 元件（SKCOM.dll）",
                 error="還沒安裝群益 API 元件：照說明第 6 步，執行 SKCOM_x64.exe，再用系統管理員身分執行 install.bat，然後關掉黑色視窗重開。")
        while not SHUTDOWN.wait(1):
            pass
        return 0

    with SkcomSession(dll_path(), log_dir=str(ROOT / "CapitalLog"), authority=0, need_order=False,
                      need_quote=True, need_osquote=True) as s:
        # ---- 等網頁登入
        fails = 0
        creds = kr_get(SVC_TW) if auto else None
        save = False
        while True:
            if creds is None:
                set_side("tw", busy=False)
                while True:
                    r = take_request("tw", 0)
                    if r:
                        break
                    s.pump(0.3)
                    if SHUTDOWN.is_set():
                        return 0
                if r["logout"]:
                    continue
                creds, save = (r["uid"], r["pwd"]), r["save"]
            set_side("tw", busy=True, status="登入群益中…", error="")
            try:
                s.login(creds[0], creds[1])
                break
            except SkcomError as e:
                fails += 1
                creds = None
                msg = "登入失敗（代碼 %s）：%s" % (e.code, hint(e.code))
                log.warning("群益登入失敗 代碼 %s", e.code)
                if e.code in (307, 9997, 5019) or fails >= 3:
                    set_side("tw", busy=True, status="已停止登入（避免密碼被鎖）", error=msg + "　請關掉黑色視窗，確認帳密後再開。")
                    while not SHUTDOWN.wait(1):
                        pass
                    return 0
                set_side("tw", status="登入失敗", error=msg)
        if save:
            kr_set(SVC_TW, creds[0], creds[1])
        uid = creds[0]
        creds = None
        set_side("tw", logged_in=True, busy=False, uid=mask_id(uid), status="已登入，連線報價主機…", error="")
        log.info("群益登入成功 %s", mask_id(uid))

        # ---- 國內報價
        def on_quote(market_no, index) -> None:
            pass                                   # 只當成「有報價」訊號，實際數字在主迴圈讀
        s.on("quote.OnNotifyQuoteLONG", on_quote)

        def tw_connect() -> bool:
            for n in range(3):
                set_side("tw", quote="warn", status="連線國內報價主機（第 %d 次）…" % (n + 1))
                try:
                    s.enter_quote_monitor()
                except SkcomError as e:
                    set_side("tw", quote="bad", error="國內報價連線失敗（代碼 %s）：%s" % (e.code, hint(e.code)))
                    s.pump(5)
                    continue
                if s.wait_quote_ready(40):
                    s.pump(1.0)
                    try:
                        s.subscribe_stocks(",".join(TW_CODES), page=1)
                    except SkcomError as e:
                        set_side("tw", error="國內報價訂閱失敗（代碼 %s）：%s" % (e.code, hint(e.code)))
                    set_side("tw", quote="ok", status="已連線")
                    return True
                s.try_call("LeaveMonitor", s.quote.SKQuoteLib_LeaveMonitor)
                s.pump(5)
            set_side("tw", quote="bad", status="連不上國內報價（30 秒後重試）",
                     error="請先關掉策略王和其他用同一個身分證連群益報價的程式。")
            return False

        # ---- 海期報價
        def os_match(ex: str, no: str) -> Optional[str]:
            for c in OS_CODES:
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
                put_quote(code, p(st.nClose), p(st.nRef), p(st.nBid), p(st.nAsk), int(st.nTQty), p(st.nHigh), p(st.nLow))
                with LOCK:
                    STATE["quotes"][code]["contract"] = str(st.bstrStockNo).strip()
            except Exception as e:   # noqa: BLE001
                log.debug("海期報價解析：%s", e)
        s.on("osquote.OnNotifyQuoteLONG", on_os_quote)

        os_tried = [0.0]

        def os_connect() -> None:
            os_tried[0] = time.time()
            set_side("tw", os="warn")
            try:
                s.enter_osquote_monitor()
            except SkcomError as e:
                set_side("tw", os="bad", error="海期報價連線失敗（代碼 %s）：%s" % (e.code, hint(e.code)))
                return
            if s.wait_osquote_ready(25):
                s.pump(1.0)
                rc = s.try_call("SKOSQuoteLib_RequestStocks", s.osquote.SKOSQuoteLib_RequestStocks, 1, "#".join(OS_CODES))
                set_side("tw", os="ok" if rc == 0 else "bad")
            else:
                s.try_call("LeaveMonitor", s.osquote.SKOSQuoteLib_LeaveMonitor)
                set_side("tw", os="bad", error="海期報價連不上（可能沒有海期帳戶或還沒簽海期 API 聲明書），稍後自動重試")

        tw_ok = tw_connect()
        tw_tried = time.time()
        os_connect()

        # ---- 主迴圈：讀報價、斷線重連、處理登出
        while not SHUTDOWN.is_set():
            s.pump(0.4)
            if s.quote_stocks_ready:
                for c in TW_CODES:
                    st, rc = s.get_stock(c)
                    if rc != 0 or not getattr(st, "bstrStockNo", ""):
                        continue
                    d = int(st.sDecimal)
                    p = lambda v: real_price(v, d) if v else None    # noqa: E731
                    with LOCK:
                        STATE["quotes"][c]["name_api"] = str(st.bstrStockName).strip()
                    put_quote(c, p(st.nClose), p(st.nRef), p(st.nBid), p(st.nAsk), int(st.nTQty), p(st.nHigh), p(st.nLow))
            elif tw_ok or time.time() - tw_tried > 30:
                log.warning("國內報價斷線，重新連線")
                set_side("tw", quote="bad")
                tw_ok = tw_connect()
                tw_tried = time.time()
            if not getattr(s, "osquote_connected", False):
                if STATE["tw"]["os"] == "ok":
                    set_side("tw", os="bad")
                if time.time() - os_tried[0] > 60:
                    os_connect()
            r = take_request("tw", 0)
            if r and r["logout"]:
                log.info("群益證券期貨登出：重新啟動程式")
                set_side("tw", status="登出中…")
                SHUTDOWN.set()
                return RESTART_CODE
    return 0


# ------------------------------------------------------------------ 群益美股 CFD（獨立子程式 cfd_worker.py）
# SKCOM 在同一個程式登入後，TE API 的憑證查詢會一直回 1013，所以 CFD 一律放到子程式跑。
def port_busy(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def cfd_missing() -> str:
    try:
        import capitalfutures_te_api  # noqa: F401
    except Exception:   # noqa: BLE001
        return "還沒安裝美股 CFD 套件：沒有開美股 CFD 可以直接略過，只測上面三檔就好（要用請照說明第 10 步）"
    for n in ("SKWebCALib.dll", "SecuCompx64.dll"):
        if not (CFD_DIR / n).exists():
            try:                                  # 群益 API 元件資料夾（元件\x64）裡就有這兩個檔
                from hints import dll_path
                import shutil
                src = Path(dll_path()).parent / n
                if src.exists():
                    shutil.copy2(src, CFD_DIR / n)
            except Exception:   # noqa: BLE001
                pass
        if not (CFD_DIR / n).exists():
            return "cfd 資料夾少了 " + n + "（先完成第 6 步安裝群益 API 元件）"
    return ""


def run_cfd() -> None:
    import subprocess
    why = cfd_missing()
    if why:
        set_side("cfd", status="美股 CFD 先略過", error=why, unavailable=True)
        return
    while not SHUTDOWN.is_set():
        set_side("cfd", busy=False)
        r = take_request("cfd", 0.5)
        if not r or r["logout"]:
            continue
        busy = [p for p in CFD_BUSY_PORTS if port_busy(p)]
        if busy:
            set_side("cfd", status="請先關掉同帳號的 CFD 程式",
                     error="同一個 CFD 帳號只能一條連線：port %s 的 CFD 看盤程式正在用，關掉後再登入。" % busy[0])
            continue
        uid, pwd, save = r["uid"], r["pwd"], r["save"]
        set_side("cfd", busy=True, status="登入美股 CFD 中…（約 10～30 秒）", error="")
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        p = subprocess.Popen([sys.executable, "-X", "utf8", str(HERE / "cfd_worker.py")] + CFD_CODES,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, encoding="utf-8", cwd=str(HERE), env=env,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        p.stdin.write(json.dumps({"uid": uid, "pwd": pwd}) + "\n")
        p.stdin.flush()
        pwd_saved = pwd
        pwd = ""
        stop_sent = [False]

        def watch_logout() -> None:
            while p.poll() is None:
                if SHUTDOWN.is_set() or (take_request("cfd", 0.3) or {}).get("logout"):
                    try:
                        p.stdin.write(json.dumps({"cmd": "logout"}) + "\n")
                        p.stdin.flush()
                    except OSError:
                        pass
                    stop_sent[0] = True
                    return
        threading.Thread(target=watch_logout, daemon=True).start()

        ok = False
        for line in p.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            ev = m.get("ev")
            if ev == "q":
                put_quote(m["code"], m.get("last"), m.get("ref"), m.get("bid"), m.get("ask"))
            elif ev == "status":
                set_side("cfd", status=m.get("text", ""))
            elif ev == "ok":
                ok = True
                log.info("美股 CFD 已登入（子程式），商品 %s 檔", m.get("n"))
                if save:
                    kr_set(SVC_CFD, uid, pwd_saved)
                set_side("cfd", logged_in=True, busy=False, uid=mask_id(uid), status="已連線", error="")
            elif ev == "error":
                log.warning("美股 CFD：%s", m.get("msg"))
                set_side("cfd", logged_in=False, status="登入失敗" if not ok else "斷線了", error=m.get("msg", ""))
            elif ev == "bye":
                log.info("美股 CFD 已登出")
        pwd_saved = ""
        p.wait(timeout=30)
        if stop_sent[0] and ok:
            set_side("cfd", logged_in=False, uid="", status="已登出（3 分鐘內不能再登入）", error="")
        elif ok and STATE["cfd"]["logged_in"]:
            set_side("cfd", logged_in=False, status="美股 CFD 子程式結束了，請重新登入")


# ------------------------------------------------------------------ 網頁
_SAVED: Dict[str, Any] = {"t": 0.0, "v": {"tw": "", "cfd": ""}}


def public_state() -> dict:
    with LOCK:
        out = json.loads(json.dumps(STATE))
    out["now"] = time.time()
    if time.time() - _SAVED["t"] > 5:              # 讀認證管理員比較慢，5 秒查一次就好
        _SAVED["v"] = {k: (mask_id(c[0]) if c else "") for k, c in (("tw", kr_get(SVC_TW)), ("cfd", kr_get(SVC_CFD)))}
        _SAVED["t"] = time.time()
    out["saved"] = _SAVED["v"]
    out["symbols"] = [s["code"] for s in SYMBOLS]
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:   # 不印每個請求
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            self._send(200, (HERE / "static" / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path.startswith("/api/state"):
            self._json(public_state())
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        if self.headers.get("Origin") not in (None, "http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT):
            return self._json({"ok": False, "error": "來源不符"}, 403)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        if self.path == "/api/next":
            if not (ROOT / "2_啟動交易駕駛艙.bat").exists():
                return self._json({"ok": False, "error": "找不到 2_啟動交易駕駛艙.bat"})
            log.info("按了下一步：登出、關閉測試頁，開啟交易駕駛艙")
            NEXT.set()
            SHUTDOWN.set()
            return self._json({"ok": True})
        m = re.match(r"^/api/(login|logout|forget)/(tw|cfd)$", self.path)
        if not m:
            return self._json({"ok": False, "error": "沒有這個功能"}, 404)
        act, k = m.groups()
        svc = SVC_TW if k == "tw" else SVC_CFD
        if act == "forget":
            kr_del(svc)
            _SAVED["t"] = 0.0
            return self._json({"ok": True})
        if act == "logout":
            REQ[k].update(logout=True)
            REQ[k]["ev"].set()
            return self._json({"ok": True})
        if STATE[k]["logged_in"] or STATE[k]["busy"]:
            return self._json({"ok": False, "error": "已登入或正在登入中"})
        if body.get("use_saved"):
            c = kr_get(svc)
            if not c:
                return self._json({"ok": False, "error": "沒有已儲存的帳密"})
            uid, pwd, save = c[0], c[1], False
        else:
            uid, pwd = str(body.get("uid", "")).strip().upper(), str(body.get("pwd", ""))
            save = bool(body.get("save"))
            if not re.match(r"^[A-Z][0-9A-Z]\d{8}$", uid) or not pwd:
                return self._json({"ok": False, "error": "請輸入身分證字號（10 碼）與密碼"})
        REQ[k].update(uid=uid, pwd=pwd, save=save, logout=False)
        REQ[k]["ev"].set()
        set_side(k, busy=True, status="登入中…", error="")
        return self._json({"ok": True})


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False      # Windows 上設 True 會讓第二個程式也綁到同一個 port，網頁會亂連


def serve(port: int) -> None:
    try:
        httpd = _Server(("127.0.0.1", port), Handler)
    except OSError:
        print("⚠ 測試儀表板已經開著了（port %d），直接用瀏覽器開 http://127.0.0.1:%d 就好。" % (port, port))
        webbrowser.open("http://127.0.0.1:%d" % port)
        time.sleep(3)
        sys.exit(0)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("測試儀表板：http://127.0.0.1:%d", port)


def main() -> int:
    global PORT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--auto-tw", action="store_true", help="啟動時直接用已儲存的群益帳密登入證券期貨")
    a = ap.parse_args()
    PORT = a.port
    setup_log()
    serve(PORT)
    if not a.no_browser and os.environ.get("TEST_DASH_RESTARTED") != "1":
        webbrowser.open("http://127.0.0.1:%d" % PORT)
    t = threading.Thread(target=run_cfd, daemon=True)
    t.start()
    code = 0
    try:
        code = run_tw(a.auto_tw)
    except KeyboardInterrupt:
        pass
    finally:
        SHUTDOWN.set()
        t.join(timeout=20)                 # 等 CFD 子程式登出
    if NEXT.is_set():
        import subprocess
        time.sleep(1.5)                    # 群益登出完再開駕駛艙
        subprocess.Popen('start "" "%s"' % (ROOT / "2_啟動交易駕駛艙.bat"), shell=True, cwd=str(ROOT))
        return NEXT_CODE
    return code


if __name__ == "__main__":
    sys.exit(main())
