@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 需要：Visual Studio 2022（“使用 C++ 的桌面开发”）、CMake、Git
rem 请在 “x64 Native Tools Command Prompt for VS 2022” 或已配置好 VS 环境的终端运行
set ASA_TAG=2.11

if not exist "extern\AsaApi\AsaApi\Core\Public\API\ARK\Ark.h" (
    echo [1/3] 拉取 AsaApi 头文件 (tag %ASA_TAG%) ...
    if not exist extern mkdir extern
    git clone --depth 1 --branch %ASA_TAG% https://github.com/ArkServerApi/AsaApi extern\AsaApi
    if errorlevel 1 (
        echo [错误] 克隆 AsaApi 失败，请检查网络，或手动下载 AsaApi 解压到 extern\AsaApi
        pause & exit /b 1
    )
)

if not exist "extern\AsaApi\out_lib\AsaApi.lib" (
    echo [2/3] 下载 AsaApi 发布包并提取 AsaApi.lib ...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $tag='%ASA_TAG%'; $zip=Join-Path $env:TEMP 'AsaApi_release.zip'; $dir=Join-Path $env:TEMP ('asaapi_'+$tag); Invoke-WebRequest -Uri ('https://github.com/ArkServerApi/AsaApi/releases/download/'+$tag+'/AsaApi_'+$tag+'.zip') -OutFile $zip; if (Test-Path $dir) { Remove-Item $dir -Recurse -Force }; Expand-Archive $zip -DestinationPath $dir -Force; $lib=Get-ChildItem $dir -Recurse -Filter AsaApi.lib | Select-Object -First 1; if (-not $lib) { throw 'AsaApi.lib not found in release zip' }; New-Item -ItemType Directory -Force 'extern\AsaApi\out_lib' | Out-Null; Copy-Item $lib.FullName 'extern\AsaApi\out_lib\AsaApi.lib' -Force; Write-Host ('AsaApi.lib <- ' + $lib.FullName)"
    if errorlevel 1 (
        echo [错误] 获取 AsaApi.lib 失败（版本号或网络问题），请手动下载 AsaApi 发布包，把 Lib\AsaApi.lib 复制到 extern\AsaApi\out_lib\
        pause & exit /b 1
    )
)

echo [3/3] 编译 CrossChat.dll ...
cmake -S . -B build -A x64
if errorlevel 1 goto :fail
cmake --build build --config Release
if errorlevel 1 goto :fail

echo.
echo 构建完成: %~dp0dist\CrossChat.dll
echo 接着在项目根目录运行 deploy\deploy_plugin.ps1 即可部署到各服务器实例。
pause
exit /b 0

:fail
echo.
echo [错误] 构建失败：请确认已安装 Visual Studio 2022 的 C++ 桌面开发工作负载和 CMake。
pause
exit /b 1
