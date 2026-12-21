"""cfd_worker.py — 群益美股 CFD（TE API）獨立子程式。

為什麼要獨立：群益證券期貨（SKCOM.dll）在同一個程式登入後，TE API 的憑證查詢（SKWebCALib）會一直回 1013，
所以 CFD 放在自己的程式裡跑，由 app.py 啟動。

溝通方式（一行一個 JSON）：
- 標準輸入：第一行 {"uid","pwd"}（密碼不走命令列、不寫檔）；之後 {"cmd":"logout"}
- 標準輸出：{"ev":"status"|"ok"|"error"|"q"|"bye", ...}
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
CFD_DIR = HERE.parent / "cfd"            # 跟交易駕駛艙共用
CODES = [c for c in (sys.argv[1:] or ["NVDA.US"])]
OUT_LOCK = threading.Lock()


def emit(**kw: Any) -> None:
    with OUT_LOCK:
        sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class CfdLink:
    def __init__(self, uid: str, pwd: str) -> None:
        sys.path.insert(0, str(CFD_DIR))
        import cfte_messages as msg
        from cfte_cli import tcp_precheck
        from cfte_client import CfteSession
        self.msg = msg
        os.chdir(CFD_DIR)               # SDK 用目前資料夾找 DLL；設定檔用相對路徑（中文絕對路徑會失敗）
        try:
            tcp_precheck("./client.config.toml")
        except SystemExit as e:
            raise RuntimeError("連不到群益 CFD 主機（網路斷了或主機維護）") from e
        self.s = CfteSession("./client.config.toml")
        self.uid, self.pwd = uid, pwd
        self.qa = 0
        self.ids: Dict[str, int] = {}
        self.names: Dict[int, str] = {}
        self.q: List[dict] = []
        self.qlk = threading.Lock()

    def open(self) -> None:
        s = self.s
        s.__enter__()
        s.connect(timeout=30)
        try:
            s.ensure_cert(self.uid, self.pwd, renew_before_days=7, otp_provider=None)
        except Exception as e:   # noqa: BLE001
            why = str(e).strip()[:120] or type(e).__name__
            if "1013" in why or "306" in why:
                raise RuntimeError("群益憑證主機拒絕（1013）：通常是帳號或密碼錯誤；短時間連續失敗也會被暫時擋，"
                                   "請隔 30 分鐘以上再試，不要一直重按。") from e
            if "otp" in why.lower() or "憑證" in why:
                raise RuntimeError("CFD 憑證要重新申請／展期（需要簡訊 OTP）：" + why) from e
            raise RuntimeError("CFD 主機暫時拒絕登入（剛登出的話請等 3 分鐘）：" + why) from e
        s.login(self.uid, self.pwd)
        self.pwd = ""
        accounts = (s.request(self.msg.get_accounts()).get("d") or {}).get("accounts") or []
        act = [a for a in accounts if a.get("type") == "live" and a.get("status") == "ACTIVE"] or \
              [a for a in accounts if a.get("status") == "ACTIVE"]
        if not act:
            raise RuntimeError("沒有可用的 CFD 交易帳戶（ACTIVE）")
        self.qa = int(act[0]["id"])
        env = s.request(self.msg.get_instruments(self.qa))
        for i in (env.get("d") or {}).get("instruments") or []:
            self.ids[i["name"]] = int(i["tradableInstrumentId"])
        self.names = {v: k for k, v in self.ids.items()}
        s.add_stream_handler(self._on_stream)

    def _on_stream(self, obj: Dict[str, Any]) -> None:
        if obj.get("st") == "level1":
            with self.qlk:
                self.q.append(obj.get("d") or {})

    def drain(self) -> List[dict]:
        with self.qlk:
            out, self.q = self.q, []
        return out

    def subscribe(self, codes: List[str]) -> None:
        for c in codes:
            if c in self.ids:
                self.s.subscribe_and_wait(self.msg.subscribe_quotes(self.ids[c], self.qa, "level1"), timeout=8)
            else:
                emit(ev="status", text="CFD 商品檔找不到 " + c)

    def snapshot(self, code: str) -> Optional[dict]:
        try:
            raw = self.s.request_raw(self.msg.get_quotes(self.qa, self.ids[code]), timeout=8)
            return (raw.get("data") or {}).get("d") or None
        except Exception:   # noqa: BLE001
            return None

    def prev_close(self, code: str) -> Optional[float]:
        try:
            ms = int(time.time() * 1000)
            raw = self.s.request_raw(self.msg.get_history_bar(self.qa, self.ids[code], "1D", ms - 12 * 86400_000, ms),
                                     timeout=30)
            rows = sorted(((raw.get("data") or {}).get("d") or {}).get("barDetails") or [], key=lambda b: b["t"])
            ny_today = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date()
            prev = [b for b in rows
                    if dt.datetime.fromtimestamp(int(b["t"]) // 1000, dt.timezone.utc).date() < ny_today]
            return float(prev[-1]["c"]) if prev else None
        except Exception:   # noqa: BLE001
            return None

    @property
    def alive(self) -> bool:
        try:
            return bool(self.s.is_connected)
        except Exception:   # noqa: BLE001
            return False

    def close(self, logout: bool = True) -> None:
        try:
            if logout and self.s.logged_in and self.s.is_connected:
                self.s.logout()
        except Exception:   # noqa: BLE001
            pass
        try:
            self.s.close()
        except Exception:   # noqa: BLE001
            pass


def main() -> int:
    first = sys.stdin.readline()
    try:
        req = json.loads(first)
        uid, pwd = str(req["uid"]), str(req["pwd"])
    except Exception:   # noqa: BLE001
        emit(ev="error", msg="沒有收到帳密")
        return 2
    stop = threading.Event()

    def read_cmds() -> None:
        for line in sys.stdin:
            try:
                if json.loads(line).get("cmd") == "logout":
                    stop.set()
                    return
            except ValueError:
                pass
        stop.set()                      # 主程式關掉（stdin 斷了）也要登出
    threading.Thread(target=read_cmds, daemon=True).start()

    link: Optional[CfdLink] = None
    try:
        emit(ev="status", text="連線群益 CFD 主機…")
        link = CfdLink(uid, pwd)
        pwd = ""
        link.open()
    except Exception as e:   # noqa: BLE001
        emit(ev="error", msg=str(e) if isinstance(e, RuntimeError) else "%s：%s" % (type(e).__name__, e))
        if link:
            link.close(logout=True)
        return 1
    emit(ev="ok", n=len(link.ids))
    refs = {c: link.prev_close(c) for c in CODES if c in link.ids}

    def push(d: dict) -> None:
        code = link.names.get(int(d.get("tiId") or 0))
        if code not in CODES:
            return
        bp, ap = float(d.get("bp") or 0), float(d.get("ap") or 0)
        if bp and ap:
            emit(ev="q", code=code, last=round((bp + ap) / 2, 4), ref=refs.get(code), bid=bp, ask=ap)

    link.subscribe(CODES)
    for c in CODES:
        d = link.snapshot(c) if c in link.ids else None
        if d:
            push(dict(d, tiId=link.ids[c]))
    while not stop.is_set():
        for d in link.drain():
            push(d)
        if not link.alive:
            emit(ev="error", msg="美股 CFD 斷線了，請重新登入")
            link.close(logout=False)
            return 1
        stop.wait(0.2)
    link.close(logout=True)            # 一定要登出再結束，不然帳號會被鎖
    emit(ev="bye")
    return 0


if __name__ == "__main__":
    sys.exit(main())
