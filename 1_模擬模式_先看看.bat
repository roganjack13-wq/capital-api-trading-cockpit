@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
title Trading Cockpit (DEMO)
python -c "import sys; sys.exit(0 if sys.maxsize > 2**32 else 1)" >nul 2>nul
if errorlevel 1 (
  echo 找不到可以用的 64 位元 Python。
  echo 請到 https://www.python.org/downloads/windows/ 下載「Windows installer ^(64-bit^)」，
  echo 安裝第一個畫面一定要勾「Add python.exe to PATH」，裝好後再雙擊這個檔案一次。
  echo 不會的話請你的群益營業員協助。
  pause
  exit /b 1
)
python -c "import comtypes, keyring, win32api, openpyxl" >nul 2>nul
if errorlevel 1 (
  echo 第一次使用：安裝需要的套件（comtypes、keyring、pywin32、openpyxl），請稍等…
  python -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 (
    echo 套件安裝失敗：確認網路，或把這個視窗截圖給你的營業員。
    pause
    exit /b 1
  )
)
echo 模擬模式：不連群益、數字是假的，收盤後也會跳動。
echo 瀏覽器會自動打開 http://127.0.0.1:8796/
echo 這個黑色視窗要一直開著；看完了把它關掉就停止。
echo.
cd cockpit
:run
python app.py --demo
if %errorlevel%==10 goto run
pause
