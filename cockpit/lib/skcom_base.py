"""skcom_base.py — 群益策略王 SKCOM COM API 的高階封裝

把 COM 初始化、事件綁定與保活、登入流程、訊息幫浦、錯誤碼轉譯包成一個 session。
看盤版本：只保留登入、讀憑證、取帳號、報價；不含任何下單函式。

需求：Windows、已註冊的 SKCOM.dll（位元數要與 Python 一致）、
      `pip install comtypes pywin32`

最小用法（登入 → 取帳號）::

    from skcom_base import SkcomSession

    with SkcomSession(dll_path=r"./x64/SKCOM.dll", authority=2) as s:
        s.login(USER_ID, PASSWORD)
        s.init_order()
        s.read_cert()
        for a in s.get_accounts():
            print(a["market"], a["full_account"], a["name"])

行情（訂閱台指近月 tick）::

    with SkcomSession(DLL, need_order=False, need_quote=True) as s:
        s.on("quote.OnNotifyTicksLONG", on_tick)
        s.login(USER_ID, PASSWORD)
        s.enter_quote_monitor()
        s.wait_quote_ready()          # 等 3003 STOCKS_READY，之後才能訂閱
        s.subscribe_ticks("TX00")
        s.run_forever()

事件註冊可用「物件.事件名」限定來源（建議），也可只給事件名（全部來源都收）::

    s.on("reply.OnNewData", fn)       # 只收 SKReplyLib 的 OnNewData
    s.on("osquote.OnConnect", fn)     # 海期行情連線事件（與 reply.OnConnect 參數不同！）
    s.on("OnNewData", fn)             # 不限來源

來源名稱：center / reply / order / quote / osquote / ooquote
"""

from __future__ import annotations

import logging
import os
import threading
import time
import types
from typing import Any, Callable, Dict, List, Optional, Tuple

import comtypes.client
import pythoncom

__all__ = [
    "SkcomSession", "SkcomError", "AUTHORITY", "MARKET_TYPE",
    "CONNECTION_KIND", "real_price",
]

log = logging.getLogger("skcom")

#: SKCenterLib_SetAuthority 的 bit flag
#: Bit0 = SGX 專線 (0=關 1=開)，Bit1 = 環境 (0=正式 1=測試)
AUTHORITY = {
    "正式環境": 0,
    "正式環境SGX": 1,
    "測試環境": 2,
    "測試環境SGX": 3,
}

#: SetMaxQty / SetMaxCount / OnAccount 的市場別
MARKET_TYPE = {
    0: "TS 國內證券",
    1: "TF 國內期貨",
    2: "TO 國內選擇權",
    3: "OS 複委託",
    4: "OF 海外期貨",
    5: "OO 海外選擇權",
}

#: 行情連線事件代碼（SKQuoteLib.OnConnection 的 nKind、SKOSQuoteLib/SKOOQuoteLib.OnConnect 的 nCode）
#: 實測：國內先來 3001，約 2～3 秒後 3003；海期／海選只有 3001。
CONNECTION_KIND = {
    3001: "SK_SUBJECT_CONNECTION_CONNECTED 已連線",
    3002: "SK_SUBJECT_CONNECTION_DISCONNECT 斷線",
    3003: "SK_SUBJECT_CONNECTION_STOCKS_READY 商品檔載入完成（國內要等這個才能訂閱）",
    3004: "SK_SUBJECT_CONNECTION_CLEAR",
    3005: "SK_SUBJECT_CONNECTION_RECONNECT 重連",
    3006: "SK_SUBJECT_QUOTE_PAGE_EXCEED 報價 PageNo 超過上限",
    3007: "SK_SUBJECT_QUOTE_PAGE_INCORRECT",
    3008: "SK_SUBJECT_TICK_PAGE_EXCEED Tick PageNo 超過上限",
    3009: "SK_SUBJECT_TICK_PAGE_INCORRECT",
    3010: "SK_SUBJECT_TICK_STOCK_NOT_FOUND Tick 商品不存在",
    3011: "SK_SUBJECT_BEST5_DATA_NOT_FOUND 五檔不存在",
    3012: "SK_SUBJECT_QUOTEREQUEST_NOT_FOUND",
    3013: "SK_SUBJECT_SERVER_TIME_NOT_FOUND",
    3015: "SK_SUBJECT_ALL_MARKET_OK",
    3016: "SK_SUBJECT_MARKET_INFO_READY",
    3017: "SK_SUBJECT_CATALOG_LIST_READY",
    3018: "SK_SUBJECT_INITIALIZESTOCKS",
    3019: "SK_SUBJECT_MACD_DATA_NOT_FOUND",
    3020: "SK_SUBJECT_BOOLTUNEL_DATA_NOT_FOUND",
    3021: "SK_SUBJECT_CONNECTION_FAIL_WITHOUTNETWORK 連線失敗（網路異常）",
    3022: "SK_SUBJECT_CONNECTION_SOLCLIENTAPI_FAIL Solace 底層連線錯誤",
    3023: "SK_SUBJECT_STOCKNO_IS_INVALID 商品代碼無效",
    3024: "SK_SUBJECT_MARKET_NO_IS_OUT_OF_RANGE 市場代碼超出範圍",
    3025: "SK_SUBJECT_CANT_ACCEPT_SPREAD_COMMODITY 不可委託價差商品",
    3026: "SK_SUBJECT_CONNECTION_SGX_API_READY",
    3027: "SK_SUBJECT_TICK_LIMIT_EXCEED 超過可訂閱 Tick/Best5/Best10 檔數",
    3028: "SK_SUBJECT_QUOTE_LIMIT_EXCEED_IN_ONE_PAGE 單頁報價檔數超過上限",
    3029: "SK_SUBJECT_QUOTE_STRING_EXIST_NULL 訂閱字串含空白或空值",
    3030: "SK_SUBJECT_NO_QUOTE_SUBSCRIBE 行情連線數超過限制，無法訂閱",
    3031: "SK_SUBJECT_NO_RELATED_MARKET_STOCKS 未下載市場商品檔（確認下單聲明書簽署狀態）",
    3032: "SK_SUBJECT_INITIALIZESTOCKS_FAIL",
    3033: "SK_SUBJECT_SOLACE_SESSION_EVENT_ERROR Solace session down",
    4001: "SK_KLINE_DATA_TYPE_NOT_FOUND K 線類型超出範圍",
}


def real_price(n: Any, decimal: Any) -> float:
    """行情事件給的價格是整數，要除以商品的小數位數：``real_price(nClose, stock.sDecimal)``。"""
    try:
        return float(n) / float(10 ** int(decimal))
    except Exception:                                # noqa: BLE001
        return float("nan")


class SkcomError(Exception):
    """SKCOM 呼叫失敗。"""

    def __init__(self, func: str, code: int, message: str = "") -> None:
        super().__init__("%s failed: code=%s %s" % (func, code, message))
        self.func = func
        self.code = code
        self.message = message


class _EventSink:
    """通用事件接收器。

    comtypes 只看方法名稱，所以這裡把已知事件名都掛上，
    收到後轉發給使用者用 ``SkcomSession.on()`` 註冊的 callback。
    每個 COM 物件各有一個 sink，所以能分辨事件是哪個物件發的。
    """

    def __init__(self, session: "SkcomSession", kind: str, names: List[str]) -> None:
        self._session = session
        self._kind = kind
        for name in names:
            if not hasattr(self, name):
                setattr(self, name, self._make(name))

    def _make(self, name: str) -> Callable[..., Any]:
        # ⚠️ comtypes 的 find_method 會讀 impl.__self__ / impl.__func__，
        # 也就是它**只接受 bound method**。直接 setattr 一個普通 function 會炸：
        #     AttributeError: 'function' object has no attribute '__self__'
        # 所以要用 MethodType 綁成真正的 bound method。
        def handler(inner_self: Any, *args: Any) -> Any:
            return inner_self._session._dispatch(inner_self._kind, name, args)
        return types.MethodType(handler, self)


# 各物件要掛的事件名稱。不在清單裡的事件仍可用 on() 註冊，
# 但要自己把名稱加進 extra_events。
_CENTER_EVENTS = ["OnShowAgreement", "OnTimer"]
_REPLY_EVENTS = [
    "OnReplyMessage", "OnConnect", "OnDisconnect", "OnComplete",
    "OnNewData", "OnStrategyData", "OnReplyClear", "OnReplyClearMessage",
    "OnSolaceReplyConnection", "OnSolaceReplyDisconnect",
]
_ORDER_EVENTS = [
    "OnAccount", "OnAsyncOrder", "OnAsyncOrderOLID", "OnOpenInterest",
    "OnOpenInterestGWStatus", "OnOFOpenInterestGWReport", "OnRealBalanceReport",
    "OnBalanceQuery", "OnFutureRights", "OnStopLossReport", "OnProfitLossGWReport",
    "OnTSSmartStrategyReport", "OnOFSmartStrategyReport", "OnOverseaFuture",
    "OnOverseaOption", "OnOverseaFutureOpenInterest", "OnTelnetTest",
    "OnProxyOrder", "OnProxyStatus", "OnMarginPurchaseAmountLimit",
    "OnRequestProfitReport", "OnOverSeaFutureRight",
]
_QUOTE_EVENTS = [
    "OnConnection", "OnNotifyQuoteLONG", "OnNotifyTicksLONG",
    "OnNotifyHistoryTicksLONG", "OnNotifyBest5LONG", "OnNotifyBest10LONG",
    "OnNotifyKLineData", "OnNotifyStockList", "OnNotifyServerTime",
    "OnNotifyMarketTot", "OnNotifyMarketBuySell", "OnNotifyMarketHighLow",
    "OnNotifyMarketHighLowNoWarrant",
    "OnNotifyStrikePrices", "OnNotifyMACDLONG", "OnNotifyBoolTunelLONG",
    "OnNotifyFutureTradeInfoLONG", "OnNotifyOddLotSpreadDeal",
    "OnNotifyCommodityListWithTypeNo", "OnKLineComplete",
]
# 海期：連線事件叫 OnConnect(nCode, nSocketCode)，不是 OnConnection
_OSQUOTE_EVENTS = [
    "OnConnect", "OnNotifyQuoteLONG", "OnNotifyTicksNineDigitLONG",
    "OnNotifyBest5NineDigitLONG", "OnNotifyBest10NineDigitLONG",
    "OnNotifyHistoryTicksNineDigitLONG", "OnKLineData",
    "OnOverseaProducts", "OnOverseaProductsDetail",
]
# 海選：同樣是 OnConnect(nCode, nSocketCode)；商品檔事件是 OnProducts
_OOQUOTE_EVENTS = [
    "OnConnect", "OnNotifyQuoteLONG", "OnNotifyTicksLONG",
    "OnNotifyHistoryTicksLONG", "OnNotifyBest5LONG", "OnNotifyBest10LONG",
    "OnProducts",
]


class SkcomSession:
    """一個 SKCOM 連線 session。"""

    def __init__(self,
                 dll_path: str,
                 *,
                 log_dir: str = "./CapitalLog",
                 authority: int = 0,
                 need_order: bool = True,
                 need_quote: bool = False,
                 need_osquote: bool = False,
                 need_ooquote: bool = False,
                 extra_events: Optional[Dict[str, List[str]]] = None) -> None:
        """
        :param dll_path: SKCOM.dll 路徑（建議絕對路徑）
        :param log_dir: API 內部 log 目錄。登入／憑證問題**先看這裡**
        :param authority: 見 ``AUTHORITY``。0=正式 2=測試
        :param need_*: 要不要建立對應的 COM 物件（只建你會用到的）
        :param extra_events: 額外要掛的事件名，例如 ``{"quote": ["OnNotifyXxx"]}``
        """
        self.dll_path = os.path.abspath(dll_path)
        self.log_dir = log_dir
        self.authority = authority
        self._need = {
            "order": need_order, "quote": need_quote,
            "osquote": need_osquote, "ooquote": need_ooquote,
        }
        self._extra = extra_events or {}

        self.sk: Any = None            # comtypes.gen.SKCOMLib 模組
        self.center: Any = None
        self.reply: Any = None
        self.order: Any = None
        self.quote: Any = None
        self.osquote: Any = None
        self.ooquote: Any = None

        # ⚠️ 事件 handler 一定要保留引用，否則被 GC 回收後事件靜默消失
        self._handlers: List[Any] = []
        self._sinks: List[Any] = []

        self._callbacks: Dict[str, List[Callable[..., Any]]] = {}
        self._opened = False
        self._closed = False
        self._stop = threading.Event()

        self.user_id = ""
        self.logged_in = False
        self.accounts: List[Dict[str, str]] = []

        # 狀態旗標（由內建事件處理更新）
        self.reply_completed = False       # 回報回補完成（OnComplete）
        self.reply_connected = False       # 有呼叫過 connect_reply()
        self.quote_connected = False       # 國內行情 3001
        self.quote_stocks_ready = False    # 國內行情 3003（要等這個才能訂閱）
        self.osquote_connected = False     # 海期行情 3001
        self.ooquote_connected = False     # 海選行情 3001
        self.last_connection_event: Tuple[str, int, int] = ("", 0, 0)

    # ------------------------------------------------------------ context

    def __enter__(self) -> "SkcomSession":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------------- 初始化

    def open(self) -> None:
        """CoInitialize、載入 typelib、建立物件、綁定事件、設定 log 路徑。"""
        if self._opened:
            return
        pythoncom.CoInitialize()

        if not os.path.exists(self.dll_path):
            raise SkcomError("GetModule", -1, "找不到 %s" % self.dll_path)
        comtypes.client.GetModule(self.dll_path)
        import comtypes.gen.SKCOMLib as sk           # noqa: E402
        self.sk = sk

        self.center = comtypes.client.CreateObject(sk.SKCenterLib, interface=sk.ISKCenterLib)
        self.reply = comtypes.client.CreateObject(sk.SKReplyLib, interface=sk.ISKReplyLib)
        self._bind("center", self.center, _CENTER_EVENTS + self._extra.get("center", []))
        self._bind("reply", self.reply, _REPLY_EVENTS + self._extra.get("reply", []))

        if self._need["order"]:
            self.order = comtypes.client.CreateObject(sk.SKOrderLib, interface=sk.ISKOrderLib)
            self._bind("order", self.order, _ORDER_EVENTS + self._extra.get("order", []))
        if self._need["quote"]:
            self.quote = comtypes.client.CreateObject(sk.SKQuoteLib, interface=sk.ISKQuoteLib)
            self._bind("quote", self.quote, _QUOTE_EVENTS + self._extra.get("quote", []))
        if self._need["osquote"]:
            self.osquote = comtypes.client.CreateObject(sk.SKOSQuoteLib, interface=sk.ISKOSQuoteLib)
            self._bind("osquote", self.osquote, _OSQUOTE_EVENTS + self._extra.get("osquote", []))
        if self._need["ooquote"]:
            self.ooquote = comtypes.client.CreateObject(sk.SKOOQuoteLib, interface=sk.ISKOOQuoteLib)
            self._bind("ooquote", self.ooquote, _OOQUOTE_EVENTS + self._extra.get("ooquote", []))

        # 內建處理：帳號、回補完成、各行情連線狀態
        self.on("order.OnAccount", self._on_account)
        self.on("reply.OnComplete", self._on_complete)
        self.on("reply.OnDisconnect", self._on_reply_disconnect)
        self.on("reply.OnSolaceReplyDisconnect", self._on_reply_disconnect)
        self.on("quote.OnConnection", self._on_quote_connection)
        self.on("osquote.OnConnect", self._on_osquote_connect)
        self.on("ooquote.OnConnect", self._on_ooquote_connect)

        if self.log_dir:
            os.makedirs(self.log_dir, exist_ok=True)
            self.call("SKCenterLib_SetLogPath", self.center.SKCenterLib_SetLogPath,
                      os.path.abspath(self.log_dir))

        self._opened = True
        log.info("SKCOM 初始化完成，版本=%s", self.version())

    def _bind(self, kind: str, obj: Any, names: List[str]) -> None:
        sink = _EventSink(self, kind, names)
        handler = comtypes.client.GetEvents(obj, sink)
        # 兩個都要留：sink 被回收一樣收不到事件
        self._sinks.append(sink)
        self._handlers.append(handler)

    # ------------------------------------------------------------- 事件

    def on(self, event_name: str, fn: Callable[..., Any]) -> None:
        """註冊事件 callback。同一個事件可註冊多個。

        ``event_name`` 可以是 ``"OnNewData"``（任何物件發的都收）或
        ``"reply.OnNewData"``（只收 SKReplyLib 的）。
        海期／海選的 ``OnConnect`` 與回報的 ``OnConnect`` 參數不同，**建議一律加來源前綴**。
        """
        self._callbacks.setdefault(event_name, []).append(fn)

    def _dispatch(self, kind: str, name: str, args: tuple) -> Any:
        for key in ("%s.%s" % (kind, name), name):
            for fn in list(self._callbacks.get(key, ())):
                try:
                    fn(*args)
                except Exception:                    # noqa: BLE001
                    log.exception("event handler %s raised", key)
        # OnReplyMessage 依官方規範必須回 -1
        if name == "OnReplyMessage":
            return -1
        return None

    def _on_account(self, login_id: Any, account_data: Any) -> None:
        # bstrAccountData = 市場,分公司代碼,分公司,帳號,身份證字號,姓名
        parts = [p.strip() for p in str(account_data).split(",")]
        parts += [""] * (6 - len(parts))
        rec = {
            "login_id": str(login_id).strip(),
            "market": parts[0],
            "branch_no": parts[1],
            "branch": parts[2],
            "account": parts[3],
            "name": parts[5],
            # 下單用的完整帳號 = 分公司代碼 + 帳號
            "full_account": parts[1] + parts[3],
        }
        self.accounts.append(rec)

    def _on_complete(self, login_id: Any) -> None:
        self.reply_completed = True
        log.info("回報回補完成，之後為即時資料")

    def _on_reply_disconnect(self, login_id: Any, code: Any) -> None:
        # 斷線後重連會再回補一次，先清掉旗標，免得回補資料被當成即時
        self.reply_completed = False
        if self._closed:
            return                     # close() 呼叫 SolaceCloseByID 也會觸發這個事件，不用警告
        log.warning("回報連線中斷 code=%s；reply_completed 已重設，重連後請等 OnComplete", code)

    def _on_quote_connection(self, kind: Any, code: Any) -> None:
        kind, code = int(kind), int(code)
        self.last_connection_event = ("quote", kind, code)
        if kind == 3001:
            self.quote_connected = True
        elif kind == 3003:
            self.quote_stocks_ready = True
        elif kind == 3002:
            self.quote_connected = False
            self.quote_stocks_ready = False
        log.info("國內行情 OnConnection kind=%s(%s) code=%s",
                 kind, CONNECTION_KIND.get(kind, "?"), code)

    def _on_osquote_connect(self, code: Any, socket_code: Any) -> None:
        code = int(code)
        self.last_connection_event = ("osquote", code, int(socket_code))
        if code == 3001:
            self.osquote_connected = True
        elif code == 3002:
            self.osquote_connected = False
        log.info("海期行情 OnConnect code=%s(%s) socket=%s",
                 code, CONNECTION_KIND.get(code, "?"), socket_code)

    def _on_ooquote_connect(self, code: Any, socket_code: Any) -> None:
        code = int(code)
        self.last_connection_event = ("ooquote", code, int(socket_code))
        if code == 3001:
            self.ooquote_connected = True
        elif code == 3002:
            self.ooquote_connected = False
        log.info("海選行情 OnConnect code=%s(%s) socket=%s",
                 code, CONNECTION_KIND.get(code, "?"), socket_code)

    # ------------------------------------------------------------- 工具

    def version(self) -> str:
        try:
            return str(self.center.SKCenterLib_GetSKAPIVersionAndBit(self.user_id or ""))
        except Exception:                            # noqa: BLE001
            return "?"

    def message(self, code: int) -> str:
        """把回傳碼轉成官方的中文說明（比任何離線對照表可靠）。"""
        try:
            return str(self.center.SKCenterLib_GetReturnCodeMessage(int(code)))
        except Exception:                            # noqa: BLE001
            return ""

    @staticmethod
    def _split_result(res: Any) -> Tuple[Any, int]:
        """comtypes 把 [out] 參數變成回傳值：單一回傳碼，或 (out..., retCode) tuple。"""
        if isinstance(res, (tuple, list)):
            return (res[0] if len(res) == 2 else tuple(res[:-1])), int(res[-1])
        return None, int(res)

    def call(self, name: str, fn: Callable[..., Any], *args: Any) -> int:
        """呼叫一個回傳 long 的 API，非 0 就拋 SkcomError。"""
        _, code = self._split_result(fn(*args))
        text = self.message(code)
        if code == 0:
            log.info("%s ok", name)
        else:
            log.error("%s -> %d %s", name, code, text)
            raise SkcomError(name, code, text)
        return code

    def try_call(self, name: str, fn: Callable[..., Any], *args: Any) -> int:
        """同 ``call`` 但不拋例外，回傳代碼讓呼叫端自行判斷。"""
        _, code = self._split_result(fn(*args))
        log.info("%s -> %d %s", name, code, self.message(code))
        return code

    # 看盤版本：刻意不含任何下單函式（只做登入與報價）。

    def pump(self, seconds: float) -> None:
        """抽 COM 訊息 N 秒。查詢類 API 呼叫後要用它等事件回來。"""
        t0 = time.time()
        while time.time() - t0 < seconds:
            pythoncom.PumpWaitingMessages()
            time.sleep(0.02)

    def wait_for(self, predicate: Callable[[], bool], timeout: float,
                 what: str = "condition") -> bool:
        """一邊抽訊息一邊等 ``predicate()`` 成立。逾時回 False（不拋例外）。"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if predicate():
                return True
            pythoncom.PumpWaitingMessages()
            time.sleep(0.02)
        log.warning("等待 %s 逾時（%.1fs）", what, timeout)
        return False

    def run_for(self, seconds: float, tick: float = 0.05, keepalive: bool = True) -> None:
        """抽訊息固定 N 秒後返回（含保活）。收一段時間資料就結束的工具程式用這個。"""
        t0 = time.time()
        last_ka = t0
        while time.time() - t0 < seconds and not self._stop.is_set():
            pythoncom.PumpWaitingMessages()
            if keepalive and time.time() - last_ka >= 15.0:
                self._keepalive()
                last_ka = time.time()
            time.sleep(tick)

    def run_forever(self, tick: float = 0.05, keepalive: bool = True) -> None:
        """持續抽訊息直到 ``stop()`` 或 Ctrl+C。

        ``keepalive=True`` 時每 15 秒對已建立的行情連線送 ``RequestServerTime``，
        官方建議這樣做以免收盤後無資料被防火牆切線。
        """
        log.info("進入事件迴圈，Ctrl+C 結束")
        last_ka = time.time()
        try:
            while not self._stop.is_set():
                pythoncom.PumpWaitingMessages()
                if keepalive and time.time() - last_ka >= 15.0:
                    self._keepalive()
                    last_ka = time.time()
                time.sleep(tick)
        except KeyboardInterrupt:
            log.info("使用者中斷")

    def _keepalive(self) -> None:
        for obj, fn in ((self.quote, "SKQuoteLib_RequestServerTime"),
                        (self.osquote, "SKOSQuoteLib_RequestServerTime")):
            if obj is not None:
                try:
                    getattr(obj, fn)()
                except Exception:                    # noqa: BLE001
                    pass

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------- 登入／下單線

    def login(self, user_id: str, password: str,
              authority: Optional[int] = None) -> None:
        """SetAuthority + Login。**SetAuthority 必須在 Login 之前。**"""
        self.user_id = user_id
        flag = self.authority if authority is None else authority
        self.call("SKCenterLib_SetAuthority(%d)" % flag,
                  self.center.SKCenterLib_SetAuthority, flag)
        self.call("SKCenterLib_Login", self.center.SKCenterLib_Login, user_id, password)
        self.logged_in = True

    def init_order(self, load_os: bool = False, load_oo: bool = False) -> None:
        """SKOrderLib_Initialize（+ 海期／海選商品檔）。"""
        self.call("SKOrderLib_Initialize", self.order.SKOrderLib_Initialize)
        if load_os:
            self.call("SKOrderLib_LoadOSCommodity", self.order.SKOrderLib_LoadOSCommodity)
        if load_oo:
            self.call("SKOrderLib_LoadOOCommodity", self.order.SKOrderLib_LoadOOCommodity)

    def read_cert(self, user_id: Optional[str] = None) -> None:
        """憑證驗章。**下單前必做**，否則 1038 / 1011。"""
        self.call("ReadCertByID", self.order.ReadCertByID, user_id or self.user_id)

    def get_accounts(self, wait: float = 3.0) -> List[Dict[str, str]]:
        """取交易帳號。結果走 OnAccount 事件，所以要 pump 一段時間。"""
        self.accounts = []
        self.call("GetUserAccount", self.order.GetUserAccount)
        self.pump(wait)
        log.info("取得 %d 個帳號", len(self.accounts))
        return list(self.accounts)

    def accounts_of(self, market_prefix: str) -> List[Dict[str, str]]:
        """依市場別過濾帳號，例如 ``accounts_of("TF")``。"""
        p = market_prefix.upper()
        return [a for a in self.accounts if a["market"].upper().startswith(p)]

    def connect_reply(self, user_id: Optional[str] = None) -> None:
        """建立委託／成交回報連線。之後等 ``reply_completed`` 再啟動策略。重連也用這個。"""
        self.reply_completed = False
        self.call("SKReplyLib_ConnectByID", self.reply.SKReplyLib_ConnectByID,
                  user_id or self.user_id)
        self.reply_connected = True

    # ------------------------------------------------------------- 國內行情

    def enter_quote_monitor(self) -> None:
        """建立國內行情連線。回 0 不代表已連上，要 ``wait_quote_ready()``。"""
        self.quote_connected = False
        self.quote_stocks_ready = False
        self.call("SKQuoteLib_EnterMonitorLONG", self.quote.SKQuoteLib_EnterMonitorLONG)

    def wait_quote_ready(self, timeout: float = 20.0) -> bool:
        """等國內行情送出 3003 STOCKS_READY。**在這之前訂閱會失敗或沒資料。**"""
        return self.wait_for(lambda: self.quote_stocks_ready, timeout, "國內行情 STOCKS_READY")

    def subscribe_stocks(self, products: str, page: int = 1) -> int:
        """訂閱報價快照與更新（``OnNotifyQuoteLONG``）。多檔用逗號分隔，一頁最多 100 檔。

        ⚠️ 一個 SKQuoteLib 物件只能有一組 RequestStocks 訂閱；重複呼叫會覆蓋。
        """
        res = self.quote.SKQuoteLib_RequestStocks(page, products)
        page_no, code = self._split_result(res)
        if code != 0:
            raise SkcomError("SKQuoteLib_RequestStocks", code, self.message(code))
        log.info("RequestStocks(%s) ok page=%s", products, page_no)
        return int(page_no) if page_no is not None else page

    def subscribe_ticks(self, product: str, page: int = 0) -> int:
        """訂閱逐筆成交＋五檔（``OnNotifyTicksLONG`` / ``OnNotifyHistoryTicksLONG`` / ``OnNotifyBest5LONG``）。

        一頁只能一檔；``page`` 從 0 起跳，每檔用不同 page。實測單一物件約 10 檔上限。
        """
        res = self.quote.SKQuoteLib_RequestTicks(page, product)
        page_no, code = self._split_result(res)
        if code != 0:
            raise SkcomError("SKQuoteLib_RequestTicks", code, self.message(code))
        log.info("RequestTicks(%s) ok page=%s", product, page_no)
        return int(page_no) if page_no is not None else page

    def get_stock(self, product: str) -> Tuple[Any, int]:
        """主動取國內商品資料（``SKSTOCKLONG``）。查不到回傳碼 9999。

        價格欄位是整數，用 ``real_price(stock.nClose, stock.sDecimal)`` 換算。
        """
        stock = self.sk.SKSTOCKLONG()
        res = self.quote.SKQuoteLib_GetStockByNoLONG(product, stock)
        out, code = self._split_result(res)
        return (out if out is not None else stock), code

    def get_stock_by_index(self, market_no: int, index: int) -> Tuple[Any, int]:
        """在 ``OnNotifyQuoteLONG(sMarketNo, nIndex)`` 之後用索引取完整報價。"""
        stock = self.sk.SKSTOCKLONG()
        res = self.quote.SKQuoteLib_GetStockByIndexLONG(market_no, index, stock)
        out, code = self._split_result(res)
        return (out if out is not None else stock), code

    # ------------------------------------------------------------- 海期／海選行情

    def enter_osquote_monitor(self) -> None:
        """建立海期行情連線。等 ``wait_osquote_ready()``。"""
        self.osquote_connected = False
        self.call("SKOSQuoteLib_EnterMonitorLONG", self.osquote.SKOSQuoteLib_EnterMonitorLONG)

    def wait_osquote_ready(self, timeout: float = 20.0) -> bool:
        return self.wait_for(lambda: self.osquote_connected, timeout, "海期行情 CONNECTED")

    def enter_ooquote_monitor(self) -> None:
        """建立海選行情連線。等 ``wait_ooquote_ready()``。"""
        self.ooquote_connected = False
        self.call("SKOOQuoteLib_EnterMonitorLONG", self.ooquote.SKOOQuoteLib_EnterMonitorLONG)

    def wait_ooquote_ready(self, timeout: float = 20.0) -> bool:
        return self.wait_for(lambda: self.ooquote_connected, timeout, "海選行情 CONNECTED")

    # ------------------------------------------------------------- 關閉

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        # 先把還沒送達的事件抽完，避免元件在關閉時等待訊息迴圈而卡住
        self._drain(0.5)
        for obj, fn in (
            (self.quote, "SKQuoteLib_LeaveMonitor"),
            (self.osquote, "SKOSQuoteLib_LeaveMonitor"),
            (self.ooquote, "SKOOQuoteLib_LeaveMonitor"),
        ):
            if obj is not None:
                log.debug("close: %s", fn)
                try:
                    getattr(obj, fn)()
                except Exception:                    # noqa: BLE001
                    pass
                self._drain(0.2)
        if self.reply is not None and self.user_id and self.reply_connected:
            log.debug("close: SKReplyLib_SolaceCloseByID")
            try:
                self.reply.SKReplyLib_SolaceCloseByID(self.user_id)
            except Exception:                        # noqa: BLE001
                pass
            self._drain(0.5)
        log.debug("close: 釋放事件 handler")
        self._handlers.clear()
        self._sinks.clear()
        self.center = self.reply = self.order = None
        self.quote = self.osquote = self.ooquote = None
        log.debug("close: CoUninitialize")
        try:
            pythoncom.CoUninitialize()
        except Exception:                            # noqa: BLE001
            pass
        log.info("session 已關閉")

    def _drain(self, seconds: float) -> None:
        t0 = time.time()
        while time.time() - t0 < seconds:
            try:
                pythoncom.PumpWaitingMessages()
            except Exception:                        # noqa: BLE001
                return
            time.sleep(0.02)


KEYRING_SERVICE = "skcom"


def credentials_from_env() -> Tuple[str, str]:
    """取帳密：只從 Windows 認證管理員（名稱 skcom）讀。

    做法：本人自己雙擊「1_輸入帳密.bat」存進 Windows 認證管理員，
    程式執行時才讀出來交給群益元件，**帳密不會出現在對話、程式碼、命令列或環境變數**。
    沒有就停下來，提示去雙擊那個 bat（不在這裡要求輸入，
    因為 AI 執行的程式沒辦法讓人打字，會卡住）。
    """
    user_id = password = ""
    try:
        import keyring
        user_id = keyring.get_password(KEYRING_SERVICE, "id") or ""
        password = keyring.get_password(KEYRING_SERVICE, "password") or ""
    except Exception:                                # noqa: BLE001
        pass
    if not (user_id and password):
        raise SystemExit("❌ 找不到群益帳密。請本人雙擊「1_輸入帳密.bat」輸入一次，再重跑。")
    return user_id.strip().upper(), password
