"""cfte_cli.py — 本包所有 quickstart / 測試腳本共用的命令列與 session 起手式

* 帳密只從環境變數 ``CFTE_ID`` / ``CFTE_PWD`` 讀，沒有就用 getpass 互動輸入（不回顯、不落地）。
* OTP：憑證要申請／展期時互動輸入簡訊碼，或先設 ``CFTE_OTP=<收到的碼>``（``auto`` 只給群益內部測試環境）。
* ``open_session()``：connect → query_cert_info（必要前置）→ login → get_configurations → get_accounts
  → 挑 ACTIVE 帳戶，回傳 ``Bootstrap``，之後的腳本直接用。
* ``chdir`` 到 config 所在資料夾並用相對路徑 init（SDK 不吃含中文的絕對路徑）。

用法（在各腳本裡）::

    from cfte_cli import base_parser, open_session
    p = base_parser("訂閱行情"); p.add_argument("--symbol", default="XAUUSD")
    args = p.parse_args()
    with open_session(args) as bs:
        ti = bs.instrument_id(args.symbol)
        bs.s.subscribe_and_wait(msg.subscribe_quotes(ti, bs.quote_account_id, "level1"))
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import socket
import sys
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, Iterator, List, Optional

import cfte_messages as msg
from cfte_client import ApiError, CfteError, CfteSession, rows_to_dicts

log = logging.getLogger("cfte.cli")


# ------------------------------------------------------------------ 帳密 / OTP

def credentials_from_env() -> tuple[str, str]:
    """帳號 CFTE_ID、密碼 CFTE_PWD；缺的用提示輸入（密碼不回顯）。不要把密碼寫進 .py 或命令列。"""
    uid = os.environ.get("CFTE_ID", "").strip().upper() or input("群益帳號 (身分證字號): ").strip().upper()
    pwd = os.environ.get("CFTE_PWD", "") or getpass.getpass("密碼: ")
    if not uid or not pwd:
        raise SystemExit("帳號或密碼為空")
    return uid, pwd


def otp_provider_from_env():
    """回傳一個「取得 OTP」的函式。

    * 未設：互動輸入。正式環境的 OTP 是真的簡訊 / Email，而且**重送會讓手上的碼作廢**。
    * ``CFTE_OTP=<碼>``：直接用這個驗證碼（例如簡訊已經收到）。
    * ``CFTE_OTP=auto``：只給群益內部測試環境（UAT，當天 MMDD，不發簡訊）；正式環境不要設。
    """
    mode = os.environ.get("CFTE_OTP", "").strip().lower()
    if mode == "auto":
        def auto() -> str:
            otp = date.today().strftime("%m%d")
            log.warning("使用群益內部測試環境的 OTP 規則（當天日期）= %s；正式環境絕對不能這樣用", otp)
            return otp
        return auto
    if mode:
        return lambda: mode
    return lambda: input("請輸入簡訊 / Email 收到的驗證碼: ").strip()


# ------------------------------------------------------------------ 參數

def base_parser(description: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--config", default="./client.config.toml",
                   help="client.config.toml 路徑（本包 assets/client.config.toml = 正式環境）")
    p.add_argument("--account", default=None,
                   help="指定交易帳戶：id、name 或 type（demo/live）。預設挑第一個 ACTIVE；下單類腳本預設只接受 demo")
    p.add_argument("--renew-before-days", type=int, default=3,
                   help="憑證剩不到幾天就展期（別設太大）")
    p.add_argument("-v", "--verbose", action="store_true", help="debug 等級 log")
    return p


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s")
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # PowerShell 預設 cp950 會把中文印成亂碼
    except Exception:
        pass


# ------------------------------------------------------------------ 連通性

def tcp_precheck(config_path: str, timeout: float = 3.0) -> None:
    """init() 對不通的主機會讓 SDK 工作程序崩潰（0xC0000409），所以先用 TCP 探一下。"""
    with open(config_path, "rb") as f:
        cfg = tomllib.load(f)
    conn = cfg["Client"]["Connection"]
    host, port = conn["host"], int(conn["port"])
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError as exc:
        raise SystemExit(f"連不到 {host}:{port}（{exc}）。不在群益專線 / VPN 內？伺服器維護中？"
                         f" 先用 PowerShell: Test-NetConnection {host} -Port {port}")


# ------------------------------------------------------------------ Bootstrap

@dataclass
class Bootstrap:
    s: CfteSession
    user_id: str
    cfg: Dict[str, Any]                      # get_configurations 的 d
    accounts: List[Dict[str, Any]]           # get_accounts 的 accounts 陣列
    account: Dict[str, Any]                  # 選定的交易帳戶
    _instruments: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def account_id(self) -> int:
        return int(self.account["id"])

    @property
    def is_demo(self) -> bool:
        return str(self.account.get("type", "")).lower() == "demo"

    @property
    def quote_account_id(self) -> int:
        """行情查詢 / 訂閱用的帳戶。

        正式環境（2026-11-09 實測）quotes topic 不認 demo 帳戶（ack s=error "Account is not found"），
        accounts / trade_events / get_instruments 卻都接受；所以行情一律優先用 live + ACTIVE 的帳戶。
        UAT 兩種都可以。
        """
        if self.account.get("type") == "live" and self.account.get("status") == "ACTIVE":
            return self.account_id
        live = next((a for a in self.accounts
                     if a.get("type") == "live" and a.get("status") == "ACTIVE"), None)
        return int(live["id"]) if live else self.account_id

    def columns(self, name: str) -> List[str]:
        """``*Config`` 表頭欄位名，例如 columns("positionsConfig")。"""
        c = self.cfg.get(name) or {}
        return [col["id"] for col in c.get("columns") or []]

    def named(self, rows: Any, config_name: str) -> List[Dict[str, Any]]:
        """無欄位名的陣列 → dict 清單。"""
        return rows_to_dicts(rows, self.cfg.get(config_name))

    def rate_limits(self) -> Dict[str, str]:
        out = {}
        for x in self.cfg.get("rateLimits") or []:
            out[x["rateLimitType"]] = f"{x['limit']}/{x['intervalNum']}{str(x['measure'])[:3].lower()}"
        return out

    def instruments(self, refresh: bool = False) -> Dict[str, Dict[str, Any]]:
        """name → instrument。get_instruments 限 2 次/秒，查一次快取。"""
        if not self._instruments or refresh:
            env = self.s.request(msg.get_instruments(self.account_id))
            items = (env.get("d") or {}).get("instruments") or []
            self._instruments = {i["name"]: i for i in items}
        return self._instruments

    def instrument_id(self, symbol: str) -> int:
        inst = self.instruments().get(symbol)
        if inst is None:
            sample = ", ".join(list(self.instruments())[:10])
            raise SystemExit(f"找不到商品 {symbol!r}。API 只認 tradableInstrumentId，名稱要從 get_instruments 查；"
                             f"目前可用例如：{sample} …")
        return int(inst["tradableInstrumentId"])

    def instrument_info(self, ti_id: int) -> Dict[str, Any]:
        """合約規格（lotSize、minLot、marginSettings…）只在 get_instrument_info 有，get_instruments 沒有。"""
        env = self.s.request(msg.get_instrument_info(self.account_id, ti_id))
        return env.get("d") or env


def pick_account(accounts: List[Dict[str, Any]], want: Optional[str]) -> Dict[str, Any]:
    """挑交易帳戶。預設第一個 ACTIVE（SUSPENDED 的訂閱不報錯但收不到資料）。"""
    if not accounts:
        raise SystemExit("get_accounts 沒有回傳任何交易帳戶")
    if want:
        w = want.strip().lower()
        for a in accounts:
            if w in (str(a.get("id")).lower(), str(a.get("name")).lower()):
                return a
        typed = [a for a in accounts if str(a.get("type", "")).lower() == w and a.get("status") == "ACTIVE"]
        if typed:
            return typed[0]
        raise SystemExit(f"找不到帳戶 {want!r}；可用：" + "；".join(
            f"id={a['id']} name={a['name']} type={a.get('type')} status={a.get('status')}" for a in accounts))
    active = [a for a in accounts if a.get("status") == "ACTIVE"]
    if not active:
        raise SystemExit("沒有 ACTIVE 的交易帳戶：" + "；".join(
            f"id={a['id']} status={a.get('status')}" for a in accounts))
    return active[0]


@contextmanager
def open_session(args: argparse.Namespace, *, need_login: bool = True) -> Iterator[Bootstrap]:
    """標準起手式：chdir → TCP 探測 → connect → 憑證 → 登入 → 設定 → 帳戶。

    離開 with 區塊時會 logout + close。注意：logout 後同一個程序約 3 分鐘內再登入會被切線（304），
    要再連就重新啟動程序。
    """
    setup_logging(getattr(args, "verbose", False))
    config_path = os.path.abspath(args.config)
    folder, fname = os.path.split(config_path)
    os.chdir(folder)                       # SDK 以 CWD 解析 dll_path / logs
    rel = "./" + fname                     # 絕對路徑含中文會讓 init 回 False
    tcp_precheck(rel)

    uid, pwd = credentials_from_env()
    with CfteSession(rel) as s:
        s.connect(timeout=30)
        log.info("SDK %s 已連線", s.version())
        s.ensure_cert(uid, pwd, renew_before_days=args.renew_before_days,
                      otp_provider=otp_provider_from_env())
        if not need_login:
            yield Bootstrap(s, uid, {}, [], {})
            return
        s.login(uid, pwd)
        left = s.token_seconds_left()
        if left:
            log.info("token 剩餘 %.1f 小時", left / 3600)
        cfg = s.get_configurations()
        cfg_d = cfg.get("d") or cfg
        accounts = (s.request(msg.get_accounts()).get("d") or {}).get("accounts") or []
        for a in accounts:
            log.info("交易帳戶 id=%s name=%s type=%s status=%s %s",
                     a.get("id"), a.get("name"), a.get("type"), a.get("status"), a.get("currency"))
        acc = pick_account(accounts, getattr(args, "account", None))
        log.info("使用帳戶 id=%s name=%s type=%s", acc["id"], acc["name"], acc.get("type"))
        bs = Bootstrap(s, uid, cfg_d, accounts, acc)
        try:
            yield bs
        finally:
            try:
                if s.logged_in and s.is_connected:
                    s.logout()
            except Exception as exc:        # 登出失敗不應蓋掉原本的例外
                log.warning("logout 失敗：%s", exc)


def require_demo(bs: Bootstrap, allow_live: bool) -> None:
    """下單類腳本的硬性檢查：非 demo 帳戶一律拒絕，除非明確加 --allow-live。"""
    if bs.is_demo or allow_live:
        return
    raise SystemExit(f"帳戶 {bs.account['name']} type={bs.account.get('type')} 不是模擬帳戶；"
                     f"要在真實帳戶下單請加 --allow-live（後果自負）")


def run(main) -> None:
    """統一的例外出口。"""
    try:
        sys.exit(main() or 0)
    except ApiError as exc:
        log.error("API 錯誤 [%s] error_code=%s %s", exc.action, exc.code, exc.message)
        sys.exit(2)
    except CfteError as exc:
        log.error("%s", exc)
        sys.exit(3)
    except KeyboardInterrupt:
        log.info("使用者中斷")
        sys.exit(130)
