"""news.py — 跑馬燈新聞（Yahoo 股市 RSS）。

群益 API 沒有新聞。台股的 RSS 不分個股，所以抓幾個分類後用商品名稱比對；美股用 Yahoo Finance 的個股 RSS。
每個網址 3 分鐘最多抓一次。
"""
from __future__ import annotations

import email.utils
import logging
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional

log = logging.getLogger("news")
TW_FEEDS = ["https://tw.stock.yahoo.com/rss", "https://tw.stock.yahoo.com/rss?category=tw-market",
            "https://tw.stock.yahoo.com/rss?category=intl-markets", "https://tw.stock.yahoo.com/rss?category=news"]
US_FEED = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US"
_cache: Dict[str, tuple] = {}
_lk = threading.Lock()
KEYWORDS = {"TX": ["台指", "台股", "加權", "大盤"], "MTX": ["台指", "台股", "加權", "大盤"],
            "NQ": ["那斯達克", "那指", "美股", "科技股"], "ES": ["標普", "S&P", "美股"], "YM": ["道瓊", "美股"],
            "RTY": ["羅素", "美股", "小型股"]}
US_ZH = {"AAPL": "蘋果", "MSFT": "微軟", "NVDA": "輝達", "GOOGL": "Google", "AMZN": "亞馬遜", "META": "Meta",
         "TSLA": "特斯拉", "AMD": "超微", "TSM": "台積電", "AVGO": "博通"}


def _fetch(url: str) -> List[dict]:
    with _lk:
        c = _cache.get(url)
        if c and time.time() - c[0] < 180:
            return c[1]
    items: List[dict] = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            root = ET.fromstring(r.read())
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            pub = it.findtext("pubDate") or ""
            try:
                ts = email.utils.parsedate_to_datetime(pub).timestamp()
            except Exception:   # noqa: BLE001
                ts = 0
            if title and link.startswith("http"):
                items.append({"title": title, "link": link, "ts": ts,
                              "time": time.strftime("%m/%d %H:%M", time.localtime(ts)) if ts else ""})
    except Exception as e:   # noqa: BLE001
        log.warning("抓新聞失敗 %s：%s", url.split("?")[0], type(e).__name__)
        with _lk:
            c = _cache.get(url)
        return c[1] if c else []
    items.sort(key=lambda x: -x["ts"])
    with _lk:
        _cache[url] = (time.time(), items)
    return items


def _tw_pool() -> List[dict]:
    seen, out = set(), []
    for u in TW_FEEDS:
        for it in _fetch(u):
            if it["link"] not in seen:
                seen.add(it["link"])
                out.append(it)
    out.sort(key=lambda x: -x["ts"])
    return out


def words_for(code: str, name: str) -> List[str]:
    if code.endswith(".US"):
        sym = code[:-3]
        return [sym] + ([US_ZH[sym]] if sym in US_ZH else [])
    if "," in code:
        root = re.sub(r"\d+$", "", code.split(",")[1])
        return KEYWORDS.get(root, ["美股"])
    root = re.sub(r"\d+$", "", code)
    if root in KEYWORDS:
        return KEYWORDS[root]
    clean = re.sub(r"\d+$", "", name or "")
    clean = re.sub(r"^小", "", clean) if re.match(r"^[A-Z]{3}\d{2}$", code) else clean   # 股期「小台積電01」→ 台積電
    w = [x for x in (clean, code if code.isdigit() else "") if x]
    return w or ["台股"]


def for_code(code: str, name: str) -> Dict[str, Optional[dict]]:
    """最新一則即時新聞（大盤／國際）＋最近一則跟這個商品相關的新聞。"""
    if code.endswith(".US"):
        rel = _fetch(US_FEED % code[:-3])
        pool = _tw_pool()
        zh = [x for x in pool if any(w in x["title"] for w in words_for(code, name))]
        related = (zh or rel or [None])[0]
        latest = (_fetch("https://tw.stock.yahoo.com/rss?category=intl-markets") or [None])[0]
        return {"latest": latest, "related": related}
    pool = _tw_pool()
    ws = words_for(code, name)
    rel = [x for x in pool if any(w and w in x["title"] for w in ws)]
    return {"latest": pool[0] if pool else None, "related": rel[0] if rel else None, "words": ws}
