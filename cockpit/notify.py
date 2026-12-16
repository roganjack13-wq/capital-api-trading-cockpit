"""notify.py — Telegram、Discord 通知

Token、Chat ID、Webhook 網址只存在這台電腦的 Windows 認證管理員（名稱 skcom_dashboard_notify），
不寫進檔案、不寫進記錄、不回傳給網頁（網頁只看得到「有沒有設定」）。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from typing import Dict, Optional

log = logging.getLogger("notify")
SERVICE = "skcom_dashboard_notify"
KEYS = ("tg_token", "tg_chat", "dc_webhook")
DC_RX = re.compile(r"^https://(discord\.com|discordapp\.com|ptb\.discord\.com|canary\.discord\.com)/api/webhooks/\d+/[\w-]+$")
TG_RX = re.compile(r"^\d{5,}:[\w-]{20,}$")
CHAT_RX = re.compile(r"^-?\d{3,}$")


def _kr():
    import keyring
    return keyring


def _get(k: str) -> str:
    try:
        return _kr().get_password(SERVICE, k) or ""
    except Exception:   # noqa: BLE001
        return ""


def status() -> Dict[str, bool]:
    """網頁只拿到有沒有設定。"""
    return {"telegram": bool(_get("tg_token") and _get("tg_chat")), "tg_token": bool(_get("tg_token")),
            "discord": bool(_get("dc_webhook"))}


def save(b: dict) -> Dict[str, bool]:
    kr = _kr()
    tok = str(b.get("tg_token") or "").strip()
    chat = str(b.get("tg_chat") or "").strip()
    hook = str(b.get("dc_webhook") or "").strip()
    if tok:
        if not TG_RX.match(tok):
            raise ValueError("Telegram Token 格式不對（長得像 123456789:ABC… ）")
        kr.set_password(SERVICE, "tg_token", tok)
    if chat:
        if not CHAT_RX.match(chat):
            raise ValueError("Chat ID 要是數字（群組會是負數）")
        kr.set_password(SERVICE, "tg_chat", chat)
    if hook:
        if not DC_RX.match(hook):
            raise ValueError("Discord Webhook 網址格式不對（https://discord.com/api/webhooks/…）")
        kr.set_password(SERVICE, "dc_webhook", hook)
    for k in KEYS:
        if b.get("clear_" + k):
            try:
                kr.delete_password(SERVICE, k)
            except Exception:   # noqa: BLE001
                pass
    return status()


def _post(url: str, payload: dict, timeout: float = 8.0) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "User-Agent": "skcom-dashboard"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return json.loads(body) if body else {}


def send_telegram(text: str) -> str:
    tok, chat = _get("tg_token"), _get("tg_chat")
    if not (tok and chat):
        return "Telegram 還沒設定"
    try:
        _post("https://api.telegram.org/bot%s/sendMessage" % tok, {"chat_id": chat, "text": text})
        return "ok"
    except urllib.error.HTTPError as e:
        return "Telegram 回應 %s（Token 或 Chat ID 不對？）" % e.code
    except Exception as e:   # noqa: BLE001
        return "Telegram 發送失敗：%s" % type(e).__name__


def send_discord(text: str) -> str:
    hook = _get("dc_webhook")
    if not hook:
        return "Discord 還沒設定"
    try:
        _post(hook, {"content": text, "username": "群益通知"})
        return "ok"
    except urllib.error.HTTPError as e:
        return "Discord 回應 %s（Webhook 網址不對？）" % e.code
    except Exception as e:   # noqa: BLE001
        return "Discord 發送失敗：%s" % type(e).__name__


def find_chat_id() -> str:
    """先在 Telegram 對自己的機器人說一句話（或把機器人拉進群組後在群組說話），再按這個：
    從 getUpdates 找最新的對話 ID 存起來，並馬上傳一則確認訊息。"""
    tok = _get("tg_token")
    if not tok:
        raise ValueError("先填 Telegram Token（填好按「自動找 Chat ID」會一起存）")
    try:
        with urllib.request.urlopen("https://api.telegram.org/bot%s/getUpdates?limit=100" % tok, timeout=8) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise ValueError("Token 不對（Telegram 回 401）：到 @BotFather 重新複製")
        if e.code == 409:
            raise ValueError("這個機器人設了 Webhook，自動找不到：請手動填 Chat ID，或換一個機器人")
        raise ValueError("Telegram 回應 %s" % e.code)
    except Exception as e:   # noqa: BLE001
        raise ValueError("連不到 Telegram：%s" % type(e).__name__)
    chat: Optional[dict] = None
    for u in reversed(data.get("result") or []):
        for k in ("message", "edited_message", "channel_post", "my_chat_member", "chat_member"):
            m = u.get(k) or {}
            if m.get("chat", {}).get("id") is not None:
                chat = m["chat"]
                break
        if not chat and (u.get("callback_query") or {}).get("message"):
            chat = u["callback_query"]["message"]["chat"]
        if chat:
            break
    if chat is None:
        raise ValueError("找不到對話：請先在 Telegram 打開你的機器人按「開始」或傳一句話，再按一次（超過 24 小時的訊息會被清掉）")
    _kr().set_password(SERVICE, "tg_chat", str(chat["id"]))
    who = chat.get("title") or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or "對話"
    kind = {"private": "私訊", "group": "群組", "supergroup": "群組", "channel": "頻道"}.get(chat.get("type"), "")
    ok = send_telegram("✅ 群益 API 儀表板已連上這個%s，之後的條件通知會傳到這裡。" % (kind or "對話"))
    return "已找到並存好：%s「%s」%s" % (kind, who, "，已傳確認訊息過去 ✓" if ok == "ok" else "（確認訊息沒送出：%s）" % ok)


def send_async(text: str, tg: bool, dc: bool, done=None) -> None:
    def run():
        res = {}
        if tg:
            res["telegram"] = send_telegram(text)
        if dc:
            res["discord"] = send_discord(text)
        for k, v in res.items():
            if v != "ok":
                log.warning("%s：%s", k, v)
        if done:
            done(res)
    threading.Thread(target=run, daemon=True).start()
