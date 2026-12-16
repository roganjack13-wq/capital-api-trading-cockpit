"""cfte_messages.py — 群益 TE Client API 訊息建構器

所有函式回傳可直接丟給 ``Client.sync_send`` / ``Client.async_send`` 的 dict。
欄位與 references/03-actions.md、04-subscriptions.md 一致；
選填欄位為 None 時不會出現在輸出中（API 對空物件與多餘欄位不友善）。

用法::

    from cfte_messages import login, place_order, subscribe_quotes
    cli.sync_send(login("ID", "PASS"))
    cli.async_send(place_order(5324, {"tradableInstrumentId": 5, "side": "buy",
                                      "type": "Limit", "price": 1.0,
                                      "qty": 1, "validity": "GTC"}))
"""

from __future__ import annotations

import itertools
import time
from typing import Any, Dict, Optional

__all__ = [
    "next_request_id",
    "query_phone_and_email",
    # cert
    "query_cert_info", "send_otp", "apply_cert", "renew_cert", "remove_cert",
    # session
    "login", "logout", "get_configurations",
    # account
    "get_accounts", "get_account_details", "get_account_statements",
    # instruments / sessions
    "get_trade_sessions", "get_trade_session_status",
    "get_instruments", "get_instrument_info",
    # history / quotes (SDK 0.4.0, server-side enabled 2026-10, verified UAT 10/28 + 正式 11/09)
    "get_history_bar", "get_quotes", "HISTORY_RESOLUTIONS",
    # orders
    "get_active_orders", "get_order_history", "cancel_all_orders",
    "get_risk_details", "place_order", "modify_order", "cancel_order",
    # trades / positions
    "get_trade_report", "get_positions", "modify_position",
    "close_position", "close_all_positions",
    # subscriptions
    "command", "subscribe_quotes", "unsubscribe_quotes",
    "subscribe_trade_events", "unsubscribe_trade_events",
    "subscribe_account", "unsubscribe_account",
    "QUOTES_ST", "TRADE_EVENTS_ST", "ACCOUNTS_ST",
    "ORDER_TYPE_VALIDITY",
]

_request_id_counter = itertools.count(int(time.time() * 1000))


def next_request_id() -> int:
    """訂閱 command 用的 requestId（單調遞增）。"""
    return next(_request_id_counter)


def _compact(d: Dict[str, Any]) -> Dict[str, Any]:
    """移除值為 None 的鍵。"""
    return {k: v for k, v in d.items() if v is not None}


def _req(action: str,
         credential: Optional[Dict[str, Any]] = None,
         resource: Optional[Dict[str, Any]] = None,
         body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    msg: Dict[str, Any] = {"type": "request", "action": action}
    if credential:
        msg["credential"] = credential
    if resource:                      # 空 dict 也不送，避免 "resource": {}
        msg["resource"] = resource
    if body is not None:
        msg["body"] = body
    return msg


# ---------------------------------------------------------------- 憑證管理
# 以下五個 **只能** 用 sync_send

def query_cert_info(user_id: str, password: str) -> Dict[str, Any]:
    return _req("query_cert_info", credential={"id": user_id, "pass": password})


def query_phone_and_email(user_id: str, password: str) -> Dict[str, Any]:
    """SDK 0.4：send_otp 之前必須先查一次，回應 data.PhoneAndEmail 為遮罩後的聯絡方式清單。"""
    return _req("query_phone_and_email", credential={"id": user_id, "pass": password})


def send_otp(user_id: str, password: str,
             phone_or_email: Optional[str] = None,
             otp_channel: Optional[int] = None) -> Dict[str, Any]:
    """phone_or_email 必須是 query_phone_and_email 回傳清單中的一項（SDK 0.4 必填，缺少回 202）。
    otp_channel: 0=SMS, 1=Email, 2=自動；None 表示交由 API 自動選擇。"""
    cred: Dict[str, Any] = {"id": user_id, "pass": password}
    if phone_or_email:
        cred["phone_or_email"] = phone_or_email
    body = None if otp_channel is None else {"otp_channel": otp_channel}
    return _req("send_otp", credential=cred, body=body)


def apply_cert(user_id: str, otp: str) -> Dict[str, Any]:
    return _req("apply_cert", credential={"id": user_id}, body={"otp": otp})


def renew_cert(user_id: str, otp: str) -> Dict[str, Any]:
    return _req("renew_cert", credential={"id": user_id}, body={"otp": otp})


def remove_cert(user_id: str, password: str) -> Dict[str, Any]:
    """刪除前必須先 query_cert_info，否則回 1305。"""
    return _req("remove_cert", credential={"id": user_id, "pass": password})


# ------------------------------------------------------------ 登入 / 設定

def login(user_id: str, password: str) -> Dict[str, Any]:
    """只能 sync_send。token 有效 8 小時。"""
    return _req("login", credential={"id": user_id, "pass": password})


def logout() -> Dict[str, Any]:
    """只能 sync_send。"""
    return _req("logout")


def get_configurations() -> Dict[str, Any]:
    """登入後的第一個請求。取得 *Config 表頭、rateLimits、customerAccess。"""
    return _req("get_configurations")


# ---------------------------------------------------------------- 帳號帳務

def get_accounts() -> Dict[str, Any]:
    return _req("get_accounts")


def get_account_details(account_id: int) -> Dict[str, Any]:
    return _req("get_account_details", resource={"account_id": account_id})


def get_account_statements(account_id: int,
                           from_ms: Optional[int] = None,
                           to_ms: Optional[int] = None,
                           operation_id: Optional[int] = None,
                           number_of_lines: Optional[int] = None) -> Dict[str, Any]:
    """時間區間模式 (from/to) 與游標分頁模式 (operation_id/number_of_lines) 互斥。"""
    range_mode = from_ms is not None or to_ms is not None
    page_mode = operation_id is not None or number_of_lines is not None
    if range_mode and page_mode:
        raise ValueError("from/to 不可與 operation_id/number_of_lines 混用")
    if operation_id is not None and number_of_lines is None:
        raise ValueError("operation_id 必須與 number_of_lines 一起使用")
    if operation_id is not None and operation_id <= 0:
        raise ValueError("operation_id 必須 > 0")
    if number_of_lines is not None and number_of_lines <= 0:
        raise ValueError("number_of_lines 必須 > 0")
    if from_ms is not None and to_ms is not None and to_ms < from_ms:
        raise ValueError("to 必須 >= from")

    resource = _compact({
        "account_id": account_id,
        "from": from_ms,
        "to": to_ms,
        "operation_id": operation_id,
        "number_of_lines": number_of_lines,
    })
    return _req("get_account_statements", resource=resource)


# ------------------------------------------------------- 交易時段 / 商品

def get_trade_sessions() -> Dict[str, Any]:
    return _req("get_trade_sessions")


def get_trade_session_status() -> Dict[str, Any]:
    return _req("get_trade_session_status")


def get_instruments(account_id: int,
                    type_: Optional[str] = None) -> Dict[str, Any]:
    return _req("get_instruments",
                resource=_compact({"account_id": account_id, "type": type_}))


def get_instrument_info(account_id: int, instrument_id: int) -> Dict[str, Any]:
    """只能 async_send。"""
    return _req("get_instrument_info",
                resource={"account_id": account_id, "instrument_id": instrument_id})


def get_history_bar(account_id: int, instrument_id: int, resolution: str,
                    from_ms: int, to_ms: int, sort_order: str = "ASC") -> Dict[str, Any]:
    """歷史 K 線（文件 §9.7，UAT 實測 2026-10-28）。resolution 為 EV 寫法 1m/5m/15m/30m/1H/4H/1D/1W/1M（大小寫敏感）。
    單次回應超過約 10 萬根 / 9 MB 會整筆失敗（error_code 1 system error）；無資料時 data 只有 s=no_data。"""
    return _req("get_history_bar",
                resource={"account_id": account_id, "instrument_id": instrument_id, "resolution": resolution,
                          "from": from_ms, "to": to_ms, "sort_order": sort_order})


HISTORY_RESOLUTIONS = ("1m", "5m", "15m", "30m", "1H", "4H", "1D", "1W", "1M")


def get_quotes(account_id: int, instrument_id: int) -> Dict[str, Any]:
    """現價快照（文件 §9.6）。回 data.d = {ap, bp, as, bs}；休市或極薄市場可能回空 dict（正式 11/09 USDJPY 06:21）。
    速率 QUOTES = 10 次/秒，超過回 error_code 1 'Your rate limit is exceeded'。"""
    return _req("get_quotes", resource={"account_id": account_id, "instrument_id": instrument_id})


# ---------------------------------------------------------------- 訂單管理

def get_active_orders(account_id: int,
                      instrument_id: Optional[int] = None,
                      from_ms: Optional[int] = None,
                      to_ms: Optional[int] = None) -> Dict[str, Any]:
    return _req("get_active_orders", resource=_compact({
        "account_id": account_id,
        "instrument_id": instrument_id,
        "from": from_ms,
        "to": to_ms,
    }))


def get_order_history(account_id: int,
                      from_ms: Optional[int] = None,
                      to_ms: Optional[int] = None,
                      instrument_id: Optional[int] = None,
                      order_id: Optional[int] = None,
                      position_id: Optional[int] = None) -> Dict[str, Any]:
    return _req("get_order_history", resource=_compact({
        "account_id": account_id,
        "from": from_ms,
        "to": to_ms,
        "instrument_id": instrument_id,
        "order_id": order_id,
        "position_id": position_id,
    }))


def cancel_all_orders(account_id: int,
                      instrument_id: Optional[int] = None) -> Dict[str, Any]:
    """不可逆的批次操作 — 生產環境請加二次確認。"""
    return _req("cancel_all_orders", resource=_compact({
        "account_id": account_id,
        "instrument_id": instrument_id,
    }))


# -------------------------------------------------------------------- 下單

#: 官方支援的 (order type, validity) 組合
ORDER_TYPE_VALIDITY = {
    "Market": {"FOK"},
    "Limit": {"GTC", "GTD"},
    "Stop": {"GTC", "GTD"},
    "StopLimit": {"GTC", "GTD"},
    "TrailingStop": {"GTC"},
}


def get_risk_details(account_id: int,
                     instrument_id: int,
                     quantity: int,
                     type_: str,
                     side: str,
                     price: Optional[float] = None,
                     stop_price: Optional[float] = None,
                     open_close: Optional[str] = None) -> Dict[str, Any]:
    """下單前的保證金/費用試算。

    兩個實測踩到的坑：

    * ``type_`` 這裡用**小寫**（``"limit"``），而 ``place_order`` 的 ``body["type"]``
      用首字大寫（``"Limit"``）。兩邊不一致，別自己統一。
    * ``quantity`` 必須是**整數**。FOREX 的 ``minLot`` 是 0.01，``place_order`` 收得下
      ``qty=0.01``，但同樣的值丟給 ``get_risk_details`` 會被打回
      ``202 resource.quantity invalid``。試算時請改用整數手數。
    """
    if isinstance(quantity, float) and not quantity.is_integer():
        raise ValueError(
            "get_risk_details 的 quantity 必須是整數（實測小數會回 202 "
            "resource.quantity invalid）；place_order 的 qty 才可以是小數手數"
        )
    quantity = int(quantity)
    return _req("get_risk_details", resource=_compact({
        "account_id": account_id,
        "instrument_id": instrument_id,
        "quantity": quantity,
        "type": type_,
        "side": side,
        "price": price,
        "stop_price": stop_price,
        "open_close": open_close,
    }))


def place_order(account_id: int,
                body: Dict[str, Any],
                request_id: Optional[str] = None,
                validate: bool = True) -> Dict[str, Any]:
    """下單。body 為 EV submit-order 的原始 request body。

    body 常用欄位：tradableInstrumentId, side, type, qty, price, validity
    這裡的 type 使用首字大寫（"Limit"），與 get_risk_details 的小寫不同。
    """
    if validate:
        otype = body.get("type")
        validity = body.get("validity")
        allowed = ORDER_TYPE_VALIDITY.get(otype)
        if allowed is not None and validity is not None and validity not in allowed:
            raise ValueError(
                "不支援的組合: type=%s validity=%s（該 type 只支援 %s）"
                % (otype, validity, sorted(allowed))
            )
    resource = _compact({"account_id": account_id, "request_id": request_id})
    return _req("place_order", resource=resource, body=body)


def modify_order(order_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
    return _req("modify_order", resource={"order_id": order_id}, body=body)


def cancel_order(order_id: int) -> Dict[str, Any]:
    return _req("cancel_order", resource={"order_id": order_id})


# ---------------------------------------------------------- 成交 / 倉位

def get_trade_report(account_id: int,
                     from_ms: Optional[int] = None,
                     to_ms: Optional[int] = None,
                     position_id: Optional[int] = None,
                     number_of_lines: Optional[int] = None,
                     cursor_event_id: Optional[int] = None) -> Dict[str, Any]:
    """區間模式 (from/to/position_id) 與分頁模式 (number_of_lines/cursor_event_id) 互斥。"""
    range_mode = any(v is not None for v in (from_ms, to_ms, position_id))
    page_mode = any(v is not None for v in (number_of_lines, cursor_event_id))
    if range_mode and page_mode:
        raise ValueError("區間模式與分頁模式不可混用")
    if cursor_event_id is not None and number_of_lines is None:
        raise ValueError("cursor_event_id 必須與 number_of_lines 一起使用")

    return _req("get_trade_report", resource=_compact({
        "account_id": account_id,
        "from": from_ms,
        "to": to_ms,
        "position_id": position_id,
        "number_of_lines": number_of_lines,
        "cursor_event_id": cursor_event_id,
    }))


def get_positions(account_id: int,
                  instrument_id: Optional[int] = None) -> Dict[str, Any]:
    return _req("get_positions", resource=_compact({
        "account_id": account_id,
        "instrument_id": instrument_id,
    }))


def modify_position(position_id: int,
                    stop_loss: Optional[float] = None,
                    take_profit: Optional[float] = None,
                    trailing_offset: Optional[float] = None) -> Dict[str, Any]:
    body = _compact({
        "stopLoss": stop_loss,
        "takeProfit": take_profit,
        "trailingOffset": trailing_offset,
    })
    if not body:
        raise ValueError("modify_position 至少要指定一個欄位")
    return _req("modify_position", resource={"position_id": position_id}, body=body)


def close_position(position_id: int) -> Dict[str, Any]:
    return _req("close_position", resource={"position_id": position_id})


def close_all_positions(account_id: int,
                        instrument_id: Optional[int] = None) -> Dict[str, Any]:
    """不可逆的批次操作 — 生產環境請加二次確認。"""
    return _req("close_all_positions", resource=_compact({
        "account_id": account_id,
        "instrument_id": instrument_id,
    }))


# ---------------------------------------------------------------- 訂閱指令
# 全部 **只能** 用 async_send

#: quotes 支援的 st。官方列表含 trades，但 OTC 櫃檯不支援、訂了無資料，故排除。
QUOTES_ST = frozenset({"level1", "level2", "dailyBar", "candles"})
TRADE_EVENTS_ST = frozenset({
    "orders", "openPositions", "closePositions",
    "executions", "riskRules", "marginWarning", "stopOut",
})
ACCOUNTS_ST = frozenset({"account", "accountDetailsData"})

_TOPICS = frozenset({"quotes", "trade_events", "accounts"})


def command(topic: str,
            event: str,
            payload: Dict[str, Any],
            request_id: Optional[int] = None) -> Dict[str, Any]:
    """通用訂閱指令建構器。"""
    if topic not in _TOPICS:
        raise ValueError("topic 必須是 %s" % sorted(_TOPICS))
    if event not in ("subscribe", "unsubscribe"):
        raise ValueError("event 必須是 subscribe 或 unsubscribe")
    return {
        "type": "command",
        "topic": topic,
        "body": {
            "event": event,
            "requestId": next_request_id() if request_id is None else request_id,
            "payload": payload,
        },
    }


def _quotes_payload(ti_id: int, account_id: int, st: str,
                    resolution: Optional[str]) -> Dict[str, Any]:
    if st not in QUOTES_ST:
        raise ValueError("st 必須是 %s（trades 因 OTC 不支援已排除）" % sorted(QUOTES_ST))
    if st == "candles":
        if not (resolution and resolution.strip()):
            raise ValueError("candles 訂閱必須提供 resolution，例如 '1m'")
    elif resolution:
        raise ValueError("resolution 只有 st='candles' 時可用")
    payload = {"tiId": ti_id, "accountId": account_id, "st": st}
    if st == "candles":
        payload["resolution"] = resolution
    return payload


def subscribe_quotes(ti_id: int, account_id: int, st: str = "level1",
                     resolution: Optional[str] = None,
                     request_id: Optional[int] = None) -> Dict[str, Any]:
    return command("quotes", "subscribe",
                   _quotes_payload(ti_id, account_id, st, resolution), request_id)


def unsubscribe_quotes(ti_id: int, account_id: int, st: str = "level1",
                       resolution: Optional[str] = None,
                       request_id: Optional[int] = None) -> Dict[str, Any]:
    return command("quotes", "unsubscribe",
                   _quotes_payload(ti_id, account_id, st, resolution), request_id)


def subscribe_trade_events(account_id: int, st: str,
                           request_id: Optional[int] = None) -> Dict[str, Any]:
    if st not in TRADE_EVENTS_ST:
        raise ValueError("st 必須是 %s" % sorted(TRADE_EVENTS_ST))
    return command("trade_events", "subscribe",
                   {"accountId": account_id, "st": st}, request_id)


def unsubscribe_trade_events(account_id: int, st: Optional[str] = None,
                             request_id: Optional[int] = None) -> Dict[str, Any]:
    """st 省略 = 退訂該帳戶全部交易事件。"""
    if st is not None and st not in TRADE_EVENTS_ST:
        raise ValueError("st 必須是 %s" % sorted(TRADE_EVENTS_ST))
    payload = _compact({"accountId": account_id, "st": st})
    return command("trade_events", "unsubscribe", payload, request_id)


def subscribe_account(account_id: int, st: str = "accountDetailsData",
                      request_id: Optional[int] = None) -> Dict[str, Any]:
    if st not in ACCOUNTS_ST:
        raise ValueError("st 必須是 %s" % sorted(ACCOUNTS_ST))
    return command("accounts", "subscribe",
                   {"accountId": account_id, "st": st}, request_id)


def unsubscribe_account(account_id: int, st: str = "accountDetailsData",
                        request_id: Optional[int] = None) -> Dict[str, Any]:
    if st not in ACCOUNTS_ST:
        raise ValueError("st 必須是 %s" % sorted(ACCOUNTS_ST))
    return command("accounts", "unsubscribe",
                   {"accountId": account_id, "st": st}, request_id)
