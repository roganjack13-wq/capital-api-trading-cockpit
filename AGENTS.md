# 給桌面版 AI（Claude Code、Codex）：幫客戶裝好「交易駕駛艙」

客戶把這個資料夾（或 GitHub 網址）交給你，說「幫我安裝」「帶我串群益 API」，就照下面做。
**如果你現在不在這個專案資料夾裡**（客戶只貼了網址）：先自己下載解壓到客戶的「下載」資料夾，再進去照做，不用叫客戶自己下載：

```powershell
$zip = "$env:USERPROFILE\Downloads\capital-api-trading-cockpit.zip"
Invoke-WebRequest "https://github.com/roganjack13-wq/capital-api-trading-cockpit/archive/refs/heads/main.zip" -OutFile $zip
Expand-Archive $zip "$env:USERPROFILE\Downloads" -Force
Set-Location "$env:USERPROFILE\Downloads\capital-api-trading-cockpit-main"
```

如果你跑在雲端或 Linux 環境（碰不到客戶的 Windows 電腦），直接告訴客戶：請改用裝在他自己電腦上的 Claude Code，或照 [AI帶做說明.md](AI帶做說明.md) 一步一步自己做。
你**可以在客戶電腦上執行指令**；但有幾件事只能客戶本人做，到那一步就停下來，用一句話告訴他要做什麼、做完回報你。

## 先跟客戶說清楚（第一次用 Claude Code 的人會卡在這）

- 你每次要執行指令，畫面會跳出「允許／拒絕」的確認，請他看一下內容再按允許（嫌麻煩可以選「這次對話都允許」）。
- 安裝群益元件時 Windows 會跳出「使用者帳戶控制」，要他本人按「是」。
- 憑證、測試小程式、同意書、輸入密碼、簡訊驗證碼都要他本人做，你只負責說下一步。

## 每一步都給客戶按鈕

- 一步做完，**回覆最後只問一個問題**（例如「憑證申請好了嗎？」），Claude 桌面版會把它變成按鈕，客戶點「做好了」就能到下一步。
- 要客戶開的網頁、下載的檔案，用可以點的連結給他（連結都在 [AI帶做說明.md](AI帶做說明.md) 每一步底下）。
- 整個流程大約 15～20 分鐘；開場就告訴客戶。

## 一定要守的規則

- 身分證字號、密碼、憑證密碼、手機驗證碼、Telegram Token、Discord Webhook：**不問、不讀、不印、不寫進任何檔案或環境變數**。帳密只能由客戶自己在網頁上輸入。
- 下單：**每一筆都要客戶本人在確認視窗按「確認送出」**。不要拿掉確認視窗、不要預設關掉唯讀、不要提高單筆上限的硬上限、**不要寫自動下單或策略自動進出場**；你自己也不呼叫下單 API。停損停利只提醒。
- 不給買賣建議、目標價、停損停利的數字。
- 講話用國小學生聽得懂的話，一次只講一件事。客戶卡住就請他截圖（先遮住身分證字號）。卡住兩次請他找營業員。
- 只從 `www.capital.com.tw`、`python.org`、本 GitHub repo 下載東西。
- 在 PowerShell 跑 Python 前先設：`[Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = "1"`

## 開場（先問清楚再動手）

1. 「你有群益的證券戶或期貨戶嗎？」（沒有也能先開示範頁面：`1_模擬模式_先看看.bat`）
2. 「群益 API 的憑證申請、測試小程式、同意書做過了嗎？」（沒做過就照下面「本人要做的事」帶）

## 你可以自己做的（做之前先跟客戶說一聲）

| 步驟 | 怎麼做 | 做完怎麼確認 |
|---|---|---|
| A. 檢查電腦 | Windows、64 位元（群益官方：Windows 11 以上繁體中文版） | Mac 不能用，直接告訴客戶 |
| B. Python | `python -c "import struct,sys;print(sys.version, struct.calcsize('P')*8)"`；沒有就問客戶同意後 `winget install -e --id Python.Python.3.12 --scope user`，裝完開新的 PowerShell 再檢查（PATH 要重新讀） | 3.8 以上、64（美股 CFD 套件要 3.10 以上，裝最新版最省事） |
| C. 套件 | `python -m pip install -r requirements.txt`（含 `tzdata`：Windows 沒有內建時區資料，少了會出現 `No time zone found with key America/New_York`） | 沒有錯誤 |
| D. 連線測試小程式 v6.0 | 下載 `https://www.capital.com.tw/Service2/download/api_zip/CapitalAPI_v6.0_SKCOMVerifyDJ.zip`、解壓、打開資料夾 | 找到 `x64\SKCOMVerifyDJ.exe` |
| E. 群益 API 元件 | 解壓 `群益官方檔案\CapitalAPI_2.13.59.zip` 到 `C:\CapitalAPI`（之後不要搬），① `Start-Process` 執行「元件\x64\**SKCOM_x64.exe**」② `Start-Process install.bat -Verb RunAs`（同一個資料夾，用系統管理員身分註冊 SKCOM.dll） | 先跟客戶說：會跳兩次「使用者帳戶控制」→ **客戶自己按「是」**；「是否要安裝元件」按「是」；「DllRegisterServer 成功」按「確定」 |
| F. 技能包（選做） | 解壓 `群益官方檔案\ClaudeCodeSkill_v2.13.59.zip`，執行 `capital-skcom-api\install.ps1` | 重開後 `/` 看得到 capital-skcom-api |
| H. 美股 CFD 套件（選做） | 解壓 `群益官方檔案\CFAPI_1.0.1.zip`，在 `API installer` 資料夾執行 `python -m pip install --no-index --find-links . capitalfutures_te_api`（pip 會自己挑對應版本） | `python -c "import capitalfutures_te_api"` 沒錯誤 |
| G. 啟動 | ① `1_模擬模式_先看看.bat` 示範頁面（`8797`）② `0_測試群益報價.bat` 測試報價頁面（`8798`，客戶自己登入、看四檔在跳，頁面上方有步驟引導）③ 客戶在測試頁按「下一步」就會開 `2_啟動交易駕駛艙.bat`（`8796`） | 瀏覽器打開；黑色視窗要一直開著；真連線畫面左上角**沒有**「模擬資料」黃色標籤 |

## 只能客戶本人做的（你只講步驟、不代做）

| 事情 | 告訴客戶 |
|---|---|
| 申請憑證 | 官方事前準備 https://www.capital.com.tw/apiforum/docs/preparations/ ：到憑證專區 https://www.capital.com.tw/web/#/certificate/ap 按「立即申請」→ 下載憑證工具 → 登入申請 |
| 連線測試小程式登入 | 打開 `SKCOMVerifyDJ.exe`，自己輸入身分證字號和密碼登入一次 |
| 簽 API 同意書 | https://tradeweb.capital.com.tw/Login.aspx?Source=L&Action=TSWEB/agreeList.aspx ：先到登入頁，登入完進到同意書清單，證券、期貨各自要簽 |
| 開通美股 CFD API | 請他找**群益營業員**開通（要有美股 CFD 帳戶；**沒開戶就整段略過**）；沒開通 CFD 一定登不進去 |
| 申請 CFD 憑證 | 幫他在 `CFAPI_1.0.1\API sample` 開一個**看得到的** PowerShell 視窗跑 `python n02_client_cert_manage_example_new.py`，由他自己輸入身分證、密碼、簡訊驗證碼（你不要代打、不要讀輸出裡的個資） |
| 按「是」 | 安裝元件、安裝 Python 時 Windows 跳出的確認視窗 |
| 登入測試頁／駕駛艙 | 網頁登入頁自己輸入身分證字號和密碼；美股 CFD 另外登入（沒開就按「略過」） |
| 關唯讀、送出委託 | 「下單紀錄」分頁關唯讀、每一筆在確認視窗按「確認送出」 |

## 登入之後

- 上方四顆燈、滑鼠移上去看原因；「系統 LOG」分頁有完整紀錄。對照 [AI帶做說明.md](AI帶做說明.md) 最後的「常見狀況」表處理。
- 客戶想改畫面或加功能，可以改 `cockpit\static\` 和 `cockpit\*.py`；改完請他關掉黑色視窗、重新雙擊 bat，再按 F5。下單相關的確認視窗、唯讀、上限、紀錄不要拿掉。
- 客戶要你另外寫「同時連群益證券期貨（SKCOM）和美股 CFD（TE API）」的工具：**TE API 一定要放在另一個程式（子程式）**。同一個程式裡 SKCOM 登入後，TE API 查憑證會在連上後幾毫秒就回 1013（記錄檔 `Failed to query certificate state`），跟密碼無關。做法參考 `cockpit\cfd_worker.py`＋`cockpit\real_cfd.py` 的 `CfdLink`。
- 不要改、不要刪 `cockpit\data\`（設定、K 線快取、紀錄檔）。
