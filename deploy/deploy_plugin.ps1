<#
.SYNOPSIS
    CrossChat 一键部署脚本（适配「方舟：飞升 服务器管理器」多实例目录结构）

.DESCRIPTION
    扫描开服器目录（例如 D:\asmdata\Servers\Server1、Server2 ...），对每个包含
    ShooterGame\Binaries\Win64 的实例：
      1. 把 CrossChat.dll 与 PluginInfo.json 复制到 ArkApi\Plugins\CrossChat\
      2. 生成该地图独立的 config.json（MapName = 实例文件夹名）
      3. 把地图与日志路径合并进 bridge\config.json（已有配置不会被覆盖）

    前提：每个实例已经装好 AsaApi（存在 ArkApi 目录），且插件 DLL 已编译好
    （见 plugin\ 目录说明或 GitHub Actions 构建产物）。

.EXAMPLE
    .\deploy_plugin.ps1 -ServersRoot "D:\asmdata\Servers"
    .\deploy_plugin.ps1 -ServersRoot "D:\asmdata\Servers" -HubPort 10101 -Token "my-secret"
    .\deploy_plugin.ps1 -ServersRoot "D:\asmdata\Servers" -Uninstall
#>
[CmdletBinding()]
param(
    [string]$ServersRoot = "D:\asmdata\Servers",
    [string]$PluginSource = "",
    [string]$BotDir = "",
    [int]$HubPort = 10101,
    [string]$Token = "",
    [switch]$UpdatePluginConfig,
    [switch]$Uninstall,
    [switch]$SkipBotConfig
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
if (-not $PluginSource) { $PluginSource = Join-Path $projectRoot "plugin\dist" }
if (-not $BotDir) { $BotDir = Join-Path $projectRoot "bridge" }

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $enc)
}

Write-Host "==============================================" -ForegroundColor Cyan
Write-Host " CrossChat 跨服聊天插件部署工具" -ForegroundColor Cyan
Write-Host "==============================================" -ForegroundColor Cyan
Write-Host "开服器实例根目录: $ServersRoot"

if (-not (Test-Path -LiteralPath $ServersRoot)) {
    Write-Host "[错误] 找不到目录: $ServersRoot" -ForegroundColor Red
    Write-Host "       请用 -ServersRoot 指定管理器存放各服务器实例的目录（安装位置里写的 D:\asmdata\Servers）。"
    exit 1
}

$dllPath = Join-Path $PluginSource "CrossChat.dll"
$infoPath = Join-Path $PluginSource "PluginInfo.json"
if (-not (Test-Path -LiteralPath $infoPath)) {
    $infoPath = Join-Path $projectRoot "plugin\configs\PluginInfo.json"
}

if (-not $Uninstall) {
    if (-not (Test-Path -LiteralPath $dllPath)) {
        Write-Host "[错误] 未找到编译好的插件: $dllPath" -ForegroundColor Red
        Write-Host "       请先编译插件（见 README 的「编译插件」一节），或把构建产物 CrossChat.dll 放到 plugin\dist\ 下。"
        exit 1
    }
}

# 查找所有服务器实例（自身或一级子目录下存在 ShooterGame\Binaries\Win64）
$instances = @()
$candidates = @((Get-Item -LiteralPath $ServersRoot))
$candidates += @(Get-ChildItem -LiteralPath $ServersRoot -Directory -ErrorAction SilentlyContinue)
foreach ($dir in $candidates) {
    $win64 = Join-Path $dir.FullName "ShooterGame\Binaries\Win64"
    if (Test-Path -LiteralPath $win64) {
        $instances += [pscustomobject]@{ Name = $dir.Name; Path = $dir.FullName; Win64 = $win64 }
    }
}
$instances = $instances | Sort-Object Name

if ($instances.Count -eq 0) {
    Write-Host "[错误] 在 $ServersRoot 下没有找到任何包含 ShooterGame\Binaries\Win64 的服务器实例。" -ForegroundColor Red
    Write-Host "       请确认目录是否正确（开服器「安装位置」显示的路径）。"
    exit 1
}

Write-Host "发现 $($instances.Count) 个服务器实例: $(($instances | ForEach-Object { $_.Name }) -join ', ')"
Write-Host ""

$summary = @()
$botMaps = @()

foreach ($inst in $instances) {
    $arkApi = Join-Path $inst.Win64 "ArkApi"
    $pluginDir = Join-Path $arkApi "Plugins\CrossChat"
    $mapName = $inst.Name

    # 日志路径探测
    $logDir = Join-Path $inst.Path "ShooterGame\Saved\Logs"
    $logPath = Join-Path $logDir "ShooterGame.log"
    if (Test-Path -LiteralPath $logDir) {
        $newest = Get-ChildItem -LiteralPath $logDir -Filter "ShooterGame*.log" -File -ErrorAction SilentlyContinue |
                  Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($newest) { $logPath = $newest.FullName }
    }

    if ($Uninstall) {
        if (Test-Path -LiteralPath $pluginDir) {
            Remove-Item -LiteralPath $pluginDir -Recurse -Force
            $summary += [pscustomobject]@{ 实例 = $mapName; 结果 = "已移除插件目录" }
        } else {
            $summary += [pscustomobject]@{ 实例 = $mapName; 结果 = "未安装，跳过" }
        }
        continue
    }

    if (-not (Test-Path -LiteralPath $arkApi)) {
        $summary += [pscustomobject]@{ 实例 = $mapName; 结果 = "缺少 ArkApi 目录（未安装 AsaApi），已跳过" }
        continue
    }

    New-Item -ItemType Directory -Force -Path $pluginDir | Out-Null
    Copy-Item -LiteralPath $dllPath -Destination (Join-Path $pluginDir "CrossChat.dll") -Force
    if (Test-Path -LiteralPath $infoPath) {
        Copy-Item -LiteralPath $infoPath -Destination (Join-Path $pluginDir "PluginInfo.json") -Force
    }
    # 可选的 .arkapi 副本：服务器运行中放入可热重载（AsaApi 会自动改名替换）
    Copy-Item -LiteralPath $dllPath -Destination (Join-Path $pluginDir "CrossChat.dll.arkapi") -Force

    $cfgFile = Join-Path $pluginDir "config.json"
    if ((-not (Test-Path -LiteralPath $cfgFile)) -or $UpdatePluginConfig) {
        $pluginCfg = [ordered]@{
            MapName         = $mapName
            HubHost         = "127.0.0.1"
            HubPort         = $HubPort
            Token           = $Token
            ServerPort      = 0
            HeartbeatSeconds = 15
            ForwardModes    = @(0)
        }
        Write-Utf8NoBom $cfgFile ($pluginCfg | ConvertTo-Json -Depth 5)
    }

    $summary += [pscustomobject]@{ 实例 = $mapName; 结果 = "已安装 -> $pluginDir" }
    $botMaps += [pscustomobject]@{ name = $mapName; alias = ""; log = $logPath; enabled = $true }
}

$summary | Format-Table -AutoSize | Out-String | Write-Host

if ($Uninstall) {
    Write-Host "卸载完成（bridge\config.json 中的地图记录未删除，可在管理面板里删掉）。" -ForegroundColor Yellow
    exit 0
}

# 合并写入 bridge/config.json
if (-not $SkipBotConfig) {
    $botCfgPath = Join-Path $BotDir "config.json"
    $examplePath = Join-Path $BotDir "config.example.json"
    if (Test-Path -LiteralPath $botCfgPath) {
        try {
            $botCfg = Get-Content -LiteralPath $botCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        } catch {
            Write-Host "[警告] 现有 $botCfgPath 解析失败，跳过写入（原文件未改动）。" -ForegroundColor Yellow
            $botCfg = $null
        }
    } elseif (Test-Path -LiteralPath $examplePath) {
        $botCfg = Get-Content -LiteralPath $examplePath -Raw -Encoding UTF8 | ConvertFrom-Json
        $botCfg.onebot.group_id = 0
        $botCfg.maps = @()
    } else {
        $botCfg = $null
    }

    if ($null -ne $botCfg) {
        if (-not $botCfg.hub) { $botCfg | Add-Member -NotePropertyName hub -NotePropertyValue ([pscustomobject]@{ host = "127.0.0.1"; port = $HubPort; token = $Token }) -Force }
        $botCfg.hub.port = $HubPort
        if ($Token) { $botCfg.hub.token = $Token }

        $merged = @()
        $byName = @{}
        foreach ($m in @($botCfg.maps)) {
            if ($null -eq $m) { continue }
            if (-not $byName.ContainsKey($m.name)) {
                $merged += $m
                $byName[$m.name] = $m
            }
        }
        foreach ($nm in $botMaps) {
            if ($byName.ContainsKey($nm.name)) {
                # 已存在：保留用户设置的 alias / enabled，只补齐空的日志路径
                $exist = $byName[$nm.name]
                if (-not $exist.log) { $exist.log = $nm.log }
            } else {
                $merged += $nm
            }
        }
        $botCfg.maps = $merged
        Write-Utf8NoBom $botCfgPath ($botCfg | ConvertTo-Json -Depth 8)
        Write-Host "已更新机器人配置: $botCfgPath（地图数: $($merged.Count)）" -ForegroundColor Green
    }
}

Write-Host ""
Write-Host "下一步：" -ForegroundColor Cyan
Write-Host "  1. 逐个重启各服务器实例（或等开服器下次重启）让 CrossChat 插件加载；"
Write-Host "     启动日志出现 [CrossChat] 已连接中转 127.0.0.1:$HubPort 即成功。"
Write-Host "  2. 按 README 配置好 QQ 机器人（NapCat / Lagrange / go-cqhttp，OneBot v11 反向/正向 WS），"
Write-Host "     启动 $BotDir\start_bot.bat；"
Write-Host "  3. 打开管理面板 http://127.0.0.1:8080 ，填写 QQ 群号、地图显示名，点「保存并应用」。"
