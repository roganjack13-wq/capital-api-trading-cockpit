"""hints.py — 新手最常遇到的群益錯誤碼 → 白話處理方式（群益看盤工具版）"""

from __future__ import annotations

import os

HINTS: dict[int, str] = {
    # 密碼平台回覆（登入）
    300: "密碼錯了。請在畫面上重新輸入。連錯 5 次會被鎖，先停下來確認密碼。",
    306: "身分證字號錯了。請在畫面上重新輸入。",
    307: "密碼被鎖住了。請到群益金融網「密碼專區」解鎖，或打客服 0800-089-089。",
    321: "連線測試還沒做完。請照群益 API 事前準備，用「連線測試小程式」做完測試。",
    513: "群益說這個版本不再提供使用：測試小程式或元件太舊。測試小程式請用 v6.0：https://www.capital.com.tw/Service2/download/api_zip/CapitalAPI_v6.0_SKCOMVerifyDJ.zip（官網事前準備頁的 v5.0 太舊）。",
    507: "裝置碼驗證失敗。請先用群益「憑證精靈」（https://www.capital.com.tw/web/#/certificate/ap）申請憑證，再重新登入。",
    600: "憑證有問題：這台電腦沒有有效憑證，或同時有兩張憑證。請照群益 API 事前準備的「申請憑證」重新申請。",
    602: "雙因子登入失敗。通常是這台電腦沒有憑證，請照群益 API 事前準備的「申請憑證」申請。",
    603: "雙因子登入失敗（沒有第二因子）。請照群益 API 事前準備的「申請憑證」申請憑證。",
    604: "憑證過期或被註銷。請照群益 API 事前準備的「申請憑證」重新申請。",
    # SKCOM 本身
    1001: "登入失敗。看上面有沒有其他代碼；沒有的話請你的營業員協助看 CapitalLog 資料夾最新的 Center.log（給別人看之前先遮住身分證字號）。",
    1045: "這台電腦找不到憑證。請照群益 API 事前準備的「申請憑證」申請。",
    1128: "憑證元件初始化失敗。重開機後再試；還是不行請重新申請憑證。",
    1129: "登入太快了，等 5 秒再試。",
    2017: "程式沒有先註冊公告就登入（程式問題）。請截圖給你的營業員看。",
    2018: "還沒簽 API 同意書，或不是網路戶。請到群益「同意書簽署」簽署：https://tradeweb.capital.com.tw/Login.aspx?Source=L&Action=TSWEB/agreeList.aspx",
    2019: "還沒簽期貨 API 下單聲明書，或不是期貨網路戶。請到群益「同意書簽署」簽署：https://tradeweb.capital.com.tw/Login.aspx?Source=L&Action=TSWEB/agreeList.aspx",
    1074: "這個商品或功能要先簽同意書。請照群益 API 事前準備的「簽署同意書」簽署。",
    3021: "網路連不上群益。檢查網路，或公司網路擋住了，換一個網路試試。",
    3030: "行情連線數超過上限。把策略王或其他看盤程式關掉再試。",
    3031: "沒拿到商品資料，通常是還沒簽下單聲明書。請照群益 API 事前準備的「簽署同意書」簽署。",
    5019: "這個帳號被限制連線，請找你的營業員。",
    9999: "查不到這個商品，代碼可能打錯（台指期近月用 TX00，不是 TXFI6）",
    9997: "登入失敗已經 5 次，要把程式整個關掉重來；密碼先確認對了再試。",
}


PREP = "https://www.capital.com.tw/apiforum/docs/preparations/"


def hint(code: int) -> str:
    h = HINTS.get(int(code))
    if h and "事前準備" in h:
        return h + "（" + PREP + "；不會的話請你的營業員協助）"
    return h or ("這個代碼不在常見清單。把整段訊息截圖（先遮住身分證字號）給你的營業員看；官方錯誤碼表：https://www.capital.com.tw/apiforum/docs/errCodeDefinitions")


def mask(text: str, keep: int = 4) -> str:
    """遮住帳號：只留最後幾碼。"""
    s = str(text or "")
    return ("*" * max(len(s) - keep, 0)) + s[-keep:] if s else ""


DEFAULT_DLL = r"C:\SKCOM\x64\SKCOM.dll"
SKCOM_TYPELIB = "{75AAD71C-8F4F-4F1F-9AEE-3D41A8C9BA5E}"     # 群益 SKCOMLib 的類型庫代碼
INSTALL_URL = "https://www.capital.com.tw/apiforum/docs/envSettings/registerSKCOM/process/"
AGREE_URL = "https://tradeweb.capital.com.tw/Login.aspx?Source=L&Action=TSWEB/agreeList.aspx"


def _registered_dll() -> str:
    """照群益官方流程執行 SKCOM_x64.exe 安裝後，元件會註冊在 Windows 登錄檔：從那裡找 64 位元 SKCOM.dll 的位置。"""
    try:
        import winreg
        flag = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "TypeLib\\" + SKCOM_TYPELIB, 0, flag) as k:
            vers, i = [], 0
            while True:
                try:
                    vers.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
            for v in sorted(vers, reverse=True):
                try:
                    with winreg.OpenKey(k, v + "\\0\\win64", 0, flag) as w:
                        path = winreg.QueryValueEx(w, None)[0]
                    if path and os.path.exists(path):
                        return path
                except OSError:
                    continue
    except Exception:   # noqa: BLE001
        pass
    return ""


def dll_path() -> str:
    """SKCOM.dll 在哪：環境變數 SKCOM_DLL → Windows 登錄檔（官方安裝程式註冊的）→ C:/SKCOM/x64。"""
    env = os.environ.get("SKCOM_DLL")
    if env:
        return env
    return _registered_dll() or DEFAULT_DLL


def log_dir() -> str:
    """群益 API 自己的記錄檔放在看盤工具根目錄的 CapitalLog 資料夾。"""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "CapitalLog")
