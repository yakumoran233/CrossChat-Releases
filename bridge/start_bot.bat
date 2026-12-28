@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 Python，请先安装 Python 3.9 或更高版本，并勾选 "Add python.exe to PATH"。
    pause
    exit /b 1
)

if not exist "venv\Scripts\python.exe" (
    echo 正在创建虚拟环境并安装依赖（仅首次需要，约 1 分钟）...
    python -m venv venv
    if errorlevel 1 goto :fail
    "venv\Scripts\python.exe" -m pip install -q --upgrade pip
    "venv\Scripts\python.exe" -m pip install -q -r requirements.txt
    if errorlevel 1 goto :fail
)

echo 启动 CrossChat Bot …… 浏览器会自动打开管理面板；关闭本窗口即停止。
"venv\Scripts\python.exe" bot.py --config config.json --open --log-level INFO
pause
exit /b 0

:fail
echo.
echo [错误] 依赖安装失败，请检查网络后重试，或手动执行：
echo   python -m venv venv
echo   venv\Scripts\python.exe -m pip install -r requirements.txt
pause
exit /b 1
