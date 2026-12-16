"""trades.py — 把「成交明細／沖銷明細」變成圖上的進出場標記

兩個來源：
1. 上傳檔案：群益網站／策略王匯出的 xlsx、csv（國內期貨沖銷明細、海外期貨沖銷明細、海外期貨歷史成交、
   證券成交明細都可以，靠表頭關鍵字認欄位）。
2. 群益 API：GetFulfillReport（今天的成交回報；格式 5 = T+1 盤成交回報）。

輸出每一筆成交：{dt: "YYYY-MM-DD HH:MM:SS", day, side: B/S, price, qty, product, tag: 新倉/平倉/成交, src}
檔案只在記憶體處理，存一份 data/trades.json（只有商品、時間、價格、口數，沒有帳號）。
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import re
from typing import Any, Dict, List, Optional

from core import DATA, DEMO

log = logging.getLogger("trades")
STORE = DATA / ("trades_demo.json" if DEMO else "trades.json")      # 模擬的假成交不要混進真的

KEYS = {
    "date": ["成交日期", "委託日期", "交易日期", "沖銷日期", "平倉日期", "日期"],
    "time": ["成交時間", "委託時間", "時間"],
    "side": ["買賣別", "買賣", "買/賣", "交易別"],
    "price": ["成交價格", "成交價", "成交均價", "價格"],
    "qty": ["成交量", "成交口數", "成交股數", "口數", "數量", "股數"],
    "product": ["商品名稱", "股票名稱", "證券名稱", "商品", "商品代號", "股票代號", "代碼"],
    "month": ["商品年月", "契約月份", "月份"],
}


# ---------------------------------------------------------------- 讀檔
def _rows_from_file(name: str, data: bytes) -> List[List[str]]:
    low = name.lower()
    if low.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        out: List[List[str]] = []
        for ws in wb.worksheets:
            for r in ws.iter_rows(values_only=True):
                out.append([_cell(v) for v in r])
            if out:
                break
        return out
    if low.endswith(".xls"):
        raise ValueError("舊版 .xls 請先用 Excel 另存成 .xlsx 或 .csv 再上傳")
    for enc in ("utf-8-sig", "cp950", "big5"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("看不懂這個檔案的文字編碼")
    return [list(r) for r in csv.reader(io.StringIO(text))]


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, dt.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, dt.time):
        return v.strftime("%H:%M:%S")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _num(s: str) -> Optional[float]:
    try:
        return float(str(s).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _side(s: str) -> Optional[str]:
    s = re.sub(r"[﹝〔\[(（].*?[﹞〕\])）]", "", str(s)).strip().upper()   # 海外沖銷「﹝買﹞賣」= 平倉時是賣
    if s.startswith("買") or s in ("B", "BUY"):
        return "B"
    if s.startswith("賣") or s in ("S", "SELL"):
        return "S"
    return None


def _when(date_s: str, time_s: str) -> Optional[dt.datetime]:
    """日期、時間各種寫法：20261203 21:35:10、2026/12/03、09:01:02、090102、夜盤 25:10:00。"""
    s = (str(date_s or "") + " " + str(time_s or "")).strip()
    m = re.search(r"(\d{4})[/-]?(\d{1,2})[/-]?(\d{1,2})", s)
    if not m:
        return None
    try:
        d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    rest = s[m.end():]
    t = re.search(r"(\d{1,2}):?(\d{2}):?(\d{2})?", rest)
    if not t:
        return dt.datetime.combine(d, dt.time(13, 30))
    h, mi, se = int(t.group(1)), int(t.group(2)), int(t.group(3) or 0)
    return dt.datetime.combine(d, dt.time(0)) + dt.timedelta(hours=h, minutes=mi, seconds=se)


def _header(rows: List[List[str]]) -> int:
    for i, r in enumerate(rows[:30]):
        txt = "|".join(r)
        if sum(1 for k in ("成交價", "買賣", "口數", "成交量", "成交時間", "平倉日期", "價格") if k in txt) >= 2:
            return i
    raise ValueError("找不到表頭（要有「買賣別」「成交價」這類欄位）")


def _col(head: List[str], key: str) -> Optional[int]:
    for k in KEYS[key]:
        for i, h in enumerate(head):
            if h.replace(" ", "") == k:
                return i
    for k in KEYS[key]:
        for i, h in enumerate(head):
            if k in h.replace(" ", ""):
                return i
    return None


def parse_file(name: str, data: bytes) -> Dict[str, Any]:
    rows = _rows_from_file(name, data)
    hi = _header(rows)
    head = [h.replace("\n", "") for h in rows[hi]]
    c = {k: _col(head, k) for k in KEYS}
    if c["side"] is None or c["price"] is None:
        raise ValueError("缺「買賣別」或「成交價」欄位：%s" % "、".join(h for h in head if h)[:120])
    kind = "沖銷明細" if any("沖銷" in h or "平倉" in h or "損益" in h for h in head) else "成交明細"
    # 國內期貨沖銷明細：有「沖銷日期」也有「成交日期／時間」，用成交的
    out: List[Dict[str, Any]] = []
    for r in rows[hi + 1:]:
        if not any(r):
            continue
        g = lambda k: r[c[k]] if c[k] is not None and c[k] < len(r) else ""   # noqa: E731
        side, px = _side(g("side")), _num(g("price"))
        if not side or not px:
            continue
        when = _when(g("date"), g("time"))
        if not when:
            continue
        qty = _num(g("qty")) or 1
        prod = g("product")
        mm = re.search(r"\((\w+)\)", prod)
        out.append({"t": when, "side": side, "price": px, "qty": qty, "product": prod,
                    "pcode": mm.group(1) if mm else prod, "month": g("month"), "src": name})
    if not out:
        raise ValueError("檔案裡沒有讀到成交（%s）" % kind)
    if c["time"] is None and any("平倉日期" in h for h in head):
        # 海外期貨沖銷明細：每列是一筆平倉（口數含新倉＋平倉兩邊、沒有時間）→ 只能標在日 K 的平倉那天
        for x in out:
            x["tag"], x["qty"] = "平倉", max(1, x["qty"] // 2)
        kind += "（沒有時間，只標得出平倉日；要看進出場點請再上傳「海外期貨歷史成交」）"
        out.sort(key=lambda x: x["t"])
        return {"kind": kind, "rows": [_pub(x) for x in out]}
    _tag_open_close(out)
    return {"kind": kind, "rows": [_pub(x) for x in out]}


def _tag_open_close(rows: List[Dict[str, Any]]) -> None:
    """依時間排序，同商品先進先出：跟手上部位反向的是「平倉」，其他是「新倉」。"""
    rows.sort(key=lambda x: x["t"])
    pos: Dict[str, float] = {}
    for x in rows:
        k = x["pcode"] + "|" + x.get("month", "")
        p = pos.get(k, 0.0)
        sgn = 1 if x["side"] == "B" else -1
        x["tag"] = "平倉" if p * sgn < 0 else "新倉"
        pos[k] = p + sgn * x["qty"]


def _pub(x: Dict[str, Any]) -> Dict[str, Any]:
    t = x["t"]
    return {"dt": t.strftime("%Y-%m-%d %H:%M:%S"), "day": t.strftime("%Y-%m-%d"), "side": x["side"],
            "price": x["price"], "qty": x["qty"], "product": x["product"], "pcode": x["pcode"],
            "tag": x.get("tag", "成交"), "src": x.get("src", "")}


# ---------------------------------------------------------------- 群益 API 回傳
def parse_api(raw: str, market: str) -> List[Dict[str, Any]]:
    """GetFulfillReport 回傳的字串：一行一筆、逗號分隔（欄位依版本不同，用內容猜：買賣、價格、數量、時間）。"""
    out: List[Dict[str, Any]] = []
    today = dt.date.today()
    for line in re.split(r"[\r\n]+|##", raw or ""):
        f = [x.strip() for x in line.split(",")]
        if len(f) < 5:
            continue
        side = next((s for s in (_side(x) for x in f if x in ("B", "S", "買", "賣", "買進", "賣出")) if s), None)
        tm = next((x for x in f if re.match(r"^\d{1,2}:\d{2}:\d{2}", x) or re.match(r"^\d{6}$", x) and int(x[:2]) < 30), "")
        dd = next((x for x in f if re.match(r"^20\d{6}$", x)), today.strftime("%Y%m%d"))
        nums = [_num(x) for x in f if re.match(r"^-?\d+(\.\d+)?$", x.replace(",", ""))]
        prod = next((x for x in f if re.match(r"^[A-Z]{2,4}\d{0,6}$", x) and x not in ("B", "S")), "")
        prod = prod or next((x for x in f if re.match(r"^\d{4,6}$", x) and x != dd and x != tm), "")
        if not side or not tm:
            continue
        price = next((n for n in nums if n and "." in str(n) and n > 0), None) or next((n for n in nums if n and n > 1 and str(int(n)) not in (dd, tm)), None)
        if not price:
            continue
        when = _when(dd, tm)
        if when:
            out.append({"t": when, "side": side, "price": price, "qty": 1, "product": prod, "pcode": prod,
                        "month": "", "src": "群益 API（%s）" % market})
    _tag_open_close(out)
    return [_pub(x) for x in out]


# ---------------------------------------------------------------- 儲存
def load() -> Dict[str, Any]:
    try:
        return json.loads(STORE.read_text("utf-8"))
    except Exception:   # noqa: BLE001
        return {"rows": [], "files": []}


def save(rows: List[Dict[str, Any]], label: str, replace_src: Optional[str] = None) -> Dict[str, Any]:
    cur = load()
    keep = [r for r in cur["rows"] if r.get("src") != (replace_src or label)]
    seen = {(r["dt"], r["side"], r["price"], r["pcode"]) for r in keep}
    for r in rows:
        k = (r["dt"], r["side"], r["price"], r["pcode"])
        if k not in seen:
            seen.add(k)
            keep.append(r)
    keep.sort(key=lambda r: r["dt"])
    files = [f for f in cur.get("files", []) if f != (replace_src or label)] + [replace_src or label]
    data = {"rows": keep[-5000:], "files": files[-20:]}
    STORE.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    return data


def clear() -> Dict[str, Any]:
    data = {"rows": [], "files": []}
    STORE.write_text(json.dumps(data), "utf-8")
    return data


def summary() -> Dict[str, Any]:
    d = load()
    prods: Dict[str, int] = {}
    for r in d["rows"]:
        prods[r["pcode"]] = prods.get(r["pcode"], 0) + 1
    return {"rows": d["rows"], "files": d.get("files", []), "products": prods}
