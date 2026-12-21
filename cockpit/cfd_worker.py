"""cfd_worker.py — 群益美股 CFD（TE API）獨立子程式，由 real_cfd.CfdLink 啟動。

為什麼要獨立：群益證券期貨（SKCOM.dll）在同一個程式登入後，TE API 的憑證查詢（SKWebCALib）
會在連上主機後幾毫秒就失敗、回 1013（記錄檔寫 Failed to query certificate state），跟密碼無關。
放到自己的程式裡跑就正常（2026-12-21 真帳號實測）。

溝通方式（一行一個 JSON）：
- 標準輸入：{"id": n, "cmd": "open"|"subscribe"|"snapshot"|"history"|"close", ...}
  open 的帳密只走標準輸入，不走命令列、不寫檔、不寫記錄。標準輸入斷掉（主程式關了）也會自動登出。
- 標準輸出：{"id": n, "ok": true, "result": ...}／{"id": n, "ok": false, "err": "..."}／{"ev": "level1", "d": {...}}
"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

CFD_DIR = Path(__file__).resolve().parent / "cfd"
OUT = threading.Lock()


def emit(obj: Dict[str, Any]) -> None:
    with OUT:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class Link:
    """一條 TE 連線：連線 → 憑證 → 登入 → 帳戶 → 訂閱。"""

    def __init__(self) -> None:
        sys.path.insert(0, str(CFD_DIR))
        import cfte_messages as msg
        from cfte_cli import tcp_precheck
        from cfte_client import CfteSession
        self.msg = msg
        os.chdir(CFD_DIR)             # SDK 用目前資料夾找 DLL 與 logs；設定檔要用相對路徑（中文絕對路徑會失敗）
        try:
            tcp_precheck("./client.config.toml")
        except SystemExit as e:
            raise RuntimeError("連不到群益 CFD 主機（網路斷了或主機維護）") from e
        self.s = CfteSession("./client.config.toml")
        self.qa = 0
        self.ids: Dict[str, int] = {}
        self.subs: set = set()

    def open(self, uid: str, pwd: str) -> Dict[str, int]:
        s = self.s
        s.__enter__()
        s.connect(timeout=30)
        try:
            s.ensure_cert(uid, pwd, renew_before_days=7, otp_provider=None)
        except Exception as e:   # noqa: BLE001
            why = str(e).strip()[:100] or type(e).__name__
            if "1013" in why or "306" in why:   # CA 查詢失敗：可能帳密錯，也可能短時間失敗太多次被暫時擋
                raise RuntimeError("群益憑證主機拒絕（1013）：請確認身分證與 CFD 登入資料；"
                                   "短時間連續失敗會被暫時擋，請隔 30 分鐘再試，不要一直重按") from e
            if "otp" in why.lower() or "cert" in why.lower() or "憑證" in why:
                raise RuntimeError("CFD 憑證要重新申請／展期（需要簡訊 OTP），請先用 cfd_bot 的工具完成：%s" % why) from e
            raise RuntimeError("CFD 主機暫時拒絕登入（剛登出的話請等 3 分鐘再按「登入美股 CFD」）：%s" % why) from e
        s.login(uid, pwd)
        accounts = (s.request(self.msg.get_accounts()).get("d") or {}).get("accounts") or []
        live = [a for a in accounts if a.get("type") == "live" and a.get("status") == "ACTIVE"]
        act = live or [a for a in accounts if a.get("status") == "ACTIVE"]
        if not act:
            raise RuntimeError("沒有可用的 CFD 交易帳戶（ACTIVE）")
        self.qa = int(act[0]["id"])
        env = s.request(self.msg.get_instruments(self.qa))
        for i in (env.get("d") or {}).get("instruments") or []:
            self.ids[i["name"]] = int(i["tradableInstrumentId"])
        s.add_stream_handler(self._on_stream)
        return self.ids

    @staticmethod
    def _on_stream(obj: Dict[str, Any]) -> None:
        if obj.get("st") == "level1":
            emit({"ev": "level1", "d": obj.get("d") or {}})

    def subscribe(self, codes: List[str]) -> List[str]:
        want = [c for c in codes if c in self.ids][:20]          # 一條連線最多 20 檔
        for c in list(self.subs):
            if c not in want:
                try:
                    self.s.subscribe_and_wait(self.msg.unsubscribe_quotes(self.ids[c], self.qa, "level1"), timeout=8)
                except Exception:   # noqa: BLE001
                    pass
                self.subs.discard(c)
        failed = []
        for c in want:
            if c not in self.subs:
                try:
                    self.s.subscribe_and_wait(self.msg.subscribe_quotes(self.ids[c], self.qa, "level1"), timeout=8)
                    self.subs.add(c)
                except Exception:   # noqa: BLE001
                    failed.append(c)
        return failed

    def snapshot(self, code: str) -> Optional[dict]:
        try:
            raw = self.s.request_raw(self.msg.get_quotes(self.qa, self.ids[code]), timeout=8)
            return (raw.get("data") or {}).get("d") or None
        except Exception:   # noqa: BLE001
            return None

    def history(self, code: str, res: str, t0: int, t1: int) -> list:
        raw = self.s.request_raw(self.msg.get_history_bar(self.qa, self.ids[code], res, t0, t1), timeout=60)
        return ((raw.get("data") or {}).get("d") or {}).get("barDetails") or []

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


def watch(lk: Link) -> None:
    """每 2 秒看一次連線，斷了就通知主程式。"""
    import time
    while True:
        time.sleep(2)
        if not lk.alive():
            emit({"ev": "disconnected", "reason": str(getattr(lk.s, "disconnect_reason", "") or "")})
            return


def main() -> int:
    link: Optional[Link] = None
    lock = threading.Lock()            # SDK 呼叫一次一個

    def handle(m: Dict[str, Any]) -> None:
        nonlocal link
        rid, cmd = m.get("id"), m.get("cmd")
        try:
            with lock:
                if cmd == "open":
                    link = Link()
                    res: Any = link.open(str(m.pop("uid", "")), str(m.pop("pwd", "")))
                    threading.Thread(target=watch, args=(link,), daemon=True).start()
                elif cmd == "close":
                    if link:
                        link.close(bool(m.get("logout", True)))
                    res = True
                elif link is None:
                    raise RuntimeError("還沒登入")
                elif cmd == "subscribe":
                    res = link.subscribe(list(m.get("codes") or []))
                elif cmd == "snapshot":
                    res = link.snapshot(str(m.get("code")))
                elif cmd == "history":
                    res = link.history(str(m["code"]), str(m["res"]), int(m["t0"]), int(m["t1"]))
                elif cmd == "alive":
                    res = link.alive()
                else:
                    raise RuntimeError("不認得的指令 %s" % cmd)
            emit({"id": rid, "ok": True, "result": res})
        except Exception as e:   # noqa: BLE001
            text = str(e) if isinstance(e, RuntimeError) else "%s：%s" % (type(e).__name__, getattr(e, "message", "") or e)
            emit({"id": rid, "ok": False, "err": text})

    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("cmd") == "close":
            handle(m)
            break
        # history 可能要好幾秒，開執行緒跑，別卡住其他指令（SDK 本身仍一次一個）
        threading.Thread(target=handle, args=(m,), daemon=True).start()
    else:
        if link:                       # 主程式關掉、標準輸入斷了：一定要登出，不然帳號會被鎖
            with lock:
                link.close(logout=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
