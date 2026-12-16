"""cfte_client.py — 群益 TE Client API 的高階封裝

把官方 ``capitalfutures_te_api.Client`` 包成一個好用的 session：

* 等待 ``CONNECTED`` 事件
* ``sync_send`` 序列化（避免 301 API_ERROR_REQUEST_BUSY）
* ``async_send`` 的 request 用 seq 對應回應，包成同步呼叫
* 訂閱 command 用 requestId 對應 ack
* stream 資料分派給你註冊的 handler
* 斷線／token 過期事件通知
* 記住訂閱清單，重連後可一鍵重放

需求：Windows x64、Python 3.10+、已安裝 capitalfutures_te_api wheel。

最小用法::

    from cfte_client import CfteSession

    with CfteSession("./client.config.toml") as s:
        s.connect()
        s.ensure_cert(USER_ID, PASSWORD)          # query_cert_info + 到期檢查
        s.login(USER_ID, PASSWORD)
        cfg = s.get_configurations()
        accounts = s.request(msg.get_accounts())
        acc_id = accounts["d"]["accounts"][0]["id"]

        s.add_stream_handler(lambda obj: print("tick", obj))
        s.subscribe_and_wait(msg.subscribe_quotes(202, acc_id, "level1"))
        time.sleep(30)
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from capitalfutures_te_api import Client as _NativeClient
from capitalfutures_te_api.capitalfutures_te_api_native import CtevEventType

import cfte_messages as msg

__all__ = [
    "CfteSession", "CfteError", "ApiError", "NotConnected",
    "unwrap", "is_ok", "error_of", "rows_to_dicts", "config_columns",
]

log = logging.getLogger("cfte")


# ------------------------------------------------------------------ 例外

class CfteError(Exception):
    """本封裝拋出的基底例外。"""


class NotConnected(CfteError):
    """尚未收到 CONNECTED，或連線已斷開。"""


class ApiError(CfteError):
    """API 回了非 0 的 error_code，或 EV 回了 s != "ok"。"""

    def __init__(self, action: str, code: int, message: str,
                 response: Optional[Dict[str, Any]] = None) -> None:
        super().__init__("%s failed: error_code=%s %s" % (action, code, message))
        self.action = action
        self.code = code
        self.message = message
        self.response = response or {}


# ------------------------------------------------------------ 回應工具

def _envelope(rsp: Dict[str, Any]) -> Dict[str, Any]:
    """取回應中的資料段。

    文件在不同章節分別使用 ``data`` 與 ``body`` 承載同樣的內容，
    因此兩個都試（以實際收到的為準）。
    """
    for key in ("data", "body"):
        val = rsp.get(key)
        if isinstance(val, dict):
            return val
    return {}


def is_ok(rsp: Dict[str, Any]) -> bool:
    """外層 error_code 與 EV 內層 s 都要是成功。"""
    if not isinstance(rsp, dict) or not rsp:
        return False
    if rsp.get("error_code", -1) != 0:
        return False
    env = _envelope(rsp)
    s = env.get("s")
    return s is None or str(s).lower() == "ok"


def error_of(rsp: Dict[str, Any]) -> Tuple[int, str]:
    """取出 (error_code, 訊息)。EV 的 errmsg 也會被帶出來。"""
    if not isinstance(rsp, dict) or not rsp:
        return -1, "empty response (send failed / not connected)"
    code = rsp.get("error_code", -1)
    parts = []
    if rsp.get("error_message"):
        parts.append(str(rsp["error_message"]))
    env = _envelope(rsp)
    if env.get("errmsg"):
        parts.append(str(env["errmsg"]))
    return code, " | ".join(parts) if parts else ""


def unwrap(rsp: Dict[str, Any], action: str = "request") -> Dict[str, Any]:
    """成功則回傳 EV 的資料段（通常是 ``{"s": "ok", "d": {...}}``），否則拋 ApiError。"""
    if not is_ok(rsp):
        code, message = error_of(rsp)
        raise ApiError(action, code, message, rsp)
    return _envelope(rsp)


# ------------------------------------------------------------------ Session

_Subscription = Tuple[str, str, str]   # (topic, st, payload_json)


class CfteSession:
    """群益 TE Client API 的一個連線 session。"""

    def __init__(self,
                 config_path: str = "./client.config.toml",
                 *,
                 default_timeout: float = 30.0,
                 raw_callback: Optional[Callable[[int, int, bytes], None]] = None) -> None:
        """
        :param config_path: client.config.toml 路徑
        :param default_timeout: async request / ack 的預設等待秒數
        :param raw_callback: 額外的原始 callback（debug 用），會在內部處理前被呼叫
        """
        self.config_path = config_path
        self.default_timeout = default_timeout
        self._raw_callback = raw_callback

        self._cli = _NativeClient()
        self._started = False
        self._closed = False
        self._closing = False

        # 事件旗標
        self._connected = threading.Event()
        self._disconnected = threading.Event()
        self.disconnect_reason = ""
        self.logged_in = False
        self.token_expiration: Optional[int] = None
        # Masked contact (phone / email) the last OTP was sent to, for user-facing messages.
        self.last_otp_contact: Optional[str] = None

        # sync_send 序列化（同一 Client 同時只能一筆在途）
        self._sync_lock = threading.Lock()
        # 所有進入原生 DLL 的送出呼叫（sync_send / async_send）都串在這把鎖後面，而且
        # **回呼執行緒永遠不拿這把鎖**。背景（2026-10-23、10-29 08:59、10-29 15:05 三次整個
        # 後端凍結，HTTP 也死、對群益的 socket 停在 CloseWait）：request_raw / subscribe_and_wait
        # 以前是「持有 _pending_lock / _ack_lock 的同時呼叫 async_send」，而 SDK 回呼執行緒在
        # _handle_response / _handle_ack 也要拿同一把鎖。原生 AsyncSend 內部會等傳輸執行緒的
        # mutex，傳輸執行緒卻正卡在回呼裡等我們的 Python 鎖 → 互等死結；AsyncSend 又沒放 GIL，
        # 整個直譯器跟著停（連 remote_exec 都注入不進去）。所以原則：拿著回呼也會用的鎖時，
        # 絕不呼叫原生函式；回應比 slot 登記早到的情況由 _orphan_responses / _orphan_acks 接住。
        self._send_lock = threading.RLock()

        # async request 的 seq 對應
        self._pending_lock = threading.RLock()
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._orphan_responses: Dict[int, Dict[str, Any]] = {}

        # 訂閱 ack 的 requestId 對應
        self._ack_lock = threading.RLock()
        self._pending_acks: Dict[str, Dict[str, Any]] = {}
        self._orphan_acks: Dict[str, Dict[str, Any]] = {}

        # 協議層拒絕（未知 action / type / topic）：走 COMMAND_REPLY 且沒有 requestId
        self._proto_lock = threading.Lock()
        self._proto_event = threading.Event()
        self._proto_error: Optional[Dict[str, Any]] = None

        # handlers
        self._stream_handlers: List[Callable[[Dict[str, Any]], None]] = []
        self._event_handlers: List[Callable[[Dict[str, Any]], None]] = []
        self._response_handlers: List[Callable[[Dict[str, Any], int], None]] = []

        # 目前訂閱（供重連後重放）
        self._subs_lock = threading.Lock()
        self._subscriptions: Dict[_Subscription, Dict[str, Any]] = {}

        # topic 流狀態
        self.stream_ready: Dict[str, bool] = {}
        self.all_streams_closed = False

    # -------------------------------------------------- context manager

    def __enter__(self) -> "CfteSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------- 連線生命週期

    def start(self) -> None:
        """呼叫 ``Client.init``。失敗拋 CfteError。"""
        if self._started:
            return
        if not self._cli.init(self.config_path, self._on_native_event):
            raise CfteError(
                "Client.init 失敗：檢查 %s 是否存在、SKWebCALib.dll/SecuCompx64.dll "
                "路徑是否正確、以及 VC++ Redistributable x64 是否已安裝"
                % self.config_path
            )
        self._started = True
        log.info("client initialized, sdk version=%s", self.version())

    def connect(self, timeout: float = 30.0) -> None:
        """``init`` 並等待 ``CONNECTED`` 事件。"""
        self.start()
        if not self._connected.wait(timeout):
            if self._disconnected.is_set():
                raise NotConnected("DISCONNECTED: %s" % self.disconnect_reason)
            raise NotConnected(
                "等待 CONNECTED 逾時 (%.0fs)。確認 host/port 可達且在專線/VPN 內" % timeout
            )
        log.info("CONNECTED")

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set() and not self._disconnected.is_set()

    def version(self) -> str:
        return self._cli.version()

    def close(self) -> None:
        """登出（若已登入）並釋放資源。可重複呼叫。"""
        if self._closed or self._closing:
            return
        self._closing = True
        try:
            # 先登出（此時 _closed 仍為 False，sync 才送得出去）
            if self.logged_in and self.is_connected:
                try:
                    self.logout()
                except Exception as exc:            # noqa: BLE001 - 關閉流程不應再拋
                    log.warning("logout during close failed: %s", exc)
        finally:
            self._closed = True
            self._wake_all_waiters()
            try:
                self._cli.close()
            except Exception as exc:                # noqa: BLE001
                log.warning("client.close failed: %s", exc)

    # --------------------------------------------------------- handlers

    def add_stream_handler(self, fn: Callable[[Dict[str, Any]], None]) -> None:
        """註冊訂閱資料 (STREAM) 的處理函式。可註冊多個。"""
        self._stream_handlers.append(fn)

    def add_event_handler(self, fn: Callable[[Dict[str, Any]], None]) -> None:
        """註冊系統事件 (EVENT) 的處理函式：CONNECTED / DISCONNECTED /
        STREAM_READY / STREAM_BREAKDOWN / ALL_STREAMS_CLOSED。"""
        self._event_handlers.append(fn)

    def add_response_handler(self, fn: Callable[[Dict[str, Any], int], None]) -> None:
        """註冊所有非同步回應的旁路處理函式 ``fn(obj, seq)``。"""
        self._response_handlers.append(fn)

    # ----------------------------------------------------- 原始 callback

    def _on_native_event(self, event_type: int, seq: int, payload: bytes) -> None:
        # 這是 SDK 執行緒，**絕不能**在這裡呼叫 sync_send。
        if self._raw_callback is not None:
            try:
                self._raw_callback(event_type, seq, payload)
            except Exception:                       # noqa: BLE001
                log.exception("raw_callback raised")

        try:
            # reason 可能夾帶舊編碼字元，必須 errors="replace"
            obj = json.loads(payload.decode("utf-8", errors="replace"))
        except Exception:                           # noqa: BLE001
            log.warning("undecodable payload type=%s seq=%s: %r", event_type, seq, payload[:200])
            return

        try:
            if event_type == CtevEventType.EVENT:
                self._handle_event(obj)
            elif event_type == CtevEventType.STREAM:
                self._handle_stream(obj)
            elif event_type == CtevEventType.RESPONSE:
                self._handle_response(obj, seq)
            elif event_type == CtevEventType.COMMAND_REPLY:
                self._handle_command_reply(obj)
            else:
                log.debug("unknown event_type=%s seq=%s obj=%s", event_type, seq, obj)
        except Exception:                           # noqa: BLE001
            log.exception("callback handling failed (event_type=%s)", event_type)

    def _handle_event(self, obj: Dict[str, Any]) -> None:
        name = obj.get("event")
        topic = obj.get("topic")

        # 實測（0.3 / 2026-08）：訂閱 ack 是走 EVENT(1) 送來的，不是文件說的
        # COMMAND_REPLY(4)，而且是扁平結構，沒有 type / topic，也沒有巢狀 data：
        #   {"event":"SUBSCRIBE","requestId":"1787192958654","s":"ok"}
        # 系統事件（CONNECTED 等）則一定帶 "type":"event"。以此區分。
        if obj.get("requestId") is not None and "s" in obj:
            self._handle_ack(str(obj.get("requestId")), obj)
            return

        if name == "CONNECTED":
            self._disconnected.clear()
            self._connected.set()
        elif name == "DISCONNECTED":
            self.disconnect_reason = obj.get("reason", "")
            self.logged_in = False
            self._disconnected.set()
            self._connected.clear()
            log.warning("DISCONNECTED: %s", self.disconnect_reason)
            self._wake_all_waiters()
        elif name == "STREAM_READY":
            if topic:
                self.stream_ready[topic] = True
            log.info("STREAM_READY topic=%s", topic)
        elif name == "STREAM_BREAKDOWN":
            if topic:
                self.stream_ready[topic] = False
            # 之後該 topic 的資料只是快照，不可作為交易/結算依據
            log.warning("STREAM_BREAKDOWN topic=%s reason=%s — 該 topic 資料僅為快照",
                        topic, obj.get("reason", ""))
        elif name == "ALL_STREAMS_CLOSED":
            self.all_streams_closed = True
            self.logged_in = False
            self.stream_ready.clear()
            log.warning("ALL_STREAMS_CLOSED: %s — 需要重新 login 並重訂閱",
                        obj.get("reason", ""))

        for fn in list(self._event_handlers):
            try:
                fn(obj)
            except Exception:                       # noqa: BLE001
                log.exception("event handler raised")

    def _handle_stream(self, obj: Dict[str, Any]) -> None:
        for fn in list(self._stream_handlers):
            try:
                fn(obj)
            except Exception:                       # noqa: BLE001
                log.exception("stream handler raised")

    def _handle_response(self, obj: Dict[str, Any], seq: int) -> None:
        with self._pending_lock:
            slot = self._pending.pop(seq, None)
            if slot is None:
                # 回應比 async_send 的回傳值還早到，先寄存
                self._orphan_responses[seq] = obj
            else:
                slot["rsp"] = obj
                slot["event"].set()

        for fn in list(self._response_handlers):
            try:
                fn(obj, seq)
            except Exception:                       # noqa: BLE001
                log.exception("response handler raised")

    def _handle_command_reply(self, obj: Dict[str, Any]) -> None:
        """COMMAND_REPLY(4) 分支。

        實測 0.3：訂閱 ack **不**走這裡（走 EVENT）。這裡實際收到的是
        **協議層的拒絕**，seq 恆為 0、沒有 requestId，例如::

            {"type":"response","action":"no_such_action","error_code":200,
             "error_message":"unsupported action: no_such_action"}
            {"type":"ack","topic":"banana","error_code":200,
             "error_message":"unsupported topic: banana"}

        仍相容文件描述的巢狀 ack 結構。
        """
        data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
        rid = data.get("requestId")
        if rid is not None:
            self._handle_ack(str(rid), obj)
            return

        # 協議層拒絕：記錄下來，並喚醒所有等待中的 ack（我們送的那筆被打回了）
        log.warning("protocol rejection: %s", json.dumps(obj, ensure_ascii=False)[:300])
        with self._proto_lock:
            self._proto_error = obj
            self._proto_event.set()
        with self._ack_lock:
            for slot in self._pending_acks.values():
                slot["proto_error"] = obj
                slot["event"].set()
            self._pending_acks.clear()

    def _clear_protocol_error(self) -> None:
        with self._proto_lock:
            self._proto_error = None
            self._proto_event.clear()

    def _take_protocol_error(self, timeout: float) -> Optional[Dict[str, Any]]:
        if not self._proto_event.wait(timeout):
            return None
        with self._proto_lock:
            err = self._proto_error
            self._proto_error = None
            self._proto_event.clear()
        return err

    def _handle_ack(self, rid: str, obj: Dict[str, Any]) -> None:
        with self._ack_lock:
            slot = self._pending_acks.pop(rid, None)
            if slot is None:
                self._orphan_acks[rid] = obj
            else:
                slot["rsp"] = obj
                slot["event"].set()

    def _wake_all_waiters(self) -> None:
        with self._pending_lock:
            for slot in self._pending.values():
                slot["aborted"] = True
                slot["event"].set()
            self._pending.clear()
        with self._ack_lock:
            for slot in self._pending_acks.values():
                slot["aborted"] = True
                slot["event"].set()
            self._pending_acks.clear()

    # ------------------------------------------------------------ 送訊息

    def sync(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """``sync_send``（已加鎖序列化）。回傳原始 response dict。

        只用於：憑證管理五個 action、login、logout、get_configurations。
        """
        self._require_connected()
        with self._sync_lock, self._send_lock:
            rsp = self._cli.sync_send(request)
        if not rsp:
            raise CfteError(
                "sync_send 回傳空回應（action=%s）。可能尚未 CONNECTED、"
                "client 已 close，或請求序列化失敗" % request.get("action")
            )
        return rsp

    def sync_ok(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """``sync`` 且檢查成功，回傳 EV 資料段；失敗拋 ApiError。"""
        rsp = self.sync(request)
        return unwrap(rsp, str(request.get("action", "request")))

    def send(self, message: Dict[str, Any]) -> int:
        """``async_send``（不等回應）。request 回傳 seq，command 回傳 0。"""
        self._require_connected()
        with self._send_lock:
            return self._cli.async_send(message)

    def request(self, request: Dict[str, Any],
                timeout: Optional[float] = None) -> Dict[str, Any]:
        """非同步送出 request 並等待對應的 RESPONSE，回傳 EV 資料段。

        失敗拋 ApiError；逾時拋 TimeoutError。
        """
        rsp = self.request_raw(request, timeout)
        return unwrap(rsp, str(request.get("action", "request")))

    def request_raw(self, request: Dict[str, Any],
                    timeout: Optional[float] = None) -> Dict[str, Any]:
        """同 ``request``，但回傳未經檢查的原始 response dict。"""
        self._require_connected()
        timeout = self.default_timeout if timeout is None else timeout
        action = request.get("action")

        self._clear_protocol_error()
        # 原生呼叫不可在 _pending_lock 內（見 __init__ 的 _send_lock 說明）
        with self._send_lock:
            seq = self._cli.async_send(request)
        with self._pending_lock:
            early = self._orphan_responses.pop(seq, None)
            if early is not None:
                return early
            slot: Dict[str, Any] = {"event": threading.Event(),
                                    "rsp": None, "aborted": False}
            self._pending[seq] = slot

        # 實測：request 被協議層擋下時 async_send 回 0，且回應改走 COMMAND_REPLY(seq=0)，
        # 永遠不會有對應 seq 的 RESPONSE。不特別處理的話會白等一個 timeout。
        if seq == 0:
            with self._pending_lock:
                self._pending.pop(seq, None)
            err = self._take_protocol_error(3.0)
            if err is not None:
                code, message = error_of(err)
                raise ApiError(str(action), code, message, err)
            raise CfteError(
                "async_send(%s) 回傳 0：請求在送出前就被擋下（未知 action / type，"
                "或訊息結構不合法），且未收到說明訊息" % action
            )

        if not slot["event"].wait(timeout):
            with self._pending_lock:
                self._pending.pop(seq, None)
            raise TimeoutError("等待 %s 回應逾時 (%.1fs, seq=%s)" % (action, timeout, seq))

        if slot.get("aborted"):
            raise NotConnected("等待 %s 回應期間連線中斷：%s"
                               % (action, self.disconnect_reason))
        return slot["rsp"] or {}

    # ------------------------------------------------------------ 訂閱

    def subscribe_and_wait(self, cmd: Dict[str, Any],
                           timeout: Optional[float] = None) -> Dict[str, Any]:
        """送出訂閱／取消訂閱 command 並等待 ack。

        注意：broker 不保證 ack 早於 stream data 到達，所以資料可能在 ack 之前
        就開始流入 handler。這裡等 ack 只是為了確認訂閱被接受。
        """
        self._require_connected()
        timeout = self.default_timeout if timeout is None else timeout
        body = cmd.get("body") or {}
        rid = str(body.get("requestId", ""))
        if not rid:
            raise ValueError("command 缺少 body.requestId")

        self._clear_protocol_error()
        # command 的 async_send 正常就回 0，不能用回傳值判斷成敗。
        # 原生呼叫不可在 _ack_lock 內（見 __init__ 的 _send_lock 說明）
        with self._send_lock:
            self._cli.async_send(cmd)
        with self._ack_lock:
            early = self._orphan_acks.pop(rid, None)
            if early is not None:
                ack = early
                slot = None
            else:
                slot = {"event": threading.Event(), "rsp": None,
                        "aborted": False, "proto_error": None}
                self._pending_acks[rid] = slot
                ack = None

        if slot is not None:
            if not slot["event"].wait(timeout):
                with self._ack_lock:
                    self._pending_acks.pop(rid, None)
                raise TimeoutError(
                    "等待 %s %s ack 逾時 (%.1fs, requestId=%s)。"
                    "payload 欄位不合法時 broker 可能直接靜默丟棄，不會有任何回應"
                    % (cmd.get("topic"), body.get("event"), timeout, rid))
            if slot.get("proto_error"):
                err = slot["proto_error"]
                code, message = error_of(err)
                raise ApiError("%s %s" % (cmd.get("topic"), body.get("event")),
                               code, message, err)
            if slot.get("aborted"):
                raise NotConnected("等待 ack 期間連線中斷：%s" % self.disconnect_reason)
            ack = slot["rsp"] or {}

        # 扁平（實測）與巢狀（文件）兩種 ack 結構都接受
        raw = ack or {}
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        if str(data.get("s", "")).lower() != "ok":
            raise ApiError(
                "%s %s" % (cmd.get("topic"), body.get("event")),
                -1, json.dumps(ack, ensure_ascii=False), ack
            )

        self._track_subscription(cmd)
        return ack

    def _track_subscription(self, cmd: Dict[str, Any]) -> None:
        body = cmd.get("body") or {}
        payload = body.get("payload") or {}
        topic = str(cmd.get("topic"))
        key = (topic, str(payload.get("st", "")),
               json.dumps(payload, sort_keys=True, ensure_ascii=False))
        with self._subs_lock:
            if body.get("event") == "subscribe":
                self._subscriptions[key] = dict(payload)
            else:
                self._subscriptions.pop(key, None)

    def active_subscriptions(self) -> List[Tuple[str, Dict[str, Any]]]:
        """目前記錄的訂閱清單 ``[(topic, payload), ...]``。"""
        with self._subs_lock:
            return [(k[0], dict(v)) for k, v in self._subscriptions.items()]

    def resubscribe_all(self, timeout: Optional[float] = None) -> None:
        """重連並重新登入後，照記錄的清單重放全部訂閱。

        SDK 不會自動恢復訂閱，重連後**必須**呼叫這個（或自己重訂）。
        """
        for topic, payload in self.active_subscriptions():
            cmd = msg.command(topic, "subscribe", dict(payload))
            try:
                self.subscribe_and_wait(cmd, timeout)
                log.info("resubscribed topic=%s payload=%s", topic, payload)
            except Exception as exc:                # noqa: BLE001
                log.error("resubscribe failed topic=%s payload=%s: %s", topic, payload, exc)

    # ------------------------------------------------------ 憑證 / 登入

    def query_cert_info(self, user_id: str, password: str) -> Dict[str, Any]:
        """回傳原始 response（不拋例外），讓呼叫端依 error_code 走憑證流程。"""
        return self.sync(msg.query_cert_info(user_id, password))

    @staticmethod
    def cert_info(rsp: Dict[str, Any]) -> Dict[str, str]:
        """從 query_cert_info 回應取出 CertificateInfo（NTA / NTB）。"""
        env = _envelope(rsp)
        info = env.get("CertificateInfo")
        if isinstance(info, dict):
            return info
        d = env.get("d")
        if isinstance(d, dict) and isinstance(d.get("CertificateInfo"), dict):
            return d["CertificateInfo"]
        return {}

    @staticmethod
    def cert_valid_to(info: Dict[str, str]) -> Optional[datetime]:
        """憑證到期時間。

        實測（2026-08-20 當天申請憑證）得到 NTB=20260820102303（申請當下）、
        NTA=20260903235959（兩週後），確認 **NTA = 到期 (notAfter)、
        NTB = 生效 (notBefore)**，與 X.509 慣例一致，官方欄位表寫反了。
        這裡仍取兩者中較晚的，對兩種解讀都安全。
        """
        stamps = []
        for key in ("NTA", "NTB"):
            raw = info.get(key)
            if not raw:
                continue
            try:
                stamps.append(datetime.strptime(str(raw), "%Y%m%d%H%M%S"))
            except ValueError:
                log.warning("無法解析憑證時間 %s=%r", key, raw)
        return max(stamps) if stamps else None

    def ensure_cert(self, user_id: str, password: str,
                    *,
                    renew_before_days: int = 7,
                    otp_provider: Optional[Callable[[], str]] = None,
                    request_otp: bool = True) -> Dict[str, Any]:
        """查詢憑證；必要時走安裝／展期流程。

        :param renew_before_days: 距到期少於這天數就嘗試展期。
                             注意測試環境的憑證效期只有 14 天，設太大會一申請完就想展期。
        :param otp_provider: 回傳 OTP 字串的函式（例如 ``lambda: input("OTP: ")``）。
                             未提供時，遇到需要 OTP 的情況會拋 CfteError 而不是自動處理。
        :param request_otp: False = 不再發送驗證碼，直接用 otp_provider 的值（使用者已拿到
                             上一次發的簡訊碼時用；再發一次會讓手上的碼作廢）。
        :return: 最後一次 ``query_cert_info`` 的原始回應
        """
        rsp = self.query_cert_info(user_id, password)
        code, message = error_of(rsp)

        if code == 0:
            info = self.cert_info(rsp)
            valid_to = self.cert_valid_to(info)
            if valid_to is not None:
                remaining = valid_to - datetime.now()
                log.info("憑證到期日 %s（剩餘 %s 天）", valid_to, remaining.days)
                if remaining < timedelta(days=renew_before_days):
                    log.warning("憑證即將到期，執行展期")
                    self._otp_flow(user_id, password, "renew", otp_provider, request_otp)
                    rsp = self.query_cert_info(user_id, password)
            return rsp

        if code == 1101:                       # 無憑證
            log.warning("無憑證，執行安裝流程")
            self._otp_flow(user_id, password, "apply", otp_provider, request_otp)
            return self.query_cert_info(user_id, password)

        if code == 1102:                       # 已到期：必須先刪除再重新申請
            log.warning("憑證已到期，執行刪除 + 重新安裝")
            remove_rsp = self.sync(msg.remove_cert(user_id, password))
            if not is_ok(remove_rsp):
                raise ApiError("remove_cert", *error_of(remove_rsp), response=remove_rsp)
            self._otp_flow(user_id, password, "apply", otp_provider, request_otp)
            return self.query_cert_info(user_id, password)

        if code == 1103:
            raise ApiError("query_cert_info", code,
                           "憑證未啟用，請聯絡群益業務經理於櫃檯啟用後再試", rsp)

        raise ApiError("query_cert_info", code, message, rsp)

    def request_otp(self, user_id: str, password: str) -> str:
        """SDK 0.4 發碼流程：query_phone_and_email → send_otp(第一個聯絡方式)。回傳使用的聯絡方式（遮罩）。"""
        q = self.sync(msg.query_phone_and_email(user_id, password))
        if not is_ok(q):
            raise ApiError("query_phone_and_email", *error_of(q), response=q)
        contacts = (q.get("data") or {}).get("PhoneAndEmail") or []
        if not contacts:
            raise CfteError("帳號沒有註冊手機或 Email，無法發送 OTP")
        otp_rsp = self.sync(msg.send_otp(user_id, password, phone_or_email=str(contacts[0])))
        if not is_ok(otp_rsp):
            raise ApiError("send_otp", *error_of(otp_rsp), response=otp_rsp)
        log.info("OTP 已發送至 %s", contacts[0])
        self.last_otp_contact = str(contacts[0])
        return str(contacts[0])

    def _otp_flow(self, user_id: str, password: str, mode: str,
                  otp_provider: Optional[Callable[[], str]], request_otp: bool = True) -> None:
        if otp_provider is None:
            raise CfteError(
                "憑證需要 %s，但未提供 otp_provider。"
                "請傳入取得 OTP 的函式，或手動執行憑證流程。" % mode
            )
        if request_otp:
            self.request_otp(user_id, password)

        otp = str(otp_provider()).strip()
        if not otp:
            raise CfteError("otp_provider 回傳空值")

        req = msg.apply_cert(user_id, otp) if mode == "apply" else msg.renew_cert(user_id, otp)
        # apply_cert / renew_cert 會由 WebCA 元件彈出「憑證作業條款」視窗，必須有人點同意；
        # 無人值守（隱藏視窗、服務）的程序會卡在這裡，逾時後回 1304/5070「使用者按下取消按鈕」。
        log.warning("%s_cert：請留意桌面是否彈出 WebCA 條款視窗（可能被其他視窗遮住，用 Alt+Tab 找）", mode)
        rsp = self.sync(req)
        if not is_ok(rsp):
            raise ApiError(mode + "_cert", *error_of(rsp), response=rsp)
        log.info("%s_cert 成功", mode)

    def login(self, user_id: str, password: str) -> Dict[str, Any]:
        """登入（sync only）。成功後 ``token_expiration`` 會被填入。"""
        rsp = self.sync(msg.login(user_id, password))
        env = unwrap(rsp, "login")
        self.logged_in = True
        self.all_streams_closed = False
        d = env.get("d") or {}
        exp = d.get("expiration")
        if isinstance(exp, (int, float)):
            self.token_expiration = int(exp)
            log.info("登入成功，token 到期 %s",
                     datetime.fromtimestamp(self.token_expiration))
        return env

    def logout(self) -> Dict[str, Any]:
        """登出（sync only）。"""
        rsp = self.sync(msg.logout())
        self.logged_in = False
        self.token_expiration = None
        return unwrap(rsp, "logout")

    def token_seconds_left(self) -> Optional[float]:
        """距離 token 過期還有幾秒；未登入回 None。"""
        if self.token_expiration is None:
            return None
        return self.token_expiration - time.time()

    def get_configurations(self) -> Dict[str, Any]:
        """登入後的第一個請求。回傳 EV 資料段（含各 *Config 表頭與 rateLimits）。"""
        return self.sync_ok(msg.get_configurations())

    # ------------------------------------------------------------- 其他

    def _require_connected(self) -> None:
        if self._closed:
            raise CfteError("session 已關閉")
        if not self._started:
            raise NotConnected("尚未 init，請先呼叫 connect()")
        if self._disconnected.is_set():
            raise NotConnected("連線已斷開：%s" % self.disconnect_reason)
        if not self._connected.is_set():
            raise NotConnected("尚未收到 CONNECTED 事件，請先呼叫 connect()")


# ---------------------------------------------------------- 表頭對位工具

def config_columns(config: Any) -> List[str]:
    """從 ``get_configurations`` 的某個 ``*Config`` 取出欄位名清單。

    實測 0.3 的結構是 ``{"id": ..., "title": ..., "columns": [{"id": "balance",
    "description": "..."}, ...]}``，所以要往 ``columns`` 再走一層。
    也相容直接給 list 的情況。
    """
    if isinstance(config, dict):
        config = config.get("columns") or []
    names: List[str] = []
    for item in (config or []):
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict):
            for key in ("id", "name", "field", "key"):
                if item.get(key):
                    names.append(str(item[key]))
                    break
            else:
                names.append("col%d" % len(names))
        else:
            names.append("col%d" % len(names))
    return names


def rows_to_dicts(rows: Any, config: Any) -> List[Dict[str, Any]]:
    """把「無欄位名的陣列資料」配上 ``get_configurations`` 的表頭。

    ``accountDetailsData`` / ``statements`` / ``orders`` / ``positions`` /
    ``executions`` 等回傳的是純值陣列，欄位名要從對應的 ``*Config.columns`` 取。

    ``rows`` 可以是「單列」（例如 ``accountDetailsData`` 本身就是一個 37 元素的
    純量陣列）或「多列」（list of list）。兩種都處理。
    """
    names = config_columns(config)

    # accountDetailsData 是單一列（全是純量），不是 list of rows
    if isinstance(rows, (list, tuple)) and rows and not any(
            isinstance(r, (list, tuple, dict)) for r in rows):
        rows = [rows]

    out: List[Dict[str, Any]] = []
    for row in (rows or []):
        if isinstance(row, dict):
            out.append(row)                       # 已經是具名結構
            continue
        if not isinstance(row, (list, tuple)):
            continue
        item = {}
        for i, value in enumerate(row):
            item[names[i] if i < len(names) else "col%d" % i] = value
        out.append(item)
    return out
