"""launch.py — bat 叫的啟動器：檢查／安裝套件，再啟動 app.py。

bat 檔只放英文（cmd 讀 UTF-8 中文會切錯位置），中文訊息都在這裡印。
用法：python launch.py [--demo | --test]（--test＝測試報價頁 8798）
"""
import importlib
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NEED = ["comtypes", "keyring", "win32api", "openpyxl", "tzdata"]


def missing() -> list:
    out = []
    for m in NEED:
        try:
            importlib.import_module(m)
        except Exception:   # noqa: BLE001
            out.append(m)
    return out


def main() -> int:
    demo = "--demo" in sys.argv
    test = "--test" in sys.argv
    if missing():
        print("第一次使用：安裝需要的套件（comtypes、keyring、pywin32、openpyxl、tzdata），請稍等 1～3 分鐘…")
        rc = subprocess.call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                              "-r", os.path.join(HERE, "..", "requirements.txt")])
        importlib.invalidate_caches()
        left = missing()
        if rc != 0 or left:
            print()
            print("套件安裝失敗（還缺：%s）：確認網路（公司網路常擋，可換手機熱點），" % "、".join(left or ["?"]))
            print("或把這個視窗截圖給你的營業員。")
            return 1
    if test:
        print("測試群益報價：登入後看台股 2330、小型台積電期貨、NQ 期貨、輝達 CFD 有沒有在跳（只看報價，不下單）。")
        print("瀏覽器會自動打開 http://127.0.0.1:8798/ ，照網頁上方的步驟做；這個黑色視窗要一直開著。")
        print()
        return subprocess.call([sys.executable, os.path.join(HERE, "quote_test", "app.py")],
                               cwd=os.path.join(HERE, "quote_test"))
    port = 8797 if demo else 8796
    if demo:
        print("模擬模式：不連群益、數字是假的，收盤後也會跳動。")
    else:
        print("交易駕駛艙啟動中（連群益）。下單預設唯讀，每一筆都要你按確認才會送出。")
    print("瀏覽器會自動打開 http://127.0.0.1:%d/" % port)
    print("這個黑色視窗要一直開著；看完了把它關掉就停止。")
    print()
    return subprocess.call([sys.executable, os.path.join(HERE, "app.py")] + (["--demo"] if demo else []), cwd=HERE)


if __name__ == "__main__":
    sys.exit(main())
