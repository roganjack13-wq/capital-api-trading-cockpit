"""kline.py — 群益 K 線引擎（日 K、1 分 K）＋本機快取

群益元件只能在主執行緒呼叫，所以：
- 網頁伺服器的執行緒呼叫 ``daily()`` / ``minutes()`` / ``fetch()``，這些函式把工作丟進佇列，等主執行緒做完。
- 主執行緒每一輪呼叫 ``ENGINE.tick(session)``，一次只處理一個 K 線請求，不會卡住訊息迴圈。

時間格式（給圖表用）：
- 日 K：{"date": "YYYY-MM-DD", "o","h","l","c","v"}
- 分 K：{"time": 台灣時間當 UTC 的秒數（K 棒「開始」時間）, "o","h","l","c","v"}
  群益分 K 的時間是這根的「結束」時間，這裡一律減一分鐘換成開始時間。
"""
from __future__ import annotations

import calendar
import csv
import datetime as dt
import os
import queue
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "data" / "kline"
KTYPE = {"min": 0, "day": 4}
_DT_RX = re.compile(r"^(\d{4})/(\d{2})/(\d{2})(?:\s+(\d{2}):(\d{2}))?$")


class KlineError(Exception):
    pass


class Rows(list):
    """K 線結果；partial=True 表示沒收到群益的結束標記、靠閒置逾時收尾（可能不完整）。"""
    partial = False


def parse_line(data: Any) -> Optional[Dict[str, Any]]:
    """``"2026/04/22 08:29, 4772.6, 4777.2, 4772.5, 4776.8, 501"`` → dict；格式不對回 None。"""
    parts = [p.strip() for p in str(data).split(",")]
    if len(parts) < 6:
        return None
    m = _DT_RX.match(parts[0])
    if not m:
        return None
    y, mo, d, hh, mm = m.groups()
    try:
        o, h, l, c, v = (float(x) for x in parts[1:6])
    except ValueError:
        return None
    if hh is None:
        return {"date": "%s-%s-%s" % (y, mo, d), "o": o, "h": h, "l": l, "c": c, "v": v}
    end = calendar.timegm((int(y), int(mo), int(d), int(hh), int(mm), 0))
    return {"time": end - 60, "o": o, "h": h, "l": l, "c": c, "v": v}


class _Job:
    def __init__(self, code: str, kind: str, start: str, end: str, minutes: int = 1,
                 max_wait: float = 120.0, session: int = 0) -> None:
        self.code, self.kind, self.start, self.end, self.minutes = code, kind, start, end, minutes
        self.session = session          # 0＝全盤（期貨含夜盤）、1＝只有日盤
        self.max_wait = max_wait
        self.rows: List[Dict[str, Any]] = []
        self.error: Optional[str] = None
        self.done = threading.Event()
        self.cancelled = False          # 等的人已經放棄（逾時）：還沒送出就不送
        self.started = 0.0
        self.last = 0.0
        self.got_data = False
        self.finished = False           # 收到結束標記或 OnKLineComplete
        self.partial = False            # 靠閒置逾時收尾（可能不完整）


class Engine:
    """主執行緒用：tick() 推進目前的請求。其他執行緒用 request() 排隊並等結果。

    - 互動請求（看圖、下載）優先；「更新全部日 K」用 batch=True 排在後面。
    - 完成：收到 "##" 結束標記或 OnKLineComplete。
      沒有結束標記時：第一筆資料 30 秒內沒來＝失敗；有資料後連續 15 秒沒新資料＝收尾（標記可能不完整）。
    - 一筆結束後隔 1 秒才送下一筆，避免上一筆晚到的資料混進來。
    """

    FIRST_WAIT = 30.0
    IDLE = 15.0
    GAP = 1.0

    def __init__(self) -> None:
        self.q: "queue.Queue[_Job]" = queue.Queue()
        self.bq: "queue.Queue[_Job]" = queue.Queue()
        self.cur: Optional[_Job] = None
        self.ready = False          # 主執行緒在報價主機就緒後設 True
        self.status = ""
        self.ended_at = 0.0

    # ---- 其他執行緒 ----
    def request(self, code: str, kind: str, start: str, end: str, minutes: int = 1,
                timeout: float = 150.0, batch: bool = False,
                max_wait: float = 120.0, session: int = 0) -> "Rows":
        if not self.ready:
            raise KlineError("群益報價還沒連上，請稍等或看最上方的狀態")
        job = _Job(code, kind, start, end, minutes, max_wait, session)
        (self.bq if batch else self.q).put(job)
        if not job.done.wait(timeout):
            job.cancelled = True
            raise KlineError("群益 K 線等太久沒有回應（%s），請稍後再試" % code)
        if job.error:
            raise KlineError(job.error)
        out = Rows(job.rows)
        out.partial = job.partial
        return out

    def pending(self) -> int:
        return self.q.qsize() + self.bq.qsize() + (1 if self.cur else 0)

    # ---- 主執行緒 ----
    def on_data(self, stock_no: Any, data: Any) -> None:
        job = self.cur
        if job is None or str(stock_no).strip() != job.code:
            return
        job.last = time.time()
        text = str(data).strip()
        if text.startswith("##") or text == "":
            job.finished = True
            return
        rec = parse_line(text)
        if rec is None or (("date" in rec) != (job.kind == "day")):   # 日 K 工作只收日 K 列，分 K 只收分 K 列
            return
        job.got_data = True
        job.rows.append(rec)

    def on_complete(self, *args: Any) -> None:
        if self.cur is not None and self.cur.got_data:
            self.cur.finished = True

    def _end(self, job: _Job) -> None:
        self.cur = None
        self.ended_at = time.time()
        job.done.set()

    def _next(self) -> Optional[_Job]:
        for q in (self.q, self.bq):
            while True:
                try:
                    job = q.get_nowait()
                except queue.Empty:
                    break
                if not job.cancelled:
                    return job
        return None

    def tick(self, s: Any) -> None:
        job = self.cur
        now = time.time()
        if job is not None:
            if job.finished:
                return self._end(job)
            if job.got_data and now - job.last > self.IDLE:
                job.partial = True
                return self._end(job)
            if not job.got_data and now - job.started > self.FIRST_WAIT:
                job.finished = True          # 沒有資料（假日、代碼錯或範圍內沒有交易）
                return self._end(job)
            if now - job.started > job.max_wait:
                job.partial = True
                job.error = "群益 K 線逾時（%s，已收 %d 筆）。請縮小日期範圍再試一次。" % (job.code, len(job.rows))
                return self._end(job)
            return
        if not self.ready or now - self.ended_at < self.GAP:
            return
        job = self._next()
        if job is None:
            return
        self.cur = job
        job.started = job.last = now
        self.status = "抓 K 線：%s" % job.code
        try:
            rc = s.try_call("KLine %s" % job.code, s.quote.SKQuoteLib_RequestKLineAMByDate,
                            job.code, KTYPE[job.kind], 1, job.session, job.start, job.end, job.minutes)
        except Exception as exc:   # noqa: BLE001
            rc, job.error = -1, "群益 K 線請求失敗：%s" % exc
        if rc != 0:
            if job.error is None:
                job.error = "群益 K 線請求失敗（代碼 %s）：%s" % (rc, s.message(rc))
            self._end(job)


ENGINE = Engine()


# ---------------------------------------------------------------- 快取
def _safe(code: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", code)


def _path(kind: str, code: str, session: int = 0) -> Path:
    """日 K 全盤 D_、日 K 只有日盤 DA_（股期看盤用，跟現股一樣只看日盤）、分 K M_。"""
    pre = ("DA" if session else "D") if kind == "day" else "M"
    return CACHE / ("%s_%s.csv" % (pre, _safe(code)))


def _read(p: Path) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        with p.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                b = {k: float(r[k]) for k in ("o", "h", "l", "c", "v")}
                if "date" in r and r.get("date"):
                    b["date"] = r["date"]
                else:
                    b["time"] = int(r["time"])
                out.append(b)
    except (OSError, ValueError, KeyError):
        return []
    return out


def _write(p: Path, rows: List[Dict[str, Any]]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    key = "date" if rows and "date" in rows[0] else "time"
    tmp = p.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow([key, "o", "h", "l", "c", "v"])
        for b in rows:
            w.writerow([b[key], b["o"], b["h"], b["l"], b["c"], b["v"]])
    os.replace(tmp, p)


def _fresh_today(p: Path) -> bool:
    try:
        return dt.date.fromtimestamp(p.stat().st_mtime) == dt.date.today()
    except OSError:
        return False


_locks: Dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def cached_daily(code: str, session: int = 0) -> List[Dict[str, Any]]:
    """只讀快取，不連群益（清單頁用）。"""
    return _read(_path("day", code, session))


def daily(code: str, years: int = 2, batch: bool = False, session: int = 0) -> List[Dict[str, Any]]:
    """日 K（未還原權息）。今天抓過就用快取；否則補抓最近幾天（第一次抓 years 年）。
    batch=True：「更新全部日 K」用，排在看圖請求後面。"""
    p = _path("day", code, session)
    with _lock("D%d%s" % (session, code)):
        old = _read(p)
        if old and _fresh_today(p):
            return old
        today = dt.date.today()
        start = (dt.date.fromisoformat(old[-1]["date"]) - dt.timedelta(days=10)) if old else \
            today - dt.timedelta(days=365 * years + 10)
        try:
            new = ENGINE.request(code, "day", start.strftime("%Y%m%d"), today.strftime("%Y%m%d"),
                                 batch=batch, timeout=900.0 if batch else 150.0, session=session)
        except KlineError:
            if old:
                return old
            raise
        merged = {b["date"]: b for b in old}
        merged.update({b["date"]: b for b in new})
        rows = [merged[k] for k in sorted(merged)]
        if new and not new.partial:    # 有拿到完整的新資料才寫（否則不更新檔案時間，下次會再抓）
            _write(p, rows)
        return rows


def minutes(code: str, days: int = 10) -> List[Dict[str, Any]]:
    """最近幾天的 1 分 K。群益盤中只給到上一個交易日；收盤後才有今天。"""
    p = _path("min", code)
    with _lock("M" + code):
        old = _read(p)
        if old and _fresh_today(p) and not _after_close_refetch(p):
            return old
        today = dt.date.today()
        try:
            rows = ENGINE.request(code, "min", (today - dt.timedelta(days=days)).strftime("%Y%m%d"),
                                  today.strftime("%Y%m%d"))
        except KlineError:
            if old:
                return old
            raise
        partial = rows.partial
        rows = sorted(rows, key=lambda b: b["time"])
        if rows and not partial:
            _write(p, rows)
        return rows or old


def _after_close_refetch(p: Path) -> bool:
    """盤中抓的分 K 沒有今天；收盤（14:00）後再開就重抓一次，把今天補進來。"""
    try:
        mt = dt.datetime.fromtimestamp(p.stat().st_mtime)
    except OSError:
        return True
    now = dt.datetime.now()
    return now.weekday() < 5 and now.time() >= dt.time(14, 0) and mt.time() < dt.time(14, 0)


def fetch(code: str, kind: str, start: str, end: str, minutes_n: int = 1) -> List[Dict[str, Any]]:
    """K 線下載器用：不經過快取。回傳 Rows，partial=True 時畫面要提醒可能不完整。"""
    return ENGINE.request(code, kind, start, end, minutes_n, timeout=660.0, max_wait=600.0)


def agg(bars: List[Dict[str, Any]], n: int) -> List[Dict[str, Any]]:
    """1 分 K 合成 n 分 K（以開始時間對齊）。"""
    if n <= 1:
        return [dict(b) for b in bars]
    out: List[Dict[str, Any]] = []
    for b in bars:
        k = b["time"] - b["time"] % (n * 60)
        if out and out[-1]["time"] == k:
            o = out[-1]
            o["h"], o["l"], o["c"], o["v"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"], o["v"] + b["v"]
        else:
            out.append(dict(b, time=k))
    return out
