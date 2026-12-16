"""orders.py — 下單：檢查、送到主執行緒、記錄。

規則（照使用者交易程式規範）：
- 每一筆都要使用者本人在網頁的確認視窗按「確認送出」才會送；程式不會自己下單、不做自動進出場。
- 預設唯讀模式（不能送單），要在網頁上自己關掉。
- 單筆上限：股票張數、期貨口數（網頁上可調，最高 20）。
- 每一筆（含被擋下的）寫進 data/orders.log，帳號遮掉、不含帳密。
- 停損停利只做畫面提醒與標線，不會自動送單。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from typing import Any, Dict

from core import CFG, CMD, DATA, DEMO, LOCK, STATE, is_tw_future, kind_of, save_settings

log = logging.getLogger("order")
ORDER_LOG = DATA / "orders.log"
PRICE_RX = re.compile(r"^\d{1,7}(\.\d{1,4})?$")
HARD_MAX = 20


def write_log(entry: Dict[str, Any]) -> None:
    entry = dict(entry, at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), mode="模擬" if DEMO else "真實")
    with open(ORDER_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    log.info("委託 %s：%s → %s", "成功" if entry.get("ok") else "沒送出／失敗", entry.get("desc"), entry.get("msg"))
    with LOCK:
        STATE["orders"].append(entry)
        del STATE["orders"][:-50]


def set_config(b: dict) -> dict:
    o = CFG["order"]
    if "readonly" in b:
        o["readonly"] = bool(b["readonly"])
        log.info("唯讀模式：%s", "開" if o["readonly"] else "關（可以送單）")
    for k in ("max_stock", "max_fut"):
        if k in b:
            o[k] = max(1, min(int(b[k]), HARD_MAX))
    save_settings()
    return o


def validate(b: dict) -> Dict[str, Any]:
    code = str(b.get("code") or "").strip().upper()
    if kind_of(code) != "tw":
        raise ValueError("這個示範只接國內證券、期貨下單（海期、美股 CFD 只看報價）")
    fut = is_tw_future(code)
    side = b.get("side")
    if side not in ("B", "S"):
        raise ValueError("買賣別不對")
    try:
        qty = int(b.get("qty"))
    except (TypeError, ValueError):
        raise ValueError("數量要是整數")
    cap = CFG["order"]["max_fut" if fut else "max_stock"]
    if qty < 1 or qty > cap:
        raise ValueError("數量要在 1～%d %s（單筆上限，可在下單設定調整）" % (cap, "口" if fut else "張"))
    ptype = b.get("ptype")
    if ptype not in ("LMT", "MKT"):
        raise ValueError("價格種類不對")
    price = str(b.get("price") or "").strip()
    if ptype == "LMT" and (not PRICE_RX.match(price) or float(price) <= 0):
        raise ValueError("限價要填正確的價格")
    acc_i = int(b.get("acc") or 0)
    accs = STATE["accounts"]["fut" if fut else "stock"]
    if not DEMO and (acc_i < 0 or acc_i >= len(accs)):
        raise ValueError("沒有%s帳號" % ("期貨" if fut else "證券"))
    return {"code": code, "fut": fut, "side": side, "qty": qty, "ptype": ptype,
            "price": price if ptype == "LMT" else "市價", "acc": acc_i}


def submit(b: dict) -> Dict[str, Any]:
    """網頁執行緒呼叫：檢查 → 交給主執行緒送 → 等結果。"""
    if not b.get("confirmed"):
        raise ValueError("要在確認視窗按「確認送出」")
    try:
        o = validate(b)
    except ValueError as e:          # 被擋下的也記一筆
        write_log({"code": str(b.get("code", ""))[:20], "desc": "%s %s %s" % (b.get("side"), b.get("code"), b.get("qty")),
                   "ok": False, "msg": "沒有送出：%s" % e})
        raise
    desc = "%s %s %d%s %s" % ("買進" if o["side"] == "B" else "賣出", o["code"], o["qty"], "口" if o["fut"] else "張", o["price"])
    if CFG["order"]["readonly"]:
        write_log({"code": o["code"], "desc": desc, "ok": False, "msg": "唯讀模式，沒有送出"})
        raise ValueError("現在是唯讀模式，沒有送出。要下單請先在「下單設定」關掉唯讀。")
    holder: Dict[str, Any] = {"ev": threading.Event()}
    CMD.put(("order", o, holder))
    if not holder["ev"].wait(20):
        write_log({"code": o["code"], "desc": desc, "ok": False, "msg": "20 秒沒有回應（請到群益確認委託狀態）"})
        raise ValueError("20 秒沒有回應，請到群益委託查詢確認有沒有送出")
    res = holder["res"]
    write_log({"code": o["code"], "desc": desc, "ok": res["ok"], "msg": res["msg"], "acc": res.get("acc", "")})
    return {"ok": res["ok"], "msg": res["msg"], "desc": desc}
