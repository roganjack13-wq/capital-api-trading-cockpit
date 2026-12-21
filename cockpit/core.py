"""core.py — 共用狀態、設定檔、記錄（含網頁 LOG 分頁用的環狀緩衝）、K 棒累積"""
from __future__ import annotations

import calendar
import collections
import datetime as dt
import json
import logging
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)
DEMO = "--demo" in sys.argv
SETTINGS = DATA / ("settings_demo.json" if DEMO else "settings.json")
CODE_RX = re.compile(r"^[A-Z0-9][A-Z0-9,.]{0,19}$")
ID_RX = re.compile(r"^[A-Z][A-Z0-9][0-9]{8}$")
RESTART_CODE = 10

# ---------------------------------------------------------------- 記錄：檔案＋網頁 LOG 分頁
_ID_MASK = re.compile(r"\b([A-Z])[12A-D]\d{5}(\d{3})\b")


class _Mask(logging.Filter):
    """身分證字號一律遮掉再寫（檔案、網頁都是）。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:   # noqa: BLE001
            return True
        m2 = _ID_MASK.sub(lambda m: m.group(1) + "*****" + m.group(2), msg)
        if m2 != msg:
            record.msg, record.args = m2, ()
        return True


class RingHandler(logging.Handler):
    def __init__(self, n: int = 3000) -> None:
        super().__init__()
        self.buf: Deque[Dict[str, Any]] = collections.deque(maxlen=n)
        self.seq = 0
        self.lk = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with self.lk:
                self.seq += 1
                self.buf.append({"id": self.seq, "t": time.strftime("%m-%d %H:%M:%S", time.localtime(record.created)),
                                 "lv": record.levelname, "src": record.name, "msg": record.getMessage()})
        except Exception:   # noqa: BLE001
            pass

    def query(self, q: str = "", level: str = "", since: int = 0, limit: int = 500) -> List[Dict[str, Any]]:
        order = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4}
        lv = order.get(level.upper(), 0)
        ql = q.lower()
        with self.lk:
            rows = [r for r in self.buf if r["id"] > since and order.get(r["lv"], 1) >= lv
                    and (not ql or ql in (r["msg"] + r["src"]).lower())]
        return rows[-limit:]


RING = RingHandler()
_fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
_handlers = [logging.FileHandler(DATA / "app.log", encoding="utf-8"), logging.StreamHandler(sys.stdout), RING]
for h in _handlers:
    h.setFormatter(_fmt)
    h.addFilter(_Mask())
logging.basicConfig(level=logging.INFO, handlers=_handlers)
for noisy in ("comtypes", "urllib3"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("dash")

# ---------------------------------------------------------------- 共用狀態
LOCK = threading.Lock()
STATE: Dict[str, Any] = {
    "mode": "demo" if DEMO else "real",
    "demo_auto": DEMO,            # 模擬模式：自動輪流示範警示（不用按）
    "status": {"text": "啟動中…", "ok": None, "error": ""},
    "need_login": False, "logged_in": False, "uid": "",
    "lights": {"stock": {"level": "off", "text": "證券：未登入"}, "fut": {"level": "off", "text": "期貨：未登入"},
               "os": {"level": "off", "text": "海期：未登入"}, "cfd": {"level": "off", "text": "美股 CFD：未登入"}},
    "cfd": {"need_login": False, "logged_in": False, "status": "未登入", "error": "", "uid": ""},
    "quotes": {},                 # 代碼 → 報價（台股、台期、海期、CFD 都在這裡，src 欄位分辨）
    "inv_stock": [], "inv_fut": [], "inv_at": 0, "inv_msg": "",
    "accounts": {"stock": [], "fut": []},     # 只放遮過的帳號
    "orders": [],                 # 委託紀錄（畫面用）
    "reconnects": {"tw": 0, "os": 0, "cfd": 0},
    "last_seen": {},              # 各連線最後收到資料的時間
}
TICKS: Dict[str, Deque[Dict[str, Any]]] = {}      # 代碼 → 最近成交明細
INTRA: Dict[str, Dict[int, Dict[str, float]]] = {}  # 代碼 → 今天這一盤的分時（每分鐘：價、量、金額）
BARS: Dict[str, Dict[int, Dict[str, float]]] = {}   # 代碼 → 開程式後累積的 1 分 K
LASTVOL: Dict[str, float] = {}
BASE: Dict[str, Dict[str, Any]] = {}              # 日 K 基準：5 日均量、近 N 日高
CMD: "queue.Queue[tuple]" = queue.Queue()         # 網頁 → 主執行緒（群益）
CFD_CMD: "queue.Queue[tuple]" = queue.Queue()     # 網頁 → CFD 執行緒
LOGIN: Dict[str, Any] = {"ev": threading.Event(), "uid": "", "pwd": "", "remember": True}
CFD_LOGIN: Dict[str, Any] = {"ev": threading.Event(), "uid": "", "pwd": "", "remember": True, "skip": False}
LOGOUT = threading.Event()
SHUTDOWN = threading.Event()

INTL = [("CME,NQ0000", "小那斯達克"), ("CME,ES0000", "小 S&P 500"), ("CBOT,YM0000", "小道瓊"), ("CME,RTY0000", "小羅素 2000")]
MAG7 = [("AAPL.US", "蘋果"), ("MSFT.US", "微軟"), ("NVDA.US", "輝達"), ("GOOGL.US", "Google"),
        ("AMZN.US", "亞馬遜"), ("META.US", "Meta"), ("TSLA.US", "特斯拉")]
INDEX = [("TSEA", "加權指數"), ("OTCA", "櫃買指數")]

DEFAULT_WATCH = ["2330", "2317", "2454", "2382", "TX00", "QFF00", "CME,NQ0000", "NVDA.US"]
DEFAULT_ALERTS = [
    {"code": "2330", "type": "volume", "value": 2, "sound": "cash", "big": True, "tg": True, "dc": True, "on": True, "repeat": False},
    {"code": "2454", "type": "pct_up", "value": 3, "sound": "attention", "big": True, "tg": True, "dc": False, "on": True, "repeat": False},
    {"code": "2317", "type": "new_high", "value": 20, "sound": "dingdong", "big": True, "tg": False, "dc": True, "on": True, "repeat": True},
]


def kind_of(code: str) -> str:
    """tw 台股／台期、os 海期、cfd 美股 CFD。"""
    if "," in code:
        return "os"
    if code.endswith(".US"):
        return "cfd"
    return "tw"


def is_tw_future(code: str) -> bool:
    return bool(re.match(r"^[A-Z]{2,3}\d{2}$", code)) or code.endswith("0000")


def set_status(text: str, ok: Optional[bool] = None, error: str = "") -> None:
    with LOCK:
        STATE["status"] = {"text": text, "ok": ok, "error": error}
    log.info("狀態：%s %s", text, error)


def set_light(k: str, level: str, text: str) -> None:
    with LOCK:
        old = STATE["lights"].get(k, {})
        STATE["lights"][k] = {"level": level, "text": text}
    if old.get("level") != level:
        logging.getLogger("light").info("%s → %s（%s）", k, level, text)


def load_settings() -> dict:
    try:
        s = json.loads(SETTINGS.read_text("utf-8"))
    except Exception:   # noqa: BLE001
        s = {}
    s.setdefault("watch", list(DEFAULT_WATCH))
    s.setdefault("alerts", [dict(a) for a in DEFAULT_ALERTS])
    s.setdefault("stops", {})            # 代碼 → {stop, target, cost, side}
    s.setdefault("order", {"readonly": True, "max_stock": 5, "max_fut": 5})
    s.setdefault("style", "short")       # short 短打／long 長打
    return s


CFG = load_settings()
CFG_LOCK = threading.Lock()


def save_settings() -> None:
    with CFG_LOCK:
        SETTINGS.write_text(json.dumps(CFG, ensure_ascii=False, indent=1), "utf-8")


def mask_id(uid: str) -> str:
    return uid[:3] + "****" + uid[-3:] if len(uid) >= 6 else ""


def mask_acc(acc: str) -> str:
    return acc[:4] + "***" + acc[-3:] if len(acc) >= 8 else "***"


# ---------------------------------------------------------------- K 棒、分時、成交明細
def tw_ts(t: dt.datetime) -> int:
    """當地時間當 UTC 的秒數（圖表用，畫出來就是台灣時間）。"""
    return calendar.timegm(t.timetuple())


def update_bar(code: str, price: float, vol: float, now: dt.datetime) -> None:
    if not price:
        return
    start = tw_ts(now.replace(second=0, microsecond=0))
    prev = LASTVOL.get(code)
    dv = max(vol - prev, 0) if prev is not None and vol >= prev else 0
    LASTVOL[code] = vol
    bars = BARS.setdefault(code, {})
    b = bars.get(start)
    if b is None:
        bars[start] = {"time": start, "o": price, "h": price, "l": price, "c": price, "v": dv}
        if len(bars) > 900:
            for k in sorted(bars)[:-900]:
                bars.pop(k, None)
    else:
        b["h"], b["l"], b["c"], b["v"] = max(b["h"], price), min(b["l"], price), price, b["v"] + dv


def add_tick(code: str, ts: int, hms: str, price: float, qty: float, side: str, live: bool) -> None:
    """一筆成交：進成交明細、進分時（每分鐘最後價＋量＋金額，算均價用）。ts = 分鐘起點。"""
    dq = TICKS.setdefault(code, collections.deque(maxlen=300))
    dq.append({"t": hms, "p": price, "q": qty, "s": side})
    m = INTRA.setdefault(code, {})
    b = m.get(ts)
    if b is None:
        m[ts] = {"time": ts, "p": price, "v": qty, "amt": price * qty, "o": price, "h": price, "l": price}
    else:
        b["p"], b["v"], b["amt"] = price, b["v"] + qty, b["amt"] + price * qty
        b["h"], b["l"] = max(b["h"], price), min(b["l"], price)


def agg(bars: List[dict], n: int) -> List[dict]:
    if n <= 1:
        return [dict(b) for b in bars]
    out: List[dict] = []
    for b in bars:
        k = b["time"] - b["time"] % (n * 60)
        if out and out[-1]["time"] == k:
            o = out[-1]
            o["h"], o["l"], o["c"], o["v"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"], o["v"] + b["v"]
        else:
            out.append(dict(b, time=k))
    return out


def quote_row(code, name, last, ref, op, hi, lo, vol, now, bid=None, ask=None, src="tw") -> dict:
    chg = (last - ref) if (last and ref) else None
    return {"code": code, "name": name, "last": last, "ref": ref, "open": op, "high": hi, "low": lo, "vol": vol,
            "bid": bid, "ask": ask, "src": src,
            "chg": chg, "pct": (chg / ref * 100) if (chg is not None and ref) else None,
            "time": now.strftime("%H:%M:%S")}


def put_quote(row: dict) -> None:
    with LOCK:
        STATE["quotes"][row["code"]] = row
        STATE["last_seen"][row["src"]] = time.time()


def session_start(code: str, now: Optional[dt.datetime] = None) -> dt.datetime:
    """這一盤的開始時間：台期日盤 08:45、夜盤 15:00；台股 09:00；海期／CFD 用 06:00 切日。"""
    now = now or dt.datetime.now()
    k = kind_of(code)
    if k == "tw" and is_tw_future(code):
        if dt.time(8, 45) <= now.time() < dt.time(15, 0):
            return now.replace(hour=8, minute=45, second=0, microsecond=0)
        base = now if now.time() >= dt.time(15, 0) else now - dt.timedelta(days=1)
        return base.replace(hour=15, minute=0, second=0, microsecond=0)
    if k == "tw":
        d = now if now.time() >= dt.time(8, 30) else now - dt.timedelta(days=1)
        while d.weekday() >= 5:
            d -= dt.timedelta(days=1)
        return d.replace(hour=9, minute=0, second=0, microsecond=0)
    base = now if now.time() >= dt.time(6, 0) else now - dt.timedelta(days=1)
    return base.replace(hour=6, minute=0, second=0, microsecond=0)
