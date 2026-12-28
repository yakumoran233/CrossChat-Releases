@echo off
setlocal
cd /d "%~dp0"

echo [1/3] Installing build dependencies (PyInstaller, aiohttp, Pillow)...
python -m pip install --disable-pip-version-check --quiet aiohttp Pillow pyinstaller
if errorlevel 1 (
  echo Failed to install dependencies. Please make sure Python 3.9+ is installed and added to PATH.
  pause
  exit /b 1
)

rem 精简本体：不内置 mapdata（地图数据由面板按需一键下载），排除未使用的 numpy / AVIF 编码库以减小体积
set EXTRA_DATA=
if exist "%~dp0CrossChat.dll" set EXTRA_DATA=--add-data "%~dp0CrossChat.dll;."
if not exist "%~dp0CrossChat.dll" echo [WARN] CrossChat.dll not found; exe will be built without built-in plugin DLL.

echo [2/3] Building slim CrossChat.exe (without bundled mapdata) ...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name CrossChat ^
  --exclude-module numpy ^
  --exclude-module PIL._avif ^
  --exclude-module PIL._webp ^
  --exclude-module PIL._imagingcms ^
  --icon "%~dp0bridge\icon.ico" ^
  --version-file "%~dp0bridge\version_info.txt" ^
  --add-data "%~dp0bridge\web\index.html;web" ^
  --add-data "%~dp0bridge\dinosaur_names.json;." ^
  --add-data "%~dp0bridge\ark_glossary.json;." ^
  %EXTRA_DATA% ^
  --distpath "%~dp0dist" ^
  --workpath "%~dp0build\exe" ^
  --specpath "%~dp0build" ^
  "%~dp0bridge\bot.py"
if errorlevel 1 (
  echo Build failed, see messages above.
  pause
  exit /b 1
)

echo [3/3] Copying to CrossChat.exe ...
copy /Y "dist\CrossChat.exe" "CrossChat.exe" >nul

echo.
echo Done!  Output: %~dp0CrossChat.exe (精简本体，地图数据请在面板里一键下载部署)
pause
