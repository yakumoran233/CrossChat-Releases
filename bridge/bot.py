#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrossChat Bot —— 方舟：生存飞升(ASA) 跨服聊天 & QQ 群互通中转程序

它做四件事：
  1. 开一个本机 TCP 端口(Hub)接收各大地图 CrossChat 插件上报的公屏聊天；
  2. 把聊天转发到其它地图（插件显示到聊天栏）以及 QQ 群（OneBot v11 协议，NapCat / Lagrange / go-cqhttp 等均可）；
  3. 把 QQ 群里的消息转发进所有已连接的地图；
  4. 监听各大地图的服务器日志，把 上线/下线/驯服/玩家被击杀/自家恐龙被击杀/冰冻 等事件发到 QQ 群。

自带 Web 管理面板（默认 http://127.0.0.1:8080），可在浏览器里改开关、模板、地图、QQ 群号等。

依赖：Python 3.9+，aiohttp（见 requirements.txt）
运行：python bot.py --config config.json
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import datetime as dt
import hashlib
import json
import logging
import logging.handlers
import os
import re
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import time
import urllib.parse
import uuid
import zipfile
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from aiohttp import web

try:
    from ark_maps import ArkMaps, DEFAULT_ALIAS_FILENAME, DEFAULT_ALIAS_TEMPLATE
except Exception:  # pragma: no cover - 打包或包内导入时走相对导入
    from .ark_maps import ArkMaps, DEFAULT_ALIAS_FILENAME, DEFAULT_ALIAS_TEMPLATE

VERSION = "1.9.10"
UPDATE_DEFAULT_REPO = "yakumoran233/CrossChat-Releases"
UPDATE_DEFAULT_MIRRORS = ["https://gh-proxy.com/", "https://ghproxy.net/", "https://ghfast.top/"]

# 是否运行在 PyInstaller 打包出的单文件 exe 中
FROZEN = bool(getattr(sys, "frozen", False))


def _app_dir() -> Path:
    """程序工作目录：config.json / napcat / logs 都放在这里（exe 则在 exe 同目录）。"""
    if FROZEN:
        try:
            return Path(sys.executable).resolve().parent
        except OSError:
            return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def _resource_dir() -> Path:
    """只读资源目录：源码运行时同工作目录；单文件 exe 时为解包临时目录（_MEIPASS）。"""
    if FROZEN:
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
    return Path(__file__).resolve().parent


BASE_DIR = _app_dir()
RESOURCE_DIR = _resource_dir()
WEB_DIR = RESOURCE_DIR / "web"
DINOSAUR_NAMES_FILE = RESOURCE_DIR / "dinosaur_names.json"
ARK_GLOSSARY_FILE = RESOURCE_DIR / "ark_glossary.json"
RUNTIME_FILE = BASE_DIR / "crosschat_runtime.json"
LOG_FILE = BASE_DIR / "logs" / "crosschat.log"
DINOSAUR_LANGUAGES = ("zh", "en", "both")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

# ---------------------------------------------------------------------------
#  NapCat（QQ 机器人框架）一键安装相关常量
# ---------------------------------------------------------------------------
# 说明：NapCat 官方仓库在 2026 年底停止维护并清空了全部 Release，
# 下面按优先级列出社区续作 / 存档仓库（均可在面板「高级选项」里手动切换）。
NAPCAT_REPOS = [
    "XueyuanPang-Google/NapCatQQ",  # v4.18.42 完整存档（包含 Windows 一键包）
    "laowumdzz/NapCatQQ-Latest",    # 社区续作 v4.20.0（Shell 包）
    "kongdaokeji/NapCatQQ",         # v4.18.42 存档
    "whruls/NapCatQQ",              # v4.18.42 备份（包含 Windows 一键包）
    "NapNeko/NapCatQQ",             # 官方原仓库（已停止维护、无 Release）
]
# 注：NapNeko/NapCatQQ 原仓库已于 2026-11 停止维护并清空全部 Release，
# 社区存档里仍提供 NapCat.Shell.zip（Windows 手动版运行包，约 36MB）。
# 本程序只用这个包：把它解压后配合“用户自己安装的电脑版 QQ（QQNT）”运行，
# 不会自动下载 2GB 的 QQ 安装包（OneKey 一键包会去下载 QQ，所以不再使用）。
NAPCAT_SHELL_ZIP_NAME = "NapCat.Shell.zip"
NAPCAT_BUNDLED_VERSION = "v4.18.42"
NAPCAT_DEFAULT_MIRRORS = ["https://ghfast.top/", "https://ghproxy.net/"]
NAPCAT_META_FILE = "crosschat_napcat.json"

# 跨服聊天默认颜色（RGBA：R/G/B 0~255，A 0~1 或 0~255；面板里可点选预设或手填）
DEFAULT_CHAT_COLORS: Dict[str, str] = {
    "map": "255,255,0,1",       # 地图名颜色：黄
    "player": "255,255,255,1",  # 玩家名颜色：白
    "tribe": "255,0,0,1",       # 部落名颜色：红
    "message": "0,128,255,1",   # 消息内容颜色：天蓝
}
RGBA_RE = re.compile(r"^\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*$")
HHMM_RE = re.compile(r"^\s*(\d{1,2})\s*[:：]\s*(\d{1,2})\s*$")
# 游戏内绑定指令（宽松匹配）：开头 / ！ ! 可有可无，前缀 bdqq / bd / 绑定 均可，中间空格与 :：=+ 可有可无。
# 例：/bdqq 123456789、bdqq123456789、/绑定 123456789、bd123456789、绑定123456789、bdqq+123456789
RE_BIND_COMMAND = re.compile(
    r"^\s*[/／!！]?\s*(?:bdqq|bd|绑定)\s*[:：=+＋]?\s*"
    r"(?P<arg>[1-9]\d{4,11}|解除绑定|解除|解绑)?\s*$",
    re.IGNORECASE,
)
# 明显是绑定指令但参数写错（如 /bdqq abc、/绑定 xxx、bdqq 是啥）：只私聊回用法，不广播
RE_BIND_ATTEMPT = re.compile(
    r"^\s*(?:[/／!！]\s*(?:bdqq|bd|绑定)(?![a-z0-9])|bdqq(?=\s|$))",
    re.IGNORECASE,
)


def parse_bind_command(text: Any) -> Optional[str]:
    """识别游戏内绑定指令。返回绑定的 QQ 号 / 解绑关键词 / ""（参数不对，应回用法）；不是绑定指令返回 None。"""
    s = str(text or "")
    m = RE_BIND_COMMAND.match(s)
    if m:
        return (m.group("arg") or "").strip()
    if RE_BIND_ATTEMPT.match(s):
        return ""
    return None

log = logging.getLogger("crosschat")

# ---------------------------------------------------------------------------
#  默认配置
# ---------------------------------------------------------------------------

DEFAULT_CONFIG: Dict[str, Any] = {
    "hub": {
        "host": "127.0.0.1",
        "port": 10101,
        "token": "",
    },
    "onebot": {
        "ws_url": "ws://127.0.0.1:3001",
        "access_token": "",
        "group_id": 0,
        # 多 QQ 号绑定：每个机器人账号 = 一条连接（OneBot WebSocket）+ 要发的 QQ 群
        # bot_qq 填 0 表示自动识别实际登录的 QQ 号；group_id 填 0 表示暂不发送
        "bindings": [],
    },
    "web": {
        "host": "127.0.0.1",
        "port": 8080,
        "password": "",
    },
    "features": {
        "game_chat_to_qq": True,
        "qq_to_game": True,
        "cross_map_chat": True,
        "join_leave": True,
        "tame": True,
        "player_death": True,
        # 玩家被击杀通知显示部落名（如「摸鱼联盟部落的 Avocado」）；默认关闭保持原格式
        "player_death_show_tribe": False,
        "dino_killed": True,
        # 同部落玩家（自己人）击杀己方恐龙（“自己人杀自己龙”）：默认关闭不播报；
        # 自己骑着龙杀自己龙（击杀者是龙）本来就不会产生事件。设为 True 才播报同部落互杀。
        "dino_killed_by_tribe": False,
        # 驯服通知是否带上部落名：False=[[地图]] 玩家 驯服了 龙 - Lvl N
        # True=[[地图]] 部落名部落的玩家 驯服了 龙 - Lvl N（默认关闭）
        "tame_show_tribe": False,
        # 驯服防刷屏：同部落在设定分钟数内驯服同一种生物，只播报第一次（默认关闭，默认 30 分钟）
        "tame_tribe_dedupe": False,
        "tame_tribe_dedupe_minutes": 30,
        # 驯服攒批播报：全服累计驯服满 N 只合并成一条消息发送（每条带 [HH:MM] 现实时间）
        "tame_batch": False,
        "tame_batch_count": 5,
        # 最长等待分钟数：凑不满 N 只时超过该时间也把已攒的先发出来（0 = 不超时，严格凑满才发）
        "tame_batch_max_minutes": 10,
        "freeze": True,
        # 「我的信息」角色卡片附加字段：默认全部不显示（数据照常保存在本地 player_bindings.json），
        # 需要时在面板「功能开关 → 我的信息卡片显示内容」里单独打开
        "my_info_show_tribe_id": False,
        "my_info_show_steam_id": False,
        "my_info_show_bind_method": False,
        "my_info_show_bind_time": False,
        "my_info_show_location": False,
        # 开服提醒：日志出现「Server has completed startup and is now advertising for join」时发 QQ 群
        "server_started": True,
        # 只提醒最近这么多秒内的启动日志（防止刚启动程序补读旧日志时误发历史开服提醒）
        "server_started_max_age_sec": 900,
        "tail_from_end": True,
        "dedupe_seconds": 8,
        "ignore_prefixes": ["/", "!", "！"],
        # 驯服/击杀/冰冻通知里龙名的显示语言：zh=中文，en=英文，both=中文(English)
        "dinosaur_language": "zh",
        # 资源分布 / 刷龙密度图（/分布、/刷龙、/地图）：只在「资源分布」里填写的群号生效
        "resource_map": True,
        # 服务器人数查询：@机器人 发送「人数 / 在线人数 / 服务器人数」等关键词，回复总人数与各有人地图的人数
        "server_players": True,
        # 限制仅群主（owner）或群管理员（admin）可查询（OneBot sender.role 判定）
        "server_players_admin_only": False,
    },
    # 资源分布 / 刷龙密度图：允许使用与接收推送的 QQ 群（单独设置，逗号分隔；留空 = 功能不生效）
    "resource_map": {
        "group_ids": [],
    },
    # 一键自更新与地图数据包按需下载：走 GitHub Releases + 国内加速镜像，不带任何个人账号信息
    "update": {
        "repo": UPDATE_DEFAULT_REPO,
        "auto_check": True,
        "check_interval_sec": 180,
        "mirrors": list(UPDATE_DEFAULT_MIRRORS),
    },
    "templates": {
        "game_chat_to_qq": "[[{map}]] {player}: {message}",
        # 跨地图聊天：游戏聊天栏里发言人固定为「玩家名」（纯文本，ARK 不会解析发言人里的 RichColor 标签），
        # 彩色地图/部落/消息都放在消息正文里。{tribe} 形如 [部落名]（无部落为空），{map} 形如 [地图名]
        "cross_map_message": "{tribe}{map}: {message}",
        # QQ 群消息进入游戏：发言人固定显示「QQ群」，正文为「群昵称: 内容」
        "qq_to_game_message": "{name}: {message}",
        "join": "[[{map}]] {player} 进入了游戏",
        "leave": "[[{map}]] {player} 离开了游戏",
        "tame": "[[{map}]] {player} 驯服了 {dino} - Lvl {level}",
        "player_death": "[[{map}]] {player} - Lvl {level} 被 {killer} - Lvl {killer_level} 击杀了",
        "dino_killed": "[[{map}]] {owner}的{dino} - Lvl {level} 被 {killer} - Lvl {killer_level} 击杀了",
        "freeze": "[[{map}]] {player} 冰冻了 {dino} - Lvl {level}",
        # 开服提醒：{map}=地图显示名，{server}=日志里 "Server: \"xxx\" has successfully started!" 的服务器名
        "server_started": "[[{map}]] 服务器已开服，可以进服啦",
        # 停服提醒（本机检测到红 / 已停止且没能自动开启时）：{map}=地图显示名，{server}=开服器 profile 名，{reason}=原因
        "server_stopped": "[[{map}]] 服务器已停止运行（可能炸服了），请尽快处理！",
        # 清理野生龙完成后的 QQ 群提醒：{map}=地图显示名；{count}=成功张数；{maps}=成功地图显示名（顿号分隔）
        "wipe_done_all": "所有服务器清理野生龙成功",
        "wipe_done_one": "{map}清理野生龙成功",
        # 部分成功 / 全部失败：{ok}=成功张数，{failed}=失败张数，{total}=总张数，{failed_maps}=失败地图显示名
        "wipe_done_partial": "清理野生龙完成：{ok} 张成功，{failed} 张失败（{failed_maps}）",
        "wipe_done_failed": "清理野生龙失败：{failed_maps}",
        # 定时任务错过计划时间（电脑睡眠 / 程序当时没运行，且已超过宽限期，本次跳过不补跑）
        # {labels}=清野/存档等任务名，{time}=原计划时间，{late_minutes}=晚了多少分钟，
        # {grace_minutes}=宽限期分钟数，{next}=下一次执行时间
        "task_missed": "定时任务已错过：计划 {time} 的{labels}晚了 {late_minutes} 分钟（宽限期 {grace_minutes} 分钟），本次不补跑，下次执行：{next}",
    },
    # QQ 机器人（NapCat）一键安装：面板点按钮自动下载/安装/配置
    "napcat": {
        "install_dir": "",          # 留空 = 程序目录下的 napcat
        "source": "auto",           # auto 或 GitHub 仓库名，如 XueyuanPang-Google/NapCatQQ
        "mirrors": list(NAPCAT_DEFAULT_MIRRORS),  # 直连 GitHub 失败时自动尝试的下载加速前缀
        "qq_path": "",              # 电脑版 QQ 的 QQ.exe 路径；留空 = 自动检测（只需机器人，不会下载 QQ）
        # 接入方式：builtin=用本程序自带 NapCat（一键部署+手机扫码登录，默认）；
        #           existing=使用服务器上已经登录好的 QQ 机器人框架（OneBot v11 WS，如其它 NapCat / Lagrange），
        #                    不安装、不启动自带 NapCat，也不需要扫码
        "mode": "builtin",
        # 上次登录成功的 QQ 号（自动记录）：下次启动 NapCat 时用它自动快速登录，免扫码
        "quick_login_qq": "",
        # 退出/更新 CrossChat 时是否让 QQ 机器人继续在后台保持在线（True=保持在线，下次打开自动连上，不用重新登录）
        "keep_alive_on_exit": True,
        # 挂机掉线自动恢复：NapCat 进程退出 / QQ 被踢下线 / OneBot 长时间无响应时，自动重启 NapCat 并快速登录（默认开启）
        "auto_recover": True,
        # 可选：QQ 密码的 MD5（32 位十六进制）。配置后快速登录票据失效时会自动密码回退登录，无需人工再扫码
        "quick_password_md5": "",
    },
    # SnowLuma 一键部署（低风控方案：接管服务器上已正常登录的官方 QQ 客户端会话转 OneBot v11）
    "snowluma": {
        "install_dir": "",          # 留空 = 程序目录下的 snowluma 文件夹
        "webui_port": 5099,         # SnowLuma WebUI 端口
        "webui_password": "",       # 留空 = 首次部署自动生成并保存在本机 config.json
        "ws_port": 3001,            # SnowLuma 默认 ws-default 端口（若改过端口会按实际配置读取）
        "mirrors": ["https://gh-proxy.com/", "https://ghproxy.net/", "https://ghfast.top/"],
        "auto_attach": True,        # 自动接管本机已登录的官方 QQ 进程 + 自动把 WS 地址/Token 同步到 CrossChat
        "auto_recover": True,       # SnowLuma 进程意外退出时自动拉起（不影响已登录的官方 QQ 客户端）
        "keep_alive_on_exit": True, # 退出 CrossChat 时保持 SnowLuma 后台运行
        "accept_eula": False,       # 用户已在面板勾选同意 SnowLuma EULA 与隐私政策
    },
    # ARK 官方更新公告监测（移植自 ark_patch_watch）：检测到新版本自动发 QQ 群
    "ark_update": {
        "enabled": False,           # 是否订阅（面板「功能开关」里勾选）
        "interval_sec": 120,        # 检测间隔秒数（30~86400）
        "use_arkbaike": True,       # 免费公开源：arkbaike 镜像官方 Discord #patch-notes（含冬季仙境等官方 MOD 更新，自带中文译文）
        "use_dinoindex": True,      # 免费公开源：dinoindex 补丁追踪（聚合论坛+官方 Discord 镜像）
        "use_forum": False,         # 官方论坛 Server 大帖只随大版本更新且无小版本明细，默认不再抓取/推送
        "discord_token": "",        # 可选：Discord Bot Token（最快源，只保存在本机 config.json）
        "discord_channel_id": "1319488362159276064",  # 默认 ASA 官方 Discord #patch-notes 频道；也可用自动识别换成自己 Follow 的接收频道
        "steamcmd_path": "",        # 可选：本机 steamcmd.exe 路径（查 ASA 服务端 buildid，常比公告更早）
        "notify_group": True,       # 检测到更新时发 QQ 群
        "lang": "zh",               # 更新公告语言：zh=中文翻译（默认，用内置 ARK 中英对照词库），en=原文
        # 更新公告单独推送的 QQ 群（逗号分隔可填多个；留空 = 不推送，不会发到机器人绑定群）
        "group_ids": [],
    },
    # 民间汉化补丁更新监控（飞书文档更新日志）：检测到新版本自动发 QQ 群
    "hanhua_update": {
        "enabled": False,           # 是否启用检测（面板「民间汉化补丁更新监控」里勾选）
        "interval_sec": 300,        # 检测间隔秒数（30~86400）
        "log_url": "https://my.feishu.cn/wiki/Uoa2wrkEVi7S5skfpZuc2To2nBd",       # 更新日志飞书文档
        "file_url": "https://my.feishu.cn/wiki/ZipZwbSwZipThMkiFrHcibeCn6e",      # 推送文案末尾附带的更新文件下载链接
        # 汉化补丁推送的 QQ 群（逗号分隔可填多个；留空 = 不推送，不会发到机器人绑定群或官方更新群）
        "group_ids": [],
    },
    # 跨服聊天栏里各段文字的颜色（RichColor；面板提供选色器，改完点“保存并应用”）
    "chat_colors": {
        "enabled": True,
        "map": DEFAULT_CHAT_COLORS["map"],
        "player": DEFAULT_CHAT_COLORS["player"],
        "tribe": DEFAULT_CHAT_COLORS["tribe"],
        "message": DEFAULT_CHAT_COLORS["message"],
    },
    # 服务器实例根目录（如 D://asmdata//Servers）：用于自动读取各图 GameUserSettings.ini 的 RCON、以及面板一键部署插件
    "servers_root": "",
    # 可选：自动开服监控（检测炸服 / 关服后自动重新开启，参考 asa-monitor 面板监控脚本）
    # 每 interval_sec 秒查询一次面板 /api/servers，发现 Status=Stopped 时调用 /api/server/start?id=... 开启；
    # 同一台服务器两次自动开启至少间隔 start_cooldown_sec 秒。
    "auto_start": {
        "enabled": False,
        # 检测方式（互斥）：
        #   local=默认，只按本机开服器（ARK Server Manager）检测：进程 + 日志 → 绿/黄/红，不联网、不需要购买网页面板；
        #   panel=网页面板 API（「小灰灰 web 管理」，收费可选功能，用户自己购买并启用后选这个，需自行填写地址与密码）；
        #         选了 panel 就只查网页面板，不再检测本机开服器进程/日志。
        "mode": "local",
        "base_url": "",            # 仅 panel 方式使用；出厂默认留空，由用户自己填写
        "key": "",                 # 仅 panel 方式使用；网页面板的网页管理员密码，默认留空
        "interval_sec": 10,
        "start_cooldown_sec": 20,
        "request_timeout_sec": 8,
        "only_names": [],
        # 检测到「已停止」且没能自动开启时，是否发 QQ 群提醒（模板 templates.server_stopped）
        "notify_group": True,
    },
    # 定时任务：清理野生恐龙 / 存档，以及游戏内倒计时公告（需要该图 RCON 已开启并在监听）
    "tasks": {
        "wipe_enabled": False,
        "save_enabled": False,
        "mode": "daily",                 # interval=按间隔，daily=按每日时刻
        "interval_minutes": 60,
        "daily_times": ["04:00"],
        "announce": True,
        "announce_minutes": [10, 5, 1],
        "wipe_text": "【系统】野生恐龙清理还有 {minutes} 分钟，请注意收龙！",
        "save_text": "【系统】服务器即将存档，还有 {minutes} 分钟。",
        "target": "all",                 # all=全部已开服，或某张地图的标识（如 Server2）
        # 清理野生龙完成（定时或手动都算）后在 QQ 群发结果提醒：
        # 全部目标地图成功 → 模板 wipe_done_all（多图）/ wipe_done_one（单图）；部分失败/全部失败也会提醒
        # 错过宽限期（分钟）：到点时程序/电脑在睡眠或没运行，唤醒后如果已经比计划时间晚了超过这个分钟数，
        # 本次直接跳过（不补跑，避免中午开机突然清龙），等下一个计划时间；晚了但还在宽限期内才立即执行。
        "missed_grace_minutes": 15,
        # 到点自动唤醒电脑：注册 Windows 任务计划（WakeToRun）在每日计划时刻唤醒睡眠中的电脑，
        # 由常驻的 CrossChat 立刻执行清野/存档，完成后系统照常睡眠（不需要 24 小时不睡）。
        "wake_computer": True,
        "notify_qq": True,
    },
    # 程序自身运行选项
    "runtime": {
        # 可选：程序运行期间阻止 Windows 自动空闲睡眠（SetThreadExecutionState(ES_SYSTEM_REQUIRED)）。
        # 默认关闭——服务器应保持正常睡眠周期，靠 tasks.wake_computer 到点唤醒即可；
        # 只有电脑无法被唤醒、必须常开不睡时才需要打开。只阻止「空闲自动睡眠」，不影响手动睡眠/合盖/关屏。
        "prevent_sleep": False,
    },
    # 存档文件备份（可选）：存档（SaveWorld）成功后把该地图当前的 .ark 主存档（1 份）
    # 复制到用户指定目录；不会复制游戏自带的 *_WP_日期_时间.ark 历史备份快照。
    # 自动删除只清理 <备份目录>\CrossChatAutoSaves 下本程序创建的 CrossChat_*_YYYYMMDD-HHMMSS.ark（危险操作，默认关闭）
    "save_backup": {
        "enabled": False,
        "dir": "",
        "auto_delete_enabled": False,
        "keep_days": 7,
        "wait_seconds": 1,               # RCON SaveWorld 返回后等多少秒再复制（等游戏落盘）
    },
    "map_aliases": {},
    "maps": [],
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """把 override 合并进 base 的副本（dict 递归合并，其它类型直接替换）。"""
    result = copy.deepcopy(base)
    if not isinstance(override, dict):
        return result
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def normalize_rgba(value: Any, fallback: str) -> str:
    """把颜色统一为 "R,G,B,A" 文本（R/G/B 0~255，A 为 0~1）。非法输入回退默认值。"""
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        value = ",".join(str(x) for x in value)
    m = RGBA_RE.match(str(value or ""))
    if not m:
        return fallback
    r, g, b = (max(0, min(255, int(m.group(i)))) for i in (1, 2, 3))
    a_txt = m.group(4)
    if a_txt is None:
        a_val = 1.0
    else:
        try:
            a_val = float(a_txt)
        except ValueError:
            a_val = 1.0
        if a_val > 1.0:
            a_val = min(255.0, a_val) / 255.0
        a_val = max(0.0, min(1.0, a_val))
    a_str = ("%.3f" % a_val).rstrip("0").rstrip(".") or "0"
    return f"{r},{g},{b},{a_str}"


def rgba_to_rich(value: Any, fallback: str = "255,255,255,1") -> str:
    """转成 ARK <RichColor Color="r,g,b,a"> 使用的 0~1 浮点字符串。"""
    txt = normalize_rgba(value, normalize_rgba(fallback, "255,255,255,1"))
    r, g, b, a = txt.split(",")
    vals = (int(r) / 255.0, int(g) / 255.0, int(b) / 255.0, float(a))

    def fmt(x: float) -> str:
        return ("%.4f" % x).rstrip("0").rstrip(".") or "0"

    return f"{fmt(vals[0])},{fmt(vals[1])},{fmt(vals[2])},{fmt(vals[3])}"


def _norm_hhmm(value: Any) -> Optional[str]:
    m = HHMM_RE.match(str(value or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def _norm_group_ids(value: Any) -> List[int]:
    """QQ 群号列表：支持数组或逗号（中英文均可）/空格/顿号分隔的文本，只保留 5~15 位数字并去重。"""
    raw: List[Any]
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = re.split(r"[,，、;；\s]+", str(value or ""))
    out: List[int] = []
    for item in raw:
        digits = re.sub(r"\D", "", str(item or ""))
        if re.fullmatch(r"[1-9]\d{4,14}", digits):
            n = int(digits)
            if n not in out:
                out.append(n)
    return out


def normalize_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    merged = deep_merge(DEFAULT_CONFIG, cfg if isinstance(cfg, dict) else {})

    def to_int(value: Any, fallback: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    merged["hub"]["port"] = to_int(merged["hub"].get("port"), 10101)
    merged["web"]["port"] = to_int(merged["web"].get("port"), 8080)
    merged["features"]["dedupe_seconds"] = max(0, to_int(merged["features"].get("dedupe_seconds"), 8))
    lang = str(merged["features"].get("dinosaur_language") or "zh").strip().lower()
    if lang not in DINOSAUR_LANGUAGES:
        lang = "zh"
    merged["features"]["dinosaur_language"] = lang
    merged["features"]["server_started"] = bool(merged["features"].get("server_started", True))
    merged["features"]["server_started_max_age_sec"] = max(
        30, min(86400, to_int(merged["features"].get("server_started_max_age_sec"), 900))
    )
    merged["features"]["dino_killed_by_tribe"] = bool(merged["features"].get("dino_killed_by_tribe", False))
    merged["features"]["player_death_show_tribe"] = bool(merged["features"].get("player_death_show_tribe", False))
    merged["features"]["tame_show_tribe"] = bool(merged["features"].get("tame_show_tribe", False))
    merged["features"]["tame_tribe_dedupe"] = bool(merged["features"].get("tame_tribe_dedupe", False))
    merged["features"]["tame_tribe_dedupe_minutes"] = max(
        1, min(10080, to_int(merged["features"].get("tame_tribe_dedupe_minutes"), 30))
    )
    merged["features"]["tame_batch"] = bool(merged["features"].get("tame_batch", False))
    merged["features"]["tame_batch_count"] = max(
        1, min(1000, to_int(merged["features"].get("tame_batch_count"), 5))
    )
    merged["features"]["tame_batch_max_minutes"] = max(
        0, min(1440, to_int(merged["features"].get("tame_batch_max_minutes"), 10))
    )
    merged["features"]["resource_map"] = bool(merged["features"].get("resource_map", True))
    merged["features"]["server_players"] = bool(merged["features"].get("server_players", True))
    merged["features"]["server_players_admin_only"] = bool(merged["features"].get("server_players_admin_only", False))
    for _k in ("my_info_show_tribe_id", "my_info_show_steam_id", "my_info_show_bind_method",
               "my_info_show_bind_time", "my_info_show_location"):
        merged["features"][_k] = bool(merged["features"].get(_k, False))
    if not isinstance(merged["features"].get("ignore_prefixes"), list):
        merged["features"]["ignore_prefixes"] = ["/"]
    if not isinstance(merged.get("map_aliases"), dict):
        merged["map_aliases"] = {}

    # ---------------- OneBot：支持多个 QQ 机器人 / 多个群绑定 ----------------
    ob = merged.get("onebot")
    if not isinstance(ob, dict):
        ob = {}
        merged["onebot"] = ob
    raw_bindings = ob.get("bindings")
    bindings: List[Dict[str, Any]] = []
    if isinstance(raw_bindings, list):
        for item in raw_bindings:
            if not isinstance(item, dict):
                continue
            ws_url = str(item.get("ws_url") or "").strip()
            if not ws_url:
                continue
            idx = len(bindings) + 1
            bid = str(item.get("id") or "").strip() or f"b{idx}"
            # 保证 id 唯一
            used = {b["id"] for b in bindings}
            base_bid = bid
            n = 2
            while bid in used:
                bid = f"{base_bid}-{n}"
                n += 1
            bindings.append({
                "id": bid,
                "name": str(item.get("name") or "").strip() or f"机器人 {idx}",
                "enabled": bool(item.get("enabled", True)),
                "ws_url": ws_url,
                "access_token": str(item.get("access_token") or ""),
                "bot_qq": max(0, to_int(item.get("bot_qq"), 0)),
                "group_id": max(0, to_int(item.get("group_id"), 0)),
            })
    if not bindings:
        # 兼容旧配置：原来的单机器人字段迁移成第一条绑定
        bindings.append({
            "id": "b1",
            "name": "机器人 1",
            "enabled": True,
            "ws_url": str(ob.get("ws_url") or "ws://127.0.0.1:3001").strip() or "ws://127.0.0.1:3001",
            "access_token": str(ob.get("access_token") or ""),
            "bot_qq": max(0, to_int(ob.get("bot_qq"), 0)),
            "group_id": max(0, to_int(ob.get("group_id"), 0)),
        })
    ob["bindings"] = bindings
    # 旧字段始终与第一条绑定保持同步（NapCat 一键安装、旧接口、测试都读取这些字段）
    ob["ws_url"] = bindings[0]["ws_url"]
    ob["access_token"] = bindings[0]["access_token"]
    ob["group_id"] = bindings[0]["group_id"]
    ob["bot_qq"] = bindings[0]["bot_qq"]

    # ---------------- 聊天颜色 ----------------
    cc = merged.get("chat_colors")
    if not isinstance(cc, dict):
        cc = {}
        merged["chat_colors"] = cc
    cc["enabled"] = bool(cc.get("enabled", True))
    for key in ("map", "player", "tribe", "message"):
        cc[key] = normalize_rgba(cc.get(key), DEFAULT_CHAT_COLORS[key])

    # ---------------- 定时任务 ----------------
    tk = merged.get("tasks")
    if not isinstance(tk, dict):
        tk = {}
        merged["tasks"] = tk
    tk["wipe_enabled"] = bool(tk.get("wipe_enabled", False))
    tk["save_enabled"] = bool(tk.get("save_enabled", False))
    mode = str(tk.get("mode") or "daily").strip().lower()
    if mode not in ("interval", "daily"):
        mode = "daily"
    tk["mode"] = mode
    tk["interval_minutes"] = max(1, min(10080, to_int(tk.get("interval_minutes"), 60)))
    raw_times = tk.get("daily_times")
    if isinstance(raw_times, str):
        raw_times = [x for x in re.split(r"[,，\s]+", raw_times) if x]
    times: List[str] = []
    if isinstance(raw_times, list):
        for t in raw_times:
            nt = _norm_hhmm(t)
            if nt and nt not in times:
                times.append(nt)
    if not times:
        times = ["04:00"]
    tk["daily_times"] = sorted(times)
    tk["announce"] = bool(tk.get("announce", True))
    raw_mins = tk.get("announce_minutes")
    if isinstance(raw_mins, str):
        raw_mins = re.split(r"[,，\s]+", raw_mins)
    mins: List[int] = []
    if isinstance(raw_mins, list):
        for m in raw_mins:
            try:
                mi = int(str(m).strip())
            except (TypeError, ValueError):
                continue
            if 0 <= mi <= 1440 and mi not in mins:
                mins.append(mi)
    tk["announce_minutes"] = sorted(mins, reverse=True)
    tk["wipe_text"] = str(tk.get("wipe_text") or DEFAULT_CONFIG["tasks"]["wipe_text"])
    tk["save_text"] = str(tk.get("save_text") or DEFAULT_CONFIG["tasks"]["save_text"])
    tk["target"] = str(tk.get("target") or "all").strip() or "all"
    tk["notify_qq"] = bool(tk.get("notify_qq", True))
    tk["missed_grace_minutes"] = max(1, min(1440, to_int(tk.get("missed_grace_minutes"), 15)))
    tk["wake_computer"] = bool(tk.get("wake_computer", True))

    # ---------------- 程序运行选项 ----------------
    rt = merged.get("runtime")
    if not isinstance(rt, dict):
        rt = {}
        merged["runtime"] = rt
    rt["prevent_sleep"] = bool(rt.get("prevent_sleep", False))

    # ---------------- 存档文件备份 ----------------
    sb = merged.get("save_backup")
    if not isinstance(sb, dict):
        sb = {}
        merged["save_backup"] = sb
    sb["enabled"] = bool(sb.get("enabled", False))
    sb["dir"] = str(sb.get("dir") or "").strip()
    sb["auto_delete_enabled"] = bool(sb.get("auto_delete_enabled", False))
    sb["keep_days"] = max(1, min(3650, to_int(sb.get("keep_days"), 7)))
    sb["wait_seconds"] = max(0, min(60, to_int(sb.get("wait_seconds"), 1)))

    merged["servers_root"] = str(merged.get("servers_root") or "").strip()

    # ---------------- 一键自更新与地图数据包 ----------------
    # 注：UPDATE_DEFAULT_REPO 常量定义在文件后部，这里用字面量默认值避免导入顺序问题
    upd = merged.get("update")
    if not isinstance(upd, dict):
        upd = {}
        merged["update"] = upd
    repo_val = str(upd.get("repo") or "yakumoran233/CrossChat-Releases").strip().strip("/")
    upd["repo"] = repo_val or "yakumoran233/CrossChat-Releases"
    upd["auto_check"] = bool(upd.get("auto_check", True))
    upd["check_interval_sec"] = max(60, min(3600, to_int(upd.get("check_interval_sec"), 180)))
    raw_mirrors = upd.get("mirrors")
    if isinstance(raw_mirrors, str):
        raw_mirrors = [x.strip() for x in raw_mirrors.split(",") if x.strip()]
    if not isinstance(raw_mirrors, list) or not raw_mirrors:
        raw_mirrors = ["https://gh-proxy.com/", "https://ghproxy.net/", "https://ghfast.top/"]
    upd["mirrors"] = [str(x).strip() for x in raw_mirrors if str(x).strip()]

    # ---------------- 自动开服监控 ----------------
    aas = merged.get("auto_start")
    if not isinstance(aas, dict):
        aas = {}
        merged["auto_start"] = aas
    aas["enabled"] = bool(aas.get("enabled", False))
    # 检测方式只有两种且互斥：local=本机开服器检测（默认）；panel=网页面板 API（可选，收费功能）
    raw_mode = str(aas.get("mode") or "").strip().lower()
    mode = "panel" if raw_mode == "panel" else "local"
    aas["mode"] = mode
    aas["notify_group"] = bool(aas.get("notify_group", True))
    aas["base_url"] = str(aas.get("base_url") or "").strip().rstrip("/")
    aas["key"] = str(aas.get("key") or "").strip()
    aas["interval_sec"] = max(2, min(3600, to_int(aas.get("interval_sec"), 10)))
    aas["start_cooldown_sec"] = max(0, min(86400, to_int(aas.get("start_cooldown_sec"), 20)))
    aas["request_timeout_sec"] = max(1, min(60, to_int(aas.get("request_timeout_sec"), 8)))
    names_raw = aas.get("only_names")
    if isinstance(names_raw, str):
        names_raw = re.split(r"[,，\s]+", names_raw)
    if not isinstance(names_raw, list):
        names_raw = []
    aas["only_names"] = [str(x).strip() for x in names_raw if str(x).strip()]

    # ---------------- ARK 官方更新公告监测 ----------------
    au = merged.get("ark_update")
    if not isinstance(au, dict):
        au = {}
        merged["ark_update"] = au
    au["enabled"] = bool(au.get("enabled", False))
    au["interval_sec"] = max(30, min(86400, to_int(au.get("interval_sec"), 120)))
    au["use_arkbaike"] = bool(au.get("use_arkbaike", True))
    au["use_dinoindex"] = bool(au.get("use_dinoindex", True))
    au["use_forum"] = bool(au.get("use_forum", False))
    au["discord_token"] = str(au.get("discord_token") or "").strip()
    cid = str(au.get("discord_channel_id") or "").strip()
    # 旧默认 735188487615283232 是 2020 年 ASE（方舟1代）#patch-notes 频道 ID，自动迁移为 ASA 官方 #patch-notes
    if cid in ("", "735188487615283232"):
        cid = DEFAULT_CONFIG["ark_update"]["discord_channel_id"]
    au["discord_channel_id"] = cid
    au["steamcmd_path"] = str(au.get("steamcmd_path") or "").strip()
    au["notify_group"] = bool(au.get("notify_group", True))
    au["lang"] = "en" if str(au.get("lang") or "").strip().lower() in ("en", "en-us", "original", "orig", "原文", "英文") else "zh"
    au["group_ids"] = _norm_group_ids(au.get("group_ids"))

    # ---------------- 民间汉化补丁更新监控 ----------------
    hu = merged.get("hanhua_update")
    if not isinstance(hu, dict):
        hu = {}
        merged["hanhua_update"] = hu
    hu["enabled"] = bool(hu.get("enabled", False))
    hu["interval_sec"] = max(30, min(86400, to_int(hu.get("interval_sec"), 300)))
    hu["log_url"] = str(hu.get("log_url") or DEFAULT_CONFIG["hanhua_update"]["log_url"]).strip() or \
        DEFAULT_CONFIG["hanhua_update"]["log_url"]
    hu["file_url"] = str(hu.get("file_url") or DEFAULT_CONFIG["hanhua_update"]["file_url"]).strip() or \
        DEFAULT_CONFIG["hanhua_update"]["file_url"]
    hu["group_ids"] = _norm_group_ids(hu.get("group_ids"))

    # ---------------- 资源分布 / 刷龙密度图（单独群号） ----------------
    rm = merged.get("resource_map")
    if not isinstance(rm, dict):
        rm = {}
        merged["resource_map"] = rm
    rm["group_ids"] = _norm_group_ids(rm.get("group_ids"))

    # ---------------- NapCat 一键安装配置 ----------------
    napcat = merged.get("napcat")
    if not isinstance(napcat, dict):
        napcat = {}
        merged["napcat"] = napcat
    _m_raw = str(napcat.get("mode") or "").strip().lower()
    if _m_raw in ("existing", "external", "framework", "已有", "已有框架"):
        napcat["mode"] = "existing"
    elif _m_raw in ("snowluma", "sl"):
        napcat["mode"] = "snowluma"
    else:
        napcat["mode"] = "builtin"
    napcat["install_dir"] = str(napcat.get("install_dir") or "").strip()
    napcat["qq_path"] = str(napcat.get("qq_path") or "").strip()
    source = str(napcat.get("source") or "auto").strip() or "auto"
    if source.lower() != "auto":
        # 允许直接粘贴 GitHub 链接或 owner/repo，统一成 owner/repo
        s = source
        for prefix in ("https://github.com/", "http://github.com/", "github.com/",
                       "https://api.github.com/repos/", "api.github.com/repos/"):
            if s.lower().startswith(prefix):
                s = s[len(prefix):]
                break
        s = s.strip("/")
        if s.lower().endswith(".git"):
            s = s[:-4]
        parts = [p for p in s.split("/") if p]
        source = parts[0] + "/" + parts[1] if len(parts) >= 2 else "auto"
    napcat["source"] = source
    mirrors = napcat.get("mirrors")
    if isinstance(mirrors, str):
        mirrors = [mirrors]
    if not isinstance(mirrors, list):
        mirrors = list(NAPCAT_DEFAULT_MIRRORS)
    napcat["mirrors"] = [str(m).strip() for m in mirrors if str(m).strip()]
    qlq = re.sub(r"\D", "", str(napcat.get("quick_login_qq") or ""))
    napcat["quick_login_qq"] = qlq if re.fullmatch(r"[1-9]\d{4,11}", qlq) else ""
    napcat["keep_alive_on_exit"] = bool(napcat.get("keep_alive_on_exit", True))
    napcat["auto_recover"] = bool(napcat.get("auto_recover", True))
    qp_raw = str(napcat.get("quick_password_md5") or "").strip()
    qpmd5 = re.sub(r"\s+", "", qp_raw).lower()
    if qp_raw and not re.fullmatch(r"[0-9a-fA-F]{32}", qpmd5):
        # 用户直接填了明文密码：只在本机计算 MD5 后保存，绝不把明文写进 config.json
        napcat["quick_password_md5"] = hashlib.md5(qp_raw.encode("utf-8")).hexdigest()
    else:
        napcat["quick_password_md5"] = qpmd5 if re.fullmatch(r"[0-9a-f]{32}", qpmd5) else ""

    sl = merged.get("snowluma")
    if not isinstance(sl, dict):
        sl = {}
        merged["snowluma"] = sl
    sl["install_dir"] = str(sl.get("install_dir") or "").strip()
    sl["webui_port"] = max(1024, min(65535, to_int(sl.get("webui_port"), 5099) or 5099))
    sl["ws_port"] = max(1024, min(65535, to_int(sl.get("ws_port"), 3001) or 3001))
    sl["webui_password"] = str(sl.get("webui_password") or "").strip()
    sl_mirrors = sl.get("mirrors")
    if isinstance(sl_mirrors, str):
        sl_mirrors = [sl_mirrors]
    if not isinstance(sl_mirrors, list):
        sl_mirrors = list(DEFAULT_CONFIG["snowluma"]["mirrors"])
    sl["mirrors"] = [str(m).strip() for m in sl_mirrors if str(m).strip()]
    sl["auto_attach"] = bool(sl.get("auto_attach", True))
    sl["auto_recover"] = bool(sl.get("auto_recover", True))
    sl["keep_alive_on_exit"] = bool(sl.get("keep_alive_on_exit", True))
    sl["accept_eula"] = bool(sl.get("accept_eula", False))

    maps = []
    if isinstance(merged.get("maps"), list):
        for item in merged["maps"]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            maps.append({
                "name": name,
                "alias": str(item.get("alias") or "").strip(),
                "log": str(item.get("log") or "").strip(),
                "enabled": bool(item.get("enabled", True)),
                "rcon_host": str(item.get("rcon_host") or "").strip(),
                "rcon_port": max(0, min(65535, to_int(item.get("rcon_port"), 0))),
                "rcon_password": str(item.get("rcon_password") or ""),
            })
    merged["maps"] = maps
    return merged


def load_config(path: Path) -> Dict[str, Any]:
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"配置文件解析失败 {path}: {exc}")
        return normalize_config(raw)
    cfg = normalize_config({})
    save_config(path, cfg)
    return cfg


def save_config(path: Path, cfg: Dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:  # noqa: D105
        return "{" + key + "}"


def render_template(template: str, **data: Any) -> str:
    try:
        return str(template).format_map(_SafeDict(data))
    except Exception:  # noqa: BLE001  模板写错时不要拖垮转发
        return str(template)


# ---------------------------------------------------------------------------
#  生物名称中英文对照（数据来自 https://www.ark.run/dinos 导出表）
# ---------------------------------------------------------------------------

class DinosaurNames:
    """把日志里的英文生物名按设置显示为 中文 / 英文 / 中英双语。

    - 精确命中内嵌对照表（dinosaur_names.json）时使用表里的规范中英文名；
    - 日志里常见的变体前缀（Juvenile / Baby / Aberrant / Tek / X- / R- / Skeletal ...）
      会先拆掉前缀再查表，中文模式下自动拼回对应中文前缀；
    - 查不到的名字（多半是玩家名、部落名或未收录生物）原样返回，不做任何改动。
    """

    # (英文前缀小写, 中文前缀, 英文规范前缀)
    PREFIXES = (
        ("aberrant ", "畸变", "Aberrant "),
        ("tek ", "泰克", "Tek "),
        ("skeletal ", "骨架", "Skeletal "),
        ("polar ", "极地", "Polar "),
        ("party ", "派对", "Party "),
        ("bunny ", "兔耳", "Bunny "),
        ("diseased ", "病变", "Diseased "),
        ("enraged ", "狂暴", "Enraged "),
        ("ice ", "寒冰", "Ice "),
        ("fire ", "火焰", "Fire "),
        ("lightning ", "闪电", "Lightning "),
        ("poison ", "剧毒", "Poison "),
        ("alpha ", "精英", "Alpha "),
        ("x-", "X-", "X-"),
        ("r-", "R-", "R-"),
    )
    # 幼年个体：日志写 Juvenile Xxx / Baby Xxx，显示时去掉，按物种名翻译
    GROWTH_PREFIXES = ("juvenile ", "baby ")

    # BOSS 难度档（ark.run 对照：gamma=简单 beta=中等 alpha=困难）
    BOSS_TIERS = {
        "gamma": ("Gamma", "简单"),
        "beta": ("Beta", "中等"),
        "alpha": ("Alpha", "困难"),
    }
    BOSS_SUFFIX_RE = re.compile(r"^(?P<base>.+?)\s*\(\s*(?P<tier>gamma|beta|alpha)\s*\)$", re.I)

    def __init__(self, path: Path = DINOSAUR_NAMES_FILE):
        self.by_en: Dict[str, str] = {}       # 英文名(小写) -> 中文名
        self.canonical: Dict[str, str] = {}   # 英文名(小写) -> 规范英文名
        self.boss_cn: Dict[str, str] = {}     # BOSS 基础英文名(小写) -> 中文名
        self.boss_en: Dict[str, str] = {}     # BOSS 基础英文名(小写) -> 规范英文名
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            log.warning("加载生物名称对照表失败 %s: %s", path, exc)
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        # species: ark.run 导出表；extras: 人工补充的活动/变体生物
        for section in ("species", "extras"):
            table = raw.get(section)
            if not isinstance(table, dict):
                continue
            for en, zh in table.items():
                en_s, zh_s = str(en).strip(), str(zh).strip()
                if not en_s or not zh_s:
                    continue
                self.by_en.setdefault(en_s.lower(), zh_s)
                self.canonical.setdefault(en_s.lower(), en_s)
        # bosses: ark.run BOSS 首领图鉴 21 个首领对照（覆盖同英文名基础词条，并以 BOSS 中文名为准）
        boss_table = raw.get("bosses")
        if isinstance(boss_table, dict):
            for en, zh in boss_table.items():
                en_s, zh_s = str(en).strip(), str(zh).strip()
                if not en_s or not zh_s:
                    continue
                low = en_s.lower()
                self.boss_cn[low] = zh_s
                self.boss_en[low] = en_s
                self.by_en[low] = zh_s
                self.canonical[low] = en_s

    def __len__(self) -> int:
        return len(self.by_en)

    def _lookup(self, name: str, allow_prefix: bool = True) -> Optional[tuple]:
        """返回 (规范英文名, 中文名)；查不到返回 None。"""
        key = str(name or "").strip()
        if not key:
            return None
        low = key.lower()
        if low in self.by_en:
            return self.canonical[low], self.by_en[low]

        # BOSS 难度写法：日志里多为 Megapithecus (Alpha)，也有 Alpha Megapithecus
        m_boss = self.BOSS_SUFFIX_RE.match(key)
        if m_boss:
            b_low = m_boss.group("base").strip().lower()
            tier_en, tier_zh = self.BOSS_TIERS[m_boss.group("tier").lower()]
            if b_low in self.boss_cn:
                b_en = self.boss_en[b_low]
                return f"{b_en} ({tier_en})", f"{self.boss_cn[b_low]}({tier_zh})"
        for t_low, (t_en, t_zh) in self.BOSS_TIERS.items():
            prefix = t_low + " "
            if low.startswith(prefix):
                b_low = key[len(prefix):].strip().lower()
                if b_low in self.boss_cn:
                    b_en = self.boss_en[b_low]
                    return f"{t_en} {b_en}", f"{self.boss_cn[b_low]}({t_zh})"

        for prefix in self.GROWTH_PREFIXES:
            if low.startswith(prefix):
                got = self._lookup(key[len(prefix):])
                if got:
                    return got
                break

        if allow_prefix:
            for prefix, zh_prefix, en_prefix in self.PREFIXES:
                if low.startswith(prefix):
                    got = self._lookup(key[len(prefix):], allow_prefix=False)
                    if got:
                        return en_prefix + got[0], zh_prefix + got[1]
            if low.endswith(" ghost"):
                got = self._lookup(key[: -len(" ghost")], allow_prefix=False)
                if got:
                    return got[0] + " Ghost", "幽灵" + got[1]
        return None

    def display(self, name: Any, language: str = "zh") -> str:
        raw = str(name or "").strip()
        if not raw:
            return raw
        got = self._lookup(raw)
        if got is None:
            return raw  # 未收录，保持原文
        en, zh = got
        if language == "en":
            return en
        if language == "both":
            return f"{zh}({en})" if en and en != zh else zh
        return zh


# ---------------------------------------------------------------------------
#  服务器日志解析
#   日志样例（ASA）：
#     ... 08.33.04: yakumo_ran [UniqueNetId:0002... Platform:None] joined this ARK!
#     ... 08.40.51: Bobette of Tribe 2233 Tamed a Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino)!
#     ... 08.33.46: Avocado - Lvl 245 (摸鱼联盟) was killed by a Cerberax - Lvl 45 ()!
#     ... 08.58.55: Pteranodon - Lvl 284 (Pteranodon) (摸鱼联盟) was killed by a Raptor - Lvl 95 ()!
#     ... 08.55.12: Tribe 屠步, ID 1330333925: Day 61, 18:31:34: 屠步 froze Pyraxus - Lvl 280 (Pyraxus))
#   带 <RichColor> 的部落日志行往往是重复信息（同一条会再输出一行纯文本），因此只做补充解析并交给去重处理。
# ---------------------------------------------------------------------------

RE_JOIN = re.compile(
    r"\d{4}\.\d{2}\.\d{2}_\d{2}\.\d{2}\.\d{2}: (?P<name>.+?) "
    r"\[UniqueNetId:(?P<eos>[0-9a-fA-F]+) Platform:\w+\] joined this ARK!"
)
RE_LEAVE = re.compile(
    r"\d{4}\.\d{2}\.\d{2}_\d{2}\.\d{2}\.\d{2}: (?P<name>.+?) "
    r"\[UniqueNetId:(?P<eos>[0-9a-fA-F]+) Platform:\w+\] left this ARK!"
)
# 驯服纯文本汇总行： "Bobette of Tribe 2233 Tamed a ..."；部落名也可能是文字（如 "Human of Tribe 无敌测试 Tamed a ..."）
RE_TAME = re.compile(
    r"(?P<player>[^:\[\]<>]+?) of Tribe (?P<tribe>[^:\[\]<>]+?) Tamed a (?P<dino>.+?) - Lvl (?P<level>\d+)"
)
RE_FREEZE = re.compile(
    r": (?P<player>[^:<>]+?) froze (?P<dino>.+?) - Lvl (?P<level>\d+) \((?P<species>[^()]*)\)"
)
# 驯服汇总行 Lvl 后面的括号里是标准物种名（例如 "Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino)!" 里的 X-Woolly Rhino）
RE_TAME_SPECIES_PAREN = re.compile(r"-\s*Lvl\s*\d+\s*\((?P<species>[^()]+)\)")


def tame_species_name(dino: Any, line: str = "") -> str:
    """提取驯服事件的归一化物种键：优先取 Lvl 后括号内的物种名，去掉 Juvenile/Baby 前缀并转小写。"""
    m = RE_TAME_SPECIES_PAREN.search(str(line or ""))
    raw = m.group("species").strip() if m else str(dino or "").strip()
    low = raw.lower()
    for prefix in ("juvenile ", "baby "):
        if low.startswith(prefix):
            raw = raw[len(prefix):].strip()
            break
    return raw.casefold()
# 玩家 / 部落恐龙 被击杀（纯文本汇总行）
RE_KILLED = re.compile(
    r"(?P<victim>[^:\[\]<>]+?) - Lvl (?P<vlevel>\d+) \((?P<p1>[^()]*)\)(?: \((?P<p2>[^()]*)\))? "
    r"was killed by (?:a |an )?(?P<killer>.+?) - Lvl (?P<klevel>\d+)(?P<kid>-\d+)? \((?P<ktribe>[^()]*)\)!"
)
# 仅出现在 <RichColor> 部落日志里的玩家阵亡行
RE_TRIBEMEMBER_KILLED = re.compile(
    r"Tribemember (?P<player>.+?) - Lvl (?P<level>\d+) was killed by (?:a |an )?(?P<killer>.+?) - Lvl (?P<klevel>\d+)!"
)


# ARK 开服日志标记（开服提醒用）：
#   [2026.12.26-15.38.17:412][  9]Server: "333测试" has successfully started!
#   [2026.12.26-15.40.37:427][237]Server has completed startup and is now advertising for join. (17.05GB Mem)
# 第二行出现时服务器才真正可以进服，所以以它作为「已开服」提醒的触发点；第一行只用来记下服务器名。
RE_LOG_TIMESTAMP = re.compile(r"^\[(\d{4})\.(\d{2})\.(\d{2})-(\d{2})\.(\d{2})\.(\d{2}):(\d{3})\]")
RE_SERVER_STARTED_LINE = re.compile(r'Server:\s*"(?P<name>[^"]*)"\s+has successfully started!')
RE_SERVER_ADVERTISING_LINE = re.compile(r"has completed startup and is now advertising for join", re.I)


def log_line_age_seconds(line: str, now_utc: Optional[float] = None) -> Optional[float]:
    """解析 ARK 日志行首的 UTC 时间戳，返回该行距现在多少秒；解析不到返回 None。"""
    m = RE_LOG_TIMESTAMP.match(str(line or ""))
    if not m:
        return None
    try:
        ts = dt.datetime(
            int(m.group(1)), int(m.group(2)), int(m.group(3)),
            int(m.group(4)), int(m.group(5)), int(m.group(6)),
            tzinfo=dt.timezone.utc,
        ).timestamp()
    except (ValueError, OverflowError):
        return None
    now = time.time() if now_utc is None else now_utc
    return now - ts


def parse_log_line(line: str) -> List[Dict[str, Any]]:
    """把一行服务器日志解析成事件列表（通常 0 或 1 个）。"""
    events: List[Dict[str, Any]] = []

    m = RE_JOIN.search(line)
    if m:
        return [{"kind": "join", "player": m.group("name").strip(), "eos": m.group("eos")}]

    m = RE_LEAVE.search(line)
    if m:
        return [{"kind": "leave", "player": m.group("name").strip(), "eos": m.group("eos")}]

    m = RE_TAME.search(line)
    if m and "<RichColor" not in line.split("Tamed")[0][-80:]:
        # 纯文本汇总行： "Bobette of Tribe 2233 Tamed a ..."; RichColor 行没有 "of Tribe"
        events.append({
            "kind": "tame",
            "player": m.group("player").strip(),
            "tribe": m.group("tribe").strip(),
            "tribe_id": m.group("tribe").strip(),
            "dino": m.group("dino").strip(),
            "level": m.group("level"),
        })
        return events

    m = RE_FREEZE.search(line)
    if m:
        events.append({
            "kind": "freeze",
            "player": m.group("player").strip(),
            "dino": m.group("dino").strip(),
            "species": m.group("species").strip(),
            "level": m.group("level"),
        })
        return events

    if "<RichColor" in line:
        # 部落日志里带颜色的行：只补充解析“Tribemember xxx was killed”
        m = RE_TRIBEMEMBER_KILLED.search(line)
        if m:
            events.append({
                "kind": "player_death",
                "player": m.group("player").strip(),
                "level": m.group("level"),
                "tribe": "",
                "killer": m.group("killer").strip(),
                "killer_level": m.group("klevel"),
            })
        return events

    m = RE_KILLED.search(line)
    if m:
        victim = m.group("victim").strip()
        low = victim.lower()
        if low.startswith("your ") or low.startswith("tribemember "):
            return events
        killer = m.group("killer").strip()
        if m.group("p2") is not None:
            # 两个括号： 名字 - Lvl N (物种) (部落)  => 部落驯养的恐龙
            events.append({
                "kind": "dino_killed",
                "dino": victim,
                "species": m.group("p1").strip(),
                "owner": m.group("p2").strip() or m.group("ktribe").strip(),
                "level": m.group("vlevel"),
                "killer": killer,
                "killer_level": m.group("klevel"),
                # 击杀者带 -玩家ID 且括号里有部落 → 玩家击杀（同部落就是“自己人杀自己龙”）
                "killer_is_player": bool(m.group("kid")),
                "killer_tribe": m.group("ktribe").strip(),
            })
        else:
            # 一个括号： 玩家名 - Lvl N (部落)
            events.append({
                "kind": "player_death",
                "player": victim,
                "level": m.group("vlevel"),
                "tribe": m.group("p1").strip(),
                "killer": killer,
                "killer_level": m.group("klevel"),
            })
    return events


# ---------------------------------------------------------------------------
#  插件连接
# ---------------------------------------------------------------------------

class PluginClient:
    __slots__ = ("map_name", "server_port", "writer", "connected_at", "peer")

    def __init__(self, map_name: str, server_port: Any, writer: asyncio.StreamWriter, peer: Any):
        self.map_name = map_name
        self.server_port = server_port
        self.writer = writer
        self.connected_at = time.time()
        self.peer = peer


# ---------------------------------------------------------------------------
#  OneBot v11 (NapCat / Lagrange / go-cqhttp ...) WebSocket 客户端
# ---------------------------------------------------------------------------

class OneBotClient:
    """一条 OneBot v11 正向 WebSocket 连接（对应一个机器人 QQ 号 + 一个目标群）。"""

    def __init__(self, manager: "OneBotManager", binding: Dict[str, Any], index: int):
        self.manager = manager
        self.bridge = manager.bridge
        self.binding = binding
        self.index = index
        self.ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self.connected = False
        self.detected_qq = 0
        self.nickname = ""
        self.mismatch = False      # 配置了 bot_qq 但实际登录的不是这个号
        self.offline_flag = False  # 收到 bot_offline 或 get_status 检测到离线时为 True
        self.last_error = ""
        self._task: Optional[asyncio.Task] = None
        self._pending: Dict[str, asyncio.Future] = {}
        # 上次把「连接失败/断开」写进实时动态的时间（monotonic）；断线重连期间每 10 分钟最多记一条，
        # 避免 QQ 机器人没开时每 3 秒刷一条把「实时动态」300 条容量占满、把定时清野/存档等日志挤掉
        self._last_conn_warn = 0.0

    @property
    def bid(self) -> str:
        return str(self.binding.get("id") or f"b{self.index}")

    @property
    def active(self) -> bool:
        return bool(self.connected and not self.mismatch)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"onebot-{self.bid}")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._close_ws()
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.cancel()
        self._pending.clear()

    async def _close_ws(self) -> None:
        self.connected = False
        ws, self.ws = self.ws, None
        if ws is not None and not ws.closed:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass

    async def _run(self) -> None:
        label = self.binding.get("name") or self.bid
        while True:
            url = str(self.binding.get("ws_url") or "").strip()
            if not url:
                await asyncio.sleep(2)
                continue
            headers = {}
            token = str(self.binding.get("access_token") or "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            self.mismatch = False
            self.offline_flag = False
            login_task: Optional[asyncio.Task] = None
            try:
                async with self.bridge.session.ws_connect(url, headers=headers, heartbeat=25, max_msg_size=0) as ws:
                    self.ws = ws
                    self.connected = True
                    self.last_error = ""
                    self._last_conn_warn = 0.0
                    self.bridge.log_event("onebot", f"QQ 机器人「{label}」已连接: {url}")
                    login_task = asyncio.create_task(self._fetch_login_info(ws), name=f"logininfo-{self.bid}")
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            try:
                                data = json.loads(msg.data)
                            except (ValueError, TypeError):
                                continue
                            await self._handle_payload(data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                await self._close_ws()
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                now_m = time.monotonic()
                if now_m - self._last_conn_warn >= 600.0:
                    self._last_conn_warn = now_m
                    self.bridge.log_event(
                        "warn",
                        f"QQ 机器人「{label}」连接失败/断开: {exc}（每 3 秒自动重连，之后 10 分钟内不再重复刷屏）",
                    )
                else:
                    log.debug("QQ 机器人「%s」连接失败/断开（已节流）: %s", label, exc)
            finally:
                if login_task is not None and not login_task.done():
                    login_task.cancel()
                was = self.connected
                await self._close_ws()
                if was:
                    self.bridge.log_event("onebot", f"QQ 机器人「{label}」连接已断开，3 秒后重连")
            await asyncio.sleep(3)

    async def _fetch_login_info(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """连接后自动查询实际登录的 QQ 号，用于校验/显示绑定。"""
        label = self.binding.get("name") or self.bid
        try:
            resp = await self._call_action(ws, "get_login_info", {}, timeout=5.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"自动识别 QQ 号失败: {exc}"
            self.bridge.log_event("warn", f"QQ 机器人「{label}」暂时没查到登录 QQ 号: {exc}")
            return
        if not isinstance(resp, dict) or resp.get("status") == "failed" or int(resp.get("retcode") or 0) not in (0, 1):
            self.last_error = "获取登录 QQ 号失败"
            return
        info = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        try:
            qq = int(info.get("user_id") or 0)
        except (TypeError, ValueError):
            qq = 0
        self.detected_qq = qq
        self.nickname = str(info.get("nickname") or "").strip()
        bound = int(self.binding.get("bot_qq") or 0)
        if qq:
            try:
                self.bridge.napcat.remember_login_qq(qq)
            except Exception:  # noqa: BLE001
                pass
            if bound and qq != bound:
                self.mismatch = True
                self.last_error = f"实际登录 QQ {qq} 与绑定 QQ {bound} 不一致"
                self.bridge.log_event(
                    "warn",
                    f"QQ 机器人「{label}」实际登录的是 {qq}{'（' + self.nickname + '）' if self.nickname else ''}，"
                    f"和面板绑定的 QQ {bound} 不一致，已暂停这条连接的消息收发，请改绑定或换回对应 QQ 登录",
                )
            else:
                self.bridge.log_event(
                    "onebot",
                    f"QQ 机器人「{label}」已识别当前登录 QQ：{qq}" + (f"（{self.nickname}）" if self.nickname else ""),
                )

    async def _call_action(self, ws: aiohttp.ClientWebSocketResponse, action: str, params: Dict[str, Any],
                           timeout: float = 5.0) -> Dict[str, Any]:
        echo = f"cc-{self.bid}-{uuid.uuid4().hex[:8]}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[echo] = fut
        try:
            await ws.send_json({"action": action, "params": params, "echo": echo})
            resp = await asyncio.wait_for(fut, timeout=timeout)
            return resp if isinstance(resp, dict) else {}
        finally:
            self._pending.pop(echo, None)

    async def check_online(self, timeout: float = 6.0) -> Optional[bool]:
        """主动调用 get_status 检查 QQ 账号是否在线；返回 True/False，查询失败或超时返回 None。"""
        ws = self.ws
        if ws is None or ws.closed or not self.connected:
            return None
        try:
            resp = await self._call_action(ws, "get_status", {}, timeout=timeout)
        except Exception:  # noqa: BLE001
            return None
        data = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else None
        if not data or "online" not in data:
            return None
        online = bool(data.get("online"))
        self.offline_flag = not online
        return online

    async def _handle_payload(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        # 动作响应（带 echo，没有 post_type）
        echo = data.get("echo")
        if echo is not None and "post_type" not in data:
            fut = self._pending.get(str(echo))
            if fut is not None and not fut.done():
                fut.set_result(data)
            return
        if "post_type" not in data:
            return
        try:
            if data.get("post_type") == "notice" and data.get("notice_type") == "bot_offline":
                # NapCat 被踢下线时会推送 bot_offline 通知，但 3001 WS 不一定断开，必须显式处理
                self.offline_flag = True
                tag = str(data.get("tag") or "")
                msg = str(data.get("message") or "")
                detail = " ".join(x for x in (tag, msg) if x)
                try:
                    self.bridge.napcat.note_bot_offline(detail)
                except Exception:  # noqa: BLE001
                    pass
                return
            if data.get("post_type") == "message" and data.get("message_type") == "group":
                await self.bridge.on_qq_group_message(data, self)
        except Exception:  # noqa: BLE001
            log.exception("处理 QQ 消息出错")

    @staticmethod
    def extract_text(message: Any) -> str:
        if isinstance(message, list):
            parts = []
            for seg in message:
                if isinstance(seg, dict) and seg.get("type") == "text":
                    parts.append(str((seg.get("data") or {}).get("text") or ""))
            return "".join(parts)
        if isinstance(message, str):
            return re.sub(r"\[CQ:[^\]]+\]", "", message)
        return ""

    @staticmethod
    def message_mentions(message: Any, self_id: Any = None) -> bool:
        """消息里是否 @ 了机器人自己（@全体成员 qq=all 不算）。"""
        if isinstance(message, str):
            return "[CQ:at," in message and "qq=all" not in message
        if not isinstance(message, list):
            return False
        me = str(self_id or "").strip()
        for seg in message:
            if isinstance(seg, dict) and seg.get("type") == "at":
                qq = str((seg.get("data") or {}).get("qq") or "").strip()
                if qq and qq != "all" and (not me or qq == me):
                    return True
        return False

    @staticmethod
    def compose_message(text: str = "", at_qq: Any = None, image: Optional[bytes] = None) -> Any:
        """拼 OneBot 消息：纯文本返回字符串；带 @ / 图片时返回消息段数组。"""
        text = str(text or "")
        parts: List[Dict[str, Any]] = []
        if at_qq is not None and str(at_qq).strip():
            parts.append({"type": "at", "data": {"qq": str(at_qq)}})
            if text:
                text = " " + text
                if len(text) > 1700:
                    text = text[:1697] + "..."
        elif len(text) > 1800:
            text = text[:1797] + "..."
        if text:
            parts.append({"type": "text", "data": {"text": text}})
        if image:
            parts.append({"type": "image", "data": {"file": "base64://" + base64.b64encode(image).decode("ascii")}})
        if not parts:
            return ""
        if len(parts) == 1 and parts[0]["type"] == "text":
            return parts[0]["data"]["text"]
        return parts

    async def send_to_group(self, group_id: int, text: str = "", at_qq: Any = None,
                            image: Optional[bytes] = None) -> bool:
        """通过当前机器人 QQ 发送到指定群（群号可不同于绑定群，用于更新公告 / 资源分布图单独推送）。"""
        ws = self.ws
        label = self.binding.get("name") or self.bid
        try:
            gid = int(group_id or 0)
        except (TypeError, ValueError):
            gid = 0
        if ws is None or ws.closed or not self.connected:
            return False
        if self.mismatch:
            self.bridge.log_event("warn", f"QQ 机器人「{label}」登录 QQ 与绑定不一致，已跳过发群 {gid}")
            return False
        if gid <= 0:
            return False
        message = self.compose_message(text, at_qq=at_qq, image=image)
        if not message:
            return False
        payload = {
            "action": "send_group_msg",
            "params": {"group_id": gid, "message": message},
            "echo": f"send-{self.bid}-{uuid.uuid4().hex[:8]}",
        }
        try:
            await ws.send_json(payload)
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.warning("机器人「%s」发送群 %s 消息失败: %s", label, gid, exc)
            return False

    async def send_group(self, text: str, at_qq: Any = None, image: Optional[bytes] = None) -> bool:
        """只通过当前绑定的机器人 QQ 发到它绑定的那个群。"""
        return await self.send_to_group(int(self.binding.get("group_id") or 0), text, at_qq=at_qq, image=image)

    def status(self, configured: Dict[str, Any]) -> Dict[str, Any]:
        b = self.binding
        return {
            "id": self.bid,
            "name": str(b.get("name") or ""),
            "enabled": bool(b.get("enabled", True)),
            "ws_url": str(b.get("ws_url") or ""),
            "access_token": str(b.get("access_token") or ""),
            "bot_qq": int(b.get("bot_qq") or 0),
            "group_id": int(b.get("group_id") or 0),
            "connected": bool(self.connected),
            "active": bool(self.active),
            "detected_qq": int(self.detected_qq or 0),
            "nickname": self.nickname,
            "mismatch": bool(self.mismatch),
            "last_error": self.last_error,
        }


class OneBotManager:
    """管理多台 QQ 机器人（每条绑定独立连接、自动识别登录 QQ 号、只发自己绑定的群）。"""

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self.clients: List[OneBotClient] = []

    def start(self) -> None:
        self.clients = []
        bindings = self.bridge.config["onebot"].get("bindings") or []
        for i, b in enumerate(bindings, start=1):
            if not isinstance(b, dict) or not b.get("enabled", True):
                continue
            c = OneBotClient(self, b, i)
            self.clients.append(c)
            c.start()

    async def stop(self) -> None:
        clients, self.clients = self.clients, []
        for c in clients:
            try:
                await c.stop()
            except Exception:  # noqa: BLE001
                pass

    async def restart(self) -> None:
        await self.stop()
        self.start()

    @property
    def connected(self) -> bool:
        return any(c.active for c in self.clients)

    @property
    def connected_any(self) -> bool:
        return any(c.connected for c in self.clients)

    async def send_group(self, text: str, at_qq: Any = None, image: Optional[bytes] = None) -> bool:
        sent = False
        for c in list(self.clients):
            try:
                if await c.send_group(text, at_qq=at_qq, image=image):
                    sent = True
            except Exception:  # noqa: BLE001
                log.exception("机器人「%s」发送消息异常", c.binding.get("name") or c.bid)
        return sent

    async def send_to_groups(self, group_ids: Any, text: str = "", at_qq: Any = None,
                             image: Optional[bytes] = None) -> Dict[str, Any]:
        """用当前在线的机器人 QQ 把同一条消息（可带图）发到指定的一组群号。"""
        gids = _norm_group_ids(group_ids)
        if not gids:
            return {"ok": False, "error": "还没有设置群号（多个群号用逗号分隔）", "sent": [], "failed": []}
        client = next((c for c in self.clients if c.active), None)
        if client is None:
            return {"ok": False, "error": "QQ 机器人未连接", "sent": [], "failed": list(gids)}
        sent: List[int] = []
        failed: List[int] = []
        for gid in gids:
            try:
                ok = await client.send_to_group(gid, text=text, at_qq=at_qq, image=image)
            except Exception:  # noqa: BLE001
                log.exception("向群 %s 发送消息异常", gid)
                ok = False
            (sent if ok else failed).append(gid)
        err = ""
        if not sent:
            err = "发送失败：QQ 机器人连接异常" if not failed else "发送失败，请检查机器人是否在线/在群内"
        elif failed:
            err = f"部分群发送失败：{', '.join(str(g) for g in failed)}"
        return {"ok": bool(sent), "error": err, "sent": sent, "failed": failed}

    def status_list(self) -> List[Dict[str, Any]]:
        by_id = {c.bid: c for c in self.clients}
        out: List[Dict[str, Any]] = []
        for i, b in enumerate(self.bridge.config["onebot"].get("bindings") or [], start=1):
            if not isinstance(b, dict):
                continue
            bid = str(b.get("id") or f"b{i}")
            c = by_id.get(bid)
            if c is not None:
                out.append(c.status(b))
            else:
                out.append({
                    "id": bid, "name": str(b.get("name") or ""), "enabled": bool(b.get("enabled", True)),
                    "ws_url": str(b.get("ws_url") or ""), "access_token": str(b.get("access_token") or ""),
                    "bot_qq": int(b.get("bot_qq") or 0), "group_id": int(b.get("group_id") or 0),
                    "connected": False, "active": False, "detected_qq": 0, "nickname": "",
                    "mismatch": False, "last_error": "",
                })
        return out


# ---------------------------------------------------------------------------
#  可选：自动开服监控（炸服 / 关服自动重新开启）
# ---------------------------------------------------------------------------

AUTO_START_STATUS_LABEL = {
    "Running": "运行中（绿）",
    "Stopped": "已停止（红）",
    "Initializing": "启动中（黄）",
    "Stopping": "关闭中（黄）",
    "Updating": "更新中（黄）",
    "Unknown": "未知",
}

AUTO_START_MODE_LABEL = {
    "local": "本机检测（开服器进程 + 日志 · 默认）",
    "panel": "网页面板 API（小灰灰 web 管理 · 可选收费功能）",
}

INSTANCE_EXE_PARTS = ("ShooterGame", "Binaries", "Win64", "ArkAscendedServer.exe")
LOCAL_LOG_PARTS = ("ShooterGame", "Saved", "Logs", "ShooterGame.log")

# 本机日志里「正在关闭 / 保存」的标记（只在最后若干行里找，避免误判）
RE_LOCAL_STOPPING = re.compile(
    r"shutting down|server has been shutdown|LogExit|Executing StaticShutdown|"
    r"Bringing (?:the )?World.*down|shutdown complete|Closing by request|Log file closed",
    re.I,
)


def _norm_path_key(path: Any) -> str:
    """路径比较用：转绝对路径 + 统一大小写/斜杠（Windows）。"""
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except Exception:  # noqa: BLE001
        return str(path or "").replace("/", "\\").lower()


def _enum_ark_server_processes() -> List[str]:
    """返回当前正在运行的 ArkAscendedServer.exe 可执行文件完整路径列表（已归一化）。
    Windows 用进程快照 + QueryFullProcessImageNameW（不依赖 wmic / PowerShell）；其它系统读 /proc。"""
    found: List[str] = []
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            TH32CS_SNAPPROCESS = 0x00000002
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
            k32.Process32FirstW.restype = wintypes.BOOL
            k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
            k32.Process32NextW.restype = wintypes.BOOL
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
            ]
            k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snap and snap != INVALID_HANDLE_VALUE:
                try:
                    entry = PROCESSENTRY32W()
                    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                    ok = k32.Process32FirstW(snap, ctypes.byref(entry))
                    while ok:
                        if str(entry.szExeFile).lower() == "arkascendedserver.exe":
                            hproc = k32.OpenProcess(
                                PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID)
                            if hproc:
                                try:
                                    buf = ctypes.create_unicode_buffer(32768)
                                    size = wintypes.DWORD(len(buf))
                                    if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                                        found.append(buf.value)
                                finally:
                                    k32.CloseHandle(hproc)
                        ok = k32.Process32NextW(snap, ctypes.byref(entry))
                finally:
                    k32.CloseHandle(snap)
        except Exception:  # noqa: BLE001
            log.debug("枚举 ArkAscendedServer 进程失败", exc_info=True)
    else:
        try:
            for pid in os.listdir("/proc"):
                if not pid.isdigit():
                    continue
                try:
                    target = os.readlink(f"/proc/{pid}/exe")
                except OSError:
                    continue
                if os.path.basename(target).lower() == "arkascendedserver.exe":
                    found.append(target)
        except OSError:
            pass
    return [_norm_path_key(p) for p in found]


def _read_log_tail_text(path: Path, max_bytes: int = 262144) -> Optional[str]:
    """读取日志末尾若干字节（共享只读，不阻止游戏改名/写入）；文件不存在或读失败返回 None。"""
    try:
        with _open_shared_read(path) as f:
            try:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - max_bytes))
                raw = f.read()
            except OSError:
                raw = f.read()
    except OSError:
        return None
    return raw.decode("utf-8-sig", errors="ignore")


def local_instance_status(instance_dir: str, running_exes: List[str]) -> Tuple[str, str]:
    """按本机开服器（ARK Server Manager）图标语义判断单个实例状态：
      - 没有 ArkAscendedServer.exe 进程 → Stopped（红）
      - 进程在、日志已出现 advertising for join → Running（绿）
      - 进程在、日志还没有 advertising → Initializing（黄，正在开服）
      - 进程在、日志末尾出现关闭/保存标记 → Stopping（黄，正在关闭）
    返回 (状态, 说明)。"""
    inst = Path(str(instance_dir))
    exe_key = _norm_path_key(str(inst.joinpath(*INSTANCE_EXE_PARTS)))
    if exe_key not in set(running_exes):
        return "Stopped", "没有发现该实例的 ArkAscendedServer.exe 进程"
    text = _read_log_tail_text(inst.joinpath(*LOCAL_LOG_PARTS))
    if not text or not text.strip():
        return "Initializing", "进程已启动，日志尚未生成"
    # 只看本次运行的部分：从最后一个 "Log file open" 开始（日志被追加/未改名时避免把上次运行的标记当成本次）
    idx = text.rfind("Log file open")
    cur = text[idx:] if idx >= 0 else text
    tail = "\n".join(cur.splitlines()[-40:])
    if RE_LOCAL_STOPPING.search(tail):
        return "Stopping", "进程仍在，日志显示正在关闭 / 保存"
    if RE_SERVER_ADVERTISING_LINE.search(cur):
        return "Running", "进程运行中，日志已出现 advertising for join"
    return "Initializing", "进程已启动，尚未出现 advertising for join"


def _asm_profiles(servers_root: str) -> List[Dict[str, str]]:
    """读取开服器（ARK Server Manager）的 *.profile：ProfileID / ProfileName / InstallDirectory。
    约定数据目录下 Servers 与 Profiles 同级（如 G:\\asmdata\\Servers 与 G:\\asmdata\\Profiles）。"""
    root = str(servers_root or "").strip()
    if not root:
        return []
    out: List[Dict[str, str]] = []
    try:
        pdir = Path(root).resolve().parent / "Profiles"
    except OSError:
        return out
    if not pdir.is_dir():
        return out
    for pf in sorted(pdir.glob("*.profile")):
        try:
            data = json.loads(pf.read_text(encoding="utf-8-sig", errors="ignore"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        inst = str(data.get("InstallDirectory") or "").strip()
        if not inst:
            continue
        out.append({
            "profile_id": str(data.get("ProfileID") or "").strip(),
            "profile_name": str(data.get("ProfileName") or "").strip() or Path(inst).name,
            "dir": inst,
            "server_map": str(data.get("ServerMap") or "").strip(),
        })
    return out


def asm_profile_lookup(servers_root: str) -> Dict[str, Dict[str, str]]:
    """按实例目录（归一化路径）索引开服器 profile：
    {dir_key: {"name": ProfileName(如 JB/WE), "id": ProfileID, "folder": 实例文件夹名, "dir": ...}}"""
    out: Dict[str, Dict[str, str]] = {}
    for pf in _asm_profiles(servers_root):
        key = _norm_path_key(pf["dir"])
        out[key] = {
            "name": pf.get("profile_name") or "",
            "id": pf.get("profile_id") or "",
            "dir": pf.get("dir") or "",
            "folder": Path(pf.get("dir") or "").name,
            "server_map": pf.get("server_map") or "",
        }
    return out


def _instance_dir_from_log(log_path: str) -> str:
    """从 ...\\<实例>\\ShooterGame\\Saved\\Logs\\ShooterGame.log 反推实例目录；不像该布局则返回空串。"""
    if not log_path:
        return ""
    p = Path(str(log_path))
    parts = p.parts
    for i in range(len(parts) - 1, -1, -1):
        if str(parts[i]).lower() == "shootergame":
            if i >= 1:
                return str(Path(*parts[:i]))
            return ""
    return ""


def list_local_instances(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """列出本机需要检测的服务器实例（合并：开服器 profile → 实例根目录扫描 → 地图配置）。
    每个条目：dir / name（显示名：地图别名 > profile 名 > 文件夹名）/ aliases（供 only_names 匹配）/
    profile_id / map_name / profile_name / folder。"""
    root = str(config.get("servers_root") or "").strip()
    entries: List[Dict[str, Any]] = []
    seen: Dict[str, Dict[str, Any]] = {}

    def add(inst_dir: str, profile_name: str = "", profile_id: str = "",
            map_name: str = "", alias: str = "") -> None:
        if not inst_dir:
            return
        key = _norm_path_key(inst_dir)
        e = seen.get(key)
        if e is None:
            e = {"dir": str(inst_dir), "folder": Path(str(inst_dir)).name, "profile_name": "",
                 "profile_id": "", "map_name": "", "alias": ""}
            seen[key] = e
            entries.append(e)
        if profile_name and not e["profile_name"]:
            e["profile_name"] = profile_name
        if profile_id and not e["profile_id"]:
            e["profile_id"] = profile_id
        if map_name:
            e["map_name"] = map_name
            if alias:
                e["alias"] = alias

    for pf in _asm_profiles(root):
        add(pf["dir"], pf["profile_name"], pf["profile_id"])

    if root:
        try:
            subs = sorted(Path(root).iterdir())
        except OSError:
            subs = []
        for sub in subs:
            try:
                if not sub.is_dir():
                    continue
                has_exe = sub.joinpath(*INSTANCE_EXE_PARTS).is_file()
                has_logs = sub.joinpath("ShooterGame", "Saved", "Logs").is_dir()
                if has_exe or has_logs:
                    add(str(sub), profile_name="")
            except OSError:
                continue

    for m in config.get("maps") or []:
        if not isinstance(m, dict) or not m.get("name") or m.get("enabled", True) is False:
            continue
        inst_dir = _instance_dir_from_log(resolve_map_log(m, root))
        if inst_dir:
            add(inst_dir, map_name=str(m["name"]), alias=str(m.get("alias") or ""))

    for e in entries:
        e["name"] = e.get("alias") or e.get("profile_name") or e.get("map_name") or e["folder"]
        raw = [e.get("folder"), e.get("profile_name"), e.get("map_name"), e.get("alias"), e.get("profile_id")]
        e["aliases"] = []
        for x in raw:
            x = str(x or "").strip()
            if x and x not in e["aliases"]:
                e["aliases"].append(x)
    return entries


class AutoStartMonitor:
    """可选功能：定时查询 ASA 网页面板（如「ASA小灰灰 web 管理」）的服务器列表，
    发现某台服务器 Status == "Stopped"（已停止 / 炸服）就自动调用开启接口重新开服。

    参考本地 asa-monitor 脚本的面板接口：
      GET  {base_url}/api/servers?key=KEY                  -> [{ProfileId, Name, Status, StatusText}, ...]
      POST {base_url}/api/server/start?id=PROFILE&key=KEY   -> {"ok": true, ...}

    规则与脚本一致：
      - Stopped -> 自动开启（同一台服务器两次点击至少间隔 start_cooldown_sec 秒）
      - Running / 初始化等其它状态 -> 不处理，等下一轮检测
      - 网页面板密钥无效（401）只告警一次
    """

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self._task: Optional[asyncio.Task] = None
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._sig = ""
        self.last_check_at: float = 0.0
        self.last_error = ""
        self.auth_warned = False
        self.last_servers: List[Dict[str, Any]] = []
        self.last_summary: Dict[str, Any] = {
            "running": 0, "stopped": 0, "other": 0, "stopped_names": [], "other_names": [],
        }
        self.last_action: Optional[Dict[str, Any]] = None
        self.last_source = ""
        self.last_panel_error = ""
        self._panel_backoff_until = 0.0
        self._last_status: Dict[str, str] = {}
        self._last_start: Dict[str, float] = {}

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="auto-start-monitor")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def wake(self) -> None:
        """配置变更后唤醒检测循环，让开关 / 参数立即生效。"""
        self._wake.set()

    @staticmethod
    def _sig_of(cfg: Dict[str, Any]) -> str:
        keys = ("enabled", "mode", "base_url", "key", "interval_sec", "start_cooldown_sec",
                "request_timeout_sec", "only_names", "notify_group")
        return json.dumps({k: cfg.get(k) for k in keys}, sort_keys=True, ensure_ascii=False)

    def _reset_runtime(self) -> None:
        self._last_status.clear()
        self._last_start.clear()
        self.last_servers = []
        self.last_summary = {"running": 0, "stopped": 0, "other": 0, "stopped_names": [], "other_names": []}
        self.last_error = ""
        self.last_action = None
        self.auth_warned = False
        self.last_check_at = 0.0
        self.last_source = ""
        self.last_panel_error = ""
        self._panel_backoff_until = 0.0

    async def _api_request(self, cfg: Dict[str, Any], path: str, method: str = "GET") -> Tuple[int, str]:
        base = str(cfg.get("base_url") or "").strip().rstrip("/")
        if not base:
            raise RuntimeError("没有填写面板地址（base_url）")
        sep = "&" if "?" in path else "?"
        url = base + path + sep + "key=" + urllib.parse.quote(str(cfg.get("key") or ""), safe="")
        session = self.bridge.session
        if session is None or session.closed:
            raise RuntimeError("网络会话尚未就绪")
        timeout = aiohttp.ClientTimeout(total=float(cfg.get("request_timeout_sec") or 8))
        data = b"" if method == "POST" else None
        async with session.request(method, url, data=data, timeout=timeout) as resp:
            return resp.status, await resp.text()

    @staticmethod
    def _parse_json(text: str) -> Any:
        try:
            return json.loads(text) if text else None
        except (ValueError, TypeError):
            return None

    async def _run(self) -> None:
        while True:
            try:
                cfg = self.bridge.config.get("auto_start") or {}
                enabled = bool(cfg.get("enabled"))
                sig = self._sig_of(cfg)
                if sig != self._sig:
                    self._sig = sig
                    self._reset_runtime()
                    if enabled:
                        mode = str(cfg.get("mode") or "local")
                        mode_txt = AUTO_START_MODE_LABEL.get(mode, mode)
                        target = (cfg.get('base_url') or '（未填面板地址）') if mode != "local" else "本机进程 + 日志"
                        self.bridge.log_event(
                            "monitor",
                            f"自动开服监控已开启（{mode_txt}）：每 {int(cfg.get('interval_sec') or 10)} 秒检测 "
                            f"{target}",
                        )
                if enabled:
                    await self.check_once()
                    timeout = float(cfg.get("interval_sec") or 10)
                else:
                    timeout = 1.0
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("自动开服监控循环异常")
                await asyncio.sleep(2.0)

    async def _fetch_panel_servers(self, cfg: Dict[str, Any]):
        """查询网页面板 /api/servers。
        返回 (servers, panel_err, early)：
          servers    列表（成功）
          panel_err  可重试的连接/HTTP/格式错误说明（auto 模式会退回本机检测）
          early      硬错误（401 密钥无效）时应直接写回结果 dict"""
        try:
            status, body = await self._api_request(cfg, "/api/servers", "GET")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            detail = str(exc).strip() or repr(exc) or exc.__class__.__name__
            return None, f"请求服务器列表失败：{detail}", None
        if status == 401:
            self.last_error = "网页面板密钥无效（401），请检查自动开服监控里填的 key（网页管理员密码）"
            if not self.auth_warned:
                self.auth_warned = True
                log.error("[自动开服] 网页面板密钥无效（401），请检查自动开服监控里填的 key。")
                self.bridge.log_event("warn", "自动开服监控：网页面板密钥无效（401），请检查 key")
            return None, self.last_error, {"error": self.last_error}
        self.auth_warned = False
        if status != 200:
            log.warning("[自动开服] 查询状态失败：HTTP %s %s", status, (body or "")[:200])
            return None, f"查询状态失败：HTTP {status} {(body or '')[:120]}".strip(), None
        servers = self._parse_json(body)
        if not isinstance(servers, list):
            log.warning("[自动开服] 返回格式异常：%s", (body or "")[:200])
            return None, "面板返回格式异常（/api/servers 不是服务器列表）", None
        return servers, "", None

    async def check_once(self, cfg: Optional[Dict[str, Any]] = None, dry_run: bool = False) -> Dict[str, Any]:
        """检测一轮：按检测方式（panel=网页面板 API / local=本机进程 + 日志）获取各服务器状态，
        对已停止的服务器按冷却规则自动开启。cfg 不为空时用传入的临时设置（面板「立即检测一次」
        可用未保存的地址/密码测试）；dry_run=True 时只检测、不自动开服。"""
        override = cfg is not None
        cfg = cfg if cfg is not None else (self.bridge.config.get("auto_start") or {})
        async with self._lock:
            result: Dict[str, Any] = {"ok": False, "error": "", "started": [], "summary": {}, "source": ""}
            if override and dry_run:
                result["dry_run"] = True
            mode = str(cfg.get("mode") or "local")
            base = str(cfg.get("base_url") or "").strip()
            servers = None
            panel_err = ""
            if mode != "local" and base:
                servers, panel_err, early = await self._fetch_panel_servers(cfg)
                if early is not None:
                    result.update(early)
                    return result
                if panel_err:
                    log.debug("[自动开服] 网页面板不可用：%s", panel_err)
            if servers is None:
                if mode == "panel":
                    self.last_error = panel_err or "没有填写面板地址（base_url）"
                    if panel_err and "401" not in self.last_error:
                        log.warning("[自动开服] %s（%s 秒后重试）", self.last_error,
                                    cfg.get("interval_sec") or 10)
                    result["error"] = self.last_error
                    return result
                await self._check_local(cfg, result, panel_err, dry_run=dry_run)
                return result

            result["source"] = "panel"
            self.last_source = "panel"
            self.last_panel_error = ""
            only = [str(x) for x in (cfg.get("only_names") or [])]
            running: List[str] = []
            stopped: List[str] = []
            other: List[str] = []
            started_names: List[str] = []
            server_infos: List[Dict[str, Any]] = []
            for s in servers:
                if not isinstance(s, dict):
                    continue
                sid = str(s.get("ProfileId") or "")
                name = str(s.get("Name") or sid or "未命名")
                if only and name not in only:
                    continue
                st = str(s.get("Status") or "Unknown")
                st_text = str(s.get("StatusText") or st)
                label = AUTO_START_STATUS_LABEL.get(st, st_text)

                prev = self._last_status.get(sid)
                if prev != st:
                    self._last_status[sid] = st
                    if prev is None:
                        self.bridge.log_event("monitor", f"自动开服监控：发现服务器 [{name}] {label}")
                    else:
                        self.bridge.log_event(
                            "monitor",
                            f"自动开服监控：[{name}] 状态变化 {AUTO_START_STATUS_LABEL.get(prev, prev)} → {label}",
                        )

                if st == "Running":
                    running.append(name)
                elif st == "Stopped":
                    stopped.append(name)
                    if not dry_run and await self._try_start(cfg, sid, name):
                        started_names.append(name)
                else:
                    other.append(f"{name}({st_text})")
                server_infos.append({"name": name, "status": st, "label": label})

            self.last_error = ""
            self.last_servers = server_infos
            self.last_summary = {
                "running": len(running), "stopped": len(stopped), "other": len(other),
                "stopped_names": stopped, "other_names": other,
            }
            self.last_check_at = time.time()
            summary = "[自动开服] 检测完成：运行中 %d | 已停止 %d%s | 其它 %d" % (
                len(running), len(stopped),
                ("（%s）" % "、".join(stopped)) if stopped else "",
                len(other),
            )
            if other:
                summary += " | 启动中/其它：" + "、".join(other)
            log.info(summary)
            result["ok"] = True
            result["started"] = started_names
            result["summary"] = dict(self.last_summary)
            return result

    async def _check_local(self, cfg: Dict[str, Any], result: Dict[str, Any], panel_err: str = "",
                           dry_run: bool = False) -> None:
        """本机检测（默认、互斥）：只按本机开服器（ARK Server Manager）的状态语义，用
        ArkAscendedServer.exe 进程 + 实例日志判断每台服务器是 绿=运行中 / 黄=正在开服或关闭 / 红=没开服（已停止）。
        本方式不联网、不需要购买网页面板；检测到「已停止」时无法替你点开启按钮，只按 notify_group 发 QQ 群停服提醒。
        需要自动开服请改选检测方式「网页面板 API」。"""
        result["source"] = "local"
        self.last_source = "local"
        self.last_panel_error = panel_err or ""
        only = [str(x) for x in (cfg.get("only_names") or [])]
        instances = list_local_instances(self.bridge.config)
        if not instances:
            self.last_error = ("没有找到本机服务器实例：请先在「地图与日志」里填好各实例日志路径，"
                               "或设置服务器实例根目录（servers_root）后点「保存并应用」")
            result["error"] = self.last_error
            return
        running_exes = _enum_ark_server_processes()
        running: List[str] = []
        stopped: List[str] = []
        other: List[str] = []
        started_names: List[str] = []
        server_infos: List[Dict[str, Any]] = []
        for inst in instances:
            if only and not any(n in only for n in (inst.get("aliases") or [inst["name"]])):
                continue
            name = inst["name"]
            st, detail = local_instance_status(inst["dir"], running_exes)
            label = AUTO_START_STATUS_LABEL.get(st, st)
            sid = "local:" + _norm_path_key(inst["dir"])
            prev = self._last_status.get(sid)
            if prev != st:
                self._last_status[sid] = st
                if prev is None:
                    self.bridge.log_event("monitor", f"本机检测：发现服务器 [{name}] {label}")
                else:
                    self.bridge.log_event(
                        "monitor",
                        f"本机检测：[{name}] 状态变化 {AUTO_START_STATUS_LABEL.get(prev, prev)} → {label}",
                    )
            if st == "Running":
                running.append(name)
            elif st == "Stopped":
                stopped.append(name)
                if prev != "Stopped" and not dry_run:
                    # 只在「刚变成已停止」的那一轮发群提醒，避免反复刷屏；
                    # 本机检测不调用任何面板接口、也不会自动开服
                    reason = ("本机检测只监测开服器状态、不会自动开服；请在开服器中手动启动"
                              "（需要自动开服请在面板把检测方式改成「网页面板 API」并自行填写地址与密码）")
                    await self._announce_server_stopped(inst, name, reason)
            else:
                other.append(f"{name}({detail})")
            server_infos.append({
                "name": name, "status": st, "label": label, "detail": detail,
                "profile_id": inst.get("profile_id") or "",
                "dir": inst.get("dir") or "",
            })

        self.last_error = ""
        self.last_servers = server_infos
        self.last_summary = {
            "running": len(running), "stopped": len(stopped), "other": len(other),
            "stopped_names": stopped, "other_names": other,
        }
        self.last_check_at = time.time()
        summary = "[自动开服] 本机检测完成：运行中(绿) %d | 已停止(红) %d%s | 启动/关闭中(黄) %d" % (
            len(running), len(stopped),
            ("（%s）" % "、".join(stopped)) if stopped else "",
            len(other),
        )
        if other:
            summary += " | " + "、".join(other)
        log.info(summary)
        result["ok"] = True
        result["started"] = started_names
        result["summary"] = dict(self.last_summary)

    async def _announce_server_stopped(self, inst: Dict[str, Any], name: str, reason: str) -> None:
        """本机检测发现服务器刚变为「已停止」且没能自动开启时，按需发 QQ 群停服提醒。"""
        cfg = self.bridge.config.get("auto_start") or {}
        if not cfg.get("notify_group", True):
            return
        map_name = inst.get("map_name") or ""
        display = self.bridge.display_map(map_name) if map_name else name
        server_name = inst.get("profile_name") or name
        try:
            text = self.bridge.render("server_stopped", map=display, server=server_name, name=name, reason=reason)
        except Exception:  # noqa: BLE001
            log.exception("渲染停服提醒模板失败")
            return
        self.bridge.log_event("event", text)
        log.info("[自动开服] 停服提醒：%s（%s）", text, reason)
        await self.bridge.send_group(text)

    async def _try_start(self, cfg: Dict[str, Any], sid: str, name: str) -> bool:
        now = time.time()
        last = self._last_start.get(sid, 0.0)
        cooldown = float(cfg.get("start_cooldown_sec") or 0)
        wait = cooldown - (now - last)
        if last and wait > 0:
            log.info("[自动开服] [%s] 刚点击过开启，冷却中（还剩 %.0f 秒），本轮跳过", name, wait)
            return False
        self._last_start[sid] = now
        try:
            status, body = await self._api_request(
                cfg, "/api/server/start?id=" + urllib.parse.quote(sid, safe=""), "POST"
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            msg = f"点击开启失败：{exc}"
            log.warning("[自动开服] [%s] %s", name, msg)
            self.bridge.log_event("warn", f"自动开服监控：[{name}] {msg}")
            self.last_action = {
                "time": int(now), "time_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                "name": name, "ok": False, "message": msg,
            }
            return False
        data = self._parse_json(body)
        ok = status == 200 and isinstance(data, dict) and bool(data.get("ok"))
        if ok:
            msg = "发现已停止，已自动点击「开启服务器」→ 成功"
            log.info("[自动开服] [%s] %s", name, msg)
            self.bridge.log_event("monitor", f"自动开服监控：[{name}] {msg}")
        else:
            err = str(data.get("error") or "") if isinstance(data, dict) else ""
            msg = f"点击「开启服务器」失败（HTTP {status} {err}）".strip()
            log.warning("[自动开服] [%s] %s %s", name, msg, (body or "")[:150])
            self.bridge.log_event("warn", f"自动开服监控：[{name}] {msg}")
        self.last_action = {
            "time": int(now), "time_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "name": name, "ok": ok, "message": msg,
        }
        return ok

    def status(self) -> Dict[str, Any]:
        cfg = self.bridge.config.get("auto_start") or {}
        task_alive = bool(self._task is not None and not self._task.done())
        mode = str(cfg.get("mode") or "local")
        return {
            "enabled": bool(cfg.get("enabled")),
            "running": task_alive and bool(cfg.get("enabled")),
            "mode": mode,
            "mode_label": AUTO_START_MODE_LABEL.get(mode, mode),
            "source": self.last_source,
            "panel_note": self.last_panel_error,
            "notify_group": bool(cfg.get("notify_group", True)),
            "base_url": str(cfg.get("base_url") or ""),
            "key_set": bool(str(cfg.get("key") or "")),
            "interval_sec": int(cfg.get("interval_sec") or 10),
            "start_cooldown_sec": int(cfg.get("start_cooldown_sec") or 0),
            "only_names": list(cfg.get("only_names") or []),
            "last_check_at": self.last_check_at or None,
            "last_check_text": (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.last_check_at))
                                if self.last_check_at else ""),
            "last_error": self.last_error,
            "summary": self.last_summary,
            "servers": self.last_servers,
            "last_action": self.last_action,
        }


# ---------------------------------------------------------------------------
#  日志监听
# ---------------------------------------------------------------------------

def _open_shared_read(path: Path):
    """只读打开日志文件；Windows 下额外允许其它进程改名/删除（FILE_SHARE_DELETE），
    避免本程序监听日志时挡住 ARK 开服时把 ShooterGame.log 备份改名。"""
    if os.name != "nt":
        return open(path, "rb")
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        GENERIC_READ = 0x80000000
        SHARE_ALL = 0x1 | 0x2 | 0x4
        OPEN_EXISTING = 3
        FILE_ATTRIBUTE_NORMAL = 0x80
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = k32.CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        handle = create(str(path), GENERIC_READ, SHARE_ALL, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle == invalid:
            raise OSError(ctypes.get_last_error(), "无法打开日志文件", str(path))
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            return os.fdopen(fd, "rb")
        except Exception:
            os.close(fd)
            raise
    except OSError:
        raise
    except Exception:  # noqa: BLE001
        return open(path, "rb")


class LogTailer:
    def __init__(self, bridge: "Bridge", entry: Dict[str, Any]):
        self.bridge = bridge
        self.name: str = entry["name"]
        self.path = Path(entry["log"]) if entry.get("log") else None
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"tailer-{self.name}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _run(self) -> None:
        f = None
        partial = b""
        announced = False
        # 启动时日志文件还不存在 -> 等它出现后从头读（服务器刚开服时不能从末尾开始，否则错过启动日志）；
        # 读取过程中文件被重命名备份 / 删除重建（服务器重启常见）-> 重新打开新文件后也从头读。
        waited_for_file = False
        reopen_from_start = False
        try:
            while True:
                if self.path is None:
                    await asyncio.sleep(2)
                    continue
                if f is None:
                    try:
                        f = _open_shared_read(self.path)
                    except OSError:
                        waited_for_file = True
                        await asyncio.sleep(2)
                        continue
                    if (self.bridge.config["features"].get("tail_from_end", True)
                            and not waited_for_file and not reopen_from_start):
                        f.seek(0, os.SEEK_END)
                    partial = b""
                    announced = False
                    reopen_from_start = False

                try:
                    st = os.stat(self.path)
                    fst = os.fstat(f.fileno())
                except OSError:
                    f.close()
                    f = None
                    reopen_from_start = True
                    await asyncio.sleep(1)
                    continue

                # 路径指向的文件和当前打开的句柄不是同一个文件（被改名备份 / 删除重建）：
                # 关掉旧句柄，重新打开新文件从头读，避免一直读旧备份或漏掉新日志。
                if st.st_ino and (st.st_dev, st.st_ino) != (fst.st_dev, fst.st_ino):
                    f.close()
                    f = None
                    reopen_from_start = True
                    await asyncio.sleep(0.2)
                    continue

                size = st.st_size
                if size < f.tell():
                    # 日志被清空 / 截断
                    f.seek(0)
                    partial = b""

                if not announced:
                    announced = True
                    self.bridge.log_event("log", f"正在监听日志: {self.name} ({self.path})")

                data = f.read()
                if data:
                    buf = partial + data
                    lines = buf.split(b"\n")
                    partial = lines.pop()
                    if len(lines) > 5000:
                        lines = lines[-5000:]
                    for raw in lines:
                        line = raw.decode("utf-8", "replace").rstrip("\r")
                        if line:
                            await self.bridge.on_log_line(self.name, line)
                await asyncio.sleep(0.4)
        except asyncio.CancelledError:
            raise
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:  # noqa: BLE001
                    pass


# ---------------------------------------------------------------------------
#  核心桥接
# ---------------------------------------------------------------------------

FEATURE_OF_KIND = {
    "join": "join_leave",
    "leave": "join_leave",
    "tame": "tame",
    "player_death": "player_death",
    "dino_killed": "dino_killed",
    "freeze": "freeze",
}

# 各事件里需要按“生物名称语言”转换的字段（其余字段如玩家名、部落名保持原样）
DINO_NAME_FIELDS = {
    "tame": ("dino",),
    "player_death": ("killer",),
    "dino_killed": ("dino", "killer", "species"),
    "freeze": ("dino", "species"),
}


# ---------------------------------------------------------------------------
#  RCON（Source RCON 协议，用于定时清龙 / 存档 / 踢人）
# ---------------------------------------------------------------------------

class RconError(RuntimeError):
    pass


def _rcon_packet(pkt_id: int, pkt_type: int, body: str) -> bytes:
    data = body.encode("utf-8") + b"\x00\x00"
    return struct.pack("<iii", 4 + 4 + len(data), pkt_id, pkt_type) + data


async def _rcon_read_packet(reader: asyncio.StreamReader, timeout: float) -> Tuple[int, int, str]:
    raw_size = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
    (size,) = struct.unpack("<i", raw_size)
    if size < 10 or size > 4 * 1024 * 1024:
        raise RconError(f"RCON 响应长度异常: {size}")
    payload = await asyncio.wait_for(reader.readexactly(size), timeout=timeout)
    pkt_id, pkt_type = struct.unpack("<ii", payload[:8])
    body = payload[8:-2].decode("utf-8", "replace")
    return pkt_id, pkt_type, body


# 群指令「@机器人 人数」等查询在线人数的关键词（统一小写后精确匹配，避免误伤日常聊天与其它指令）
SERVER_PLAYERS_KEYWORDS = frozenset({
    "服务器人数", "人数", "查询人数", "在线人数", "服务器数量",
    "服务器在线人数", "在线人数查询", "人数查询", "查人数", "查在线", "查在线人数",
    "全服人数", "全服在线", "全服在线人数", "总人数", "服务器总人数",
    "当前人数", "现在人数", "当前在线", "当前在线人数", "现在在线", "现在在线人数",
    "多少人在线", "多少人", "在线人口", "人口", "在线玩家", "在线玩家数",
    "玩家数量", "玩家数", "服务器在线", "在线多少人", "还有多少人",
})


def parse_listplayers_count(text: str) -> int:
    """解析 RCON ListPlayers 回包人数：优先数 `0. 名字...` 编号行，兼容 `N players` 摘要与空回包。"""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        return 0
    numbered = [ln for ln in lines if re.match(r"^\d+\s*[.、:)]\s*\S+", ln)]
    if numbered:
        return len(numbered)
    m = re.search(r"\b(\d+)\s+players?\b", "\n".join(lines), re.I)
    if m:
        return int(m.group(1))
    if any("no players" in ln.lower() for ln in lines):
        return 0
    return len(lines)


async def rcon_command(host: str, port: int, password: str, command: str, timeout: float = 4.0) -> str:
    """连接 Source RCON 执行一条命令并返回响应文本；失败抛出 RconError。"""
    host = str(host or "127.0.0.1").strip() or "127.0.0.1"
    if not port:
        raise RconError("没有配置 RCON 端口")
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, int(port)), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise RconError(f"连接 RCON {host}:{port} 超时（服务器没开或 RCON 端口未监听）") from exc
    except OSError as exc:
        raise RconError(f"连接 RCON {host}:{port} 失败（{exc}）") from exc
    try:
        # 1) 认证
        writer.write(_rcon_packet(1, 3, str(password or "")))
        await writer.drain()
        authed = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                pid, _ptype, _body = await _rcon_read_packet(reader, max(0.2, deadline - time.monotonic()))
            except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                break
            if pid == -1:
                raise RconError("RCON 密码错误")
            if pid == 1:
                authed = True
                break
        if not authed:
            raise RconError("RCON 认证失败（密码不对或服务器未开启 RCON）")
        # 2) 执行命令
        writer.write(_rcon_packet(2, 2, command))
        await writer.drain()
        parts: List[str] = []
        deadline = time.monotonic() + timeout
        try:
            pid, _pkt_type, body = await _rcon_read_packet(reader, max(0.2, deadline - time.monotonic()))
            if body.strip():
                parts.append(body.strip())
            # 有些服务端分多包回复：再等一小会儿，没有更多就结束
            while time.monotonic() < deadline:
                try:
                    _pid, _pkt_type, body = await _rcon_read_packet(reader, 0.35)
                except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                    break
                if body.strip():
                    parts.append(body.strip())
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass
        return "\n".join(parts)
    finally:
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
        except Exception:  # noqa: BLE001
            pass


def _read_text_any(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except Exception:  # noqa: BLE001
            continue
    return data.decode("utf-8", "replace")


def parse_ini_kv(path: Path) -> Dict[str, str]:
    """简单读取 INI（不区分 section，键统一小写；取最后一次出现的值）。"""
    out: Dict[str, str] = {}
    try:
        text = _read_text_any(path)
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#", "[")):
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip().lower()] = v.strip().strip('"')
    return out


def find_instance_dir(entry: Dict[str, Any], servers_root: str = "") -> Optional[Path]:
    """根据地图配置的日志路径或实例根目录，找到服务器实例文件夹（含 ShooterGame 的那层）。"""
    log = str(entry.get("log") or "").strip()
    if log:
        p = Path(log)
        parts = p.parts
        for i, part in enumerate(parts):
            if part.lower() == "shootergame" and i > 0:
                return Path(*parts[:i])
        for parent in [p.parent] + list(p.parents):
            try:
                if (parent / "ShooterGame").is_dir():
                    return parent
            except OSError:
                pass
    name = str(entry.get("name") or "").strip()
    if servers_root and name:
        cand = Path(servers_root) / name
        if cand.is_dir():
            return cand
    return None


def resolve_map_log(entry: Dict[str, Any], servers_root: str = "") -> str:
    """地图的日志路径：优先用面板里填的 log；留空时按 servers_root\\<地图标识> 自动推导
    ShooterGame\\Saved\\Logs\\ShooterGame.log，这样只需填好实例根目录即可自动监听开服提醒与事件。"""
    raw = str(entry.get("log") or "").strip()
    if raw:
        return raw
    name = str(entry.get("name") or "").strip()
    if not name or not servers_root:
        return ""
    inst = find_instance_dir(entry, servers_root)
    if inst is not None and (inst / "ShooterGame").is_dir():
        return str(inst / "ShooterGame" / "Saved" / "Logs" / "ShooterGame.log")
    return ""


def resolve_map_rcon(entry: Dict[str, Any], servers_root: str = "") -> Dict[str, Any]:
    """读取某张地图的 RCON 配置（面板手填优先，否则自动读取 GameUserSettings.ini）。"""
    host = str(entry.get("rcon_host") or "127.0.0.1").strip() or "127.0.0.1"
    manual_port = int(entry.get("rcon_port") or 0)
    manual_pwd = str(entry.get("rcon_password") or "")
    info: Dict[str, Any] = {
        "host": host, "port": manual_port, "password": manual_pwd,
        "ready": False, "source": "manual" if (manual_port and manual_pwd) else "",
        "message": "", "ini": "",
    }
    if manual_port > 0 and manual_pwd:
        info["ready"] = True
        info["message"] = f"使用手动配置的 RCON 端口 {manual_port}"
        return info

    inst = find_instance_dir(entry, servers_root)
    ini_candidates = []
    if inst is not None:
        ini_candidates = [
            inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer" / "GameUserSettings.ini",
            inst / "ShooterGame" / "Saved" / "Config" / "Windows" / "GameUserSettings.ini",
        ]
    ini_path = next((p for p in ini_candidates if p.is_file()), None)
    if ini_path is None:
        if manual_port or manual_pwd:
            info["port"] = manual_port
            info["message"] = "手填的 RCON 端口/密码不完整，且没找到 GameUserSettings.ini"
        else:
            info["message"] = "没找到地图实例的 GameUserSettings.ini（可在面板填 RCON 端口和密码）"
        return info
    info["ini"] = str(ini_path)
    kv = parse_ini_kv(ini_path)
    ini_port = 0
    try:
        ini_port = int(re.sub(r"[^0-9]", "", kv.get("rconport", "")) or "0")
    except ValueError:
        ini_port = 0
    ini_pwd = kv.get("serveradminpassword", "")
    enabled_raw = kv.get("rconenabled", "").strip().lower()
    port = manual_port if manual_port > 0 else ini_port
    pwd = manual_pwd if manual_pwd else ini_pwd
    info["port"] = port
    info["password"] = pwd
    info["source"] = "manual+auto" if (manual_port or manual_pwd) else "auto"
    if not port:
        info["message"] = "GameUserSettings.ini 里没有 RCONPort（请在服务器配置中开启 RCON）"
        return info
    if enabled_raw in ("false", "0", "no"):
        info["message"] = f"读取到端口 {port}，但 GameUserSettings.ini 里 RCONEnabled=False（未启用）"
        return info
    if not pwd:
        info["message"] = f"读取到端口 {port}，但没有 ServerAdminPassword（RCON 密码）"
        return info
    info["ready"] = True
    info["message"] = f"已从 GameUserSettings.ini 读取（端口 {port}）"
    return info


def rcon_public(summary: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ready": bool(summary.get("ready")),
        "source": str(summary.get("source") or ""),
        "port": int(summary.get("port") or 0),
        "host": str(summary.get("host") or "127.0.0.1"),
        "message": str(summary.get("message") or ""),
        "ini": str(summary.get("ini") or ""),
    }


# ---------------------------------------------------------------------------
#  玩家角色档案 / QQ 绑定（/bdqq、群里「我的信息」「下线」）
# ---------------------------------------------------------------------------

class PlayerStore:
    def __init__(self, path: Path):
        self.path = path
        self.profiles: Dict[str, Dict[str, Any]] = {}
        self.bindings: Dict[str, Dict[str, Any]] = {}
        self._last_save = 0.0
        self._dirty = False
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            log.warning("读取玩家绑定数据失败 %s: %s", self.path, exc)
            return
        if not isinstance(raw, dict):
            return
        profiles = raw.get("profiles")
        bindings = raw.get("bindings")
        if isinstance(profiles, dict):
            self.profiles = {str(k): dict(v) for k, v in profiles.items() if isinstance(v, dict)}
        if isinstance(bindings, dict):
            self.bindings = {str(k): dict(v) for k, v in bindings.items() if isinstance(v, dict)}

    def save(self, force: bool = True) -> None:
        now = time.time()
        if not force and not self._dirty:
            return
        if not force and now - self._last_save < 5.0:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps({"profiles": self.profiles, "bindings": self.bindings},
                                      ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            self._last_save = now
            self._dirty = False
        except OSError as exc:
            log.warning("保存玩家绑定数据失败 %s: %s", self.path, exc)

    def touch(self) -> None:
        self._dirty = True
        self.save(force=False)

    def ensure_profile(self, eos: str) -> Dict[str, Any]:
        eos = str(eos or "").strip()
        p = self.profiles.get(eos)
        if p is None:
            p = {
                "eos": eos, "name": "", "map": "", "level": 0, "tribe": "",
                "player_id": "", "tribe_id": 0, "online_seconds": 0.0,
                "first_seen": int(time.time()), "last_online": 0, "last_seen": 0,
            }
            self.profiles[eos] = p
        return p

    def update_profile(self, eos: str, save: bool = True, **fields: Any) -> Dict[str, Any]:
        p = self.ensure_profile(eos)
        for k, v in fields.items():
            if v is None:
                continue
            if k == "level":
                try:
                    iv = int(v)
                except (TypeError, ValueError):
                    continue
                if iv > 0:
                    p["level"] = iv
            elif k == "tribe_id":
                try:
                    iv = int(v)
                except (TypeError, ValueError):
                    continue
                if iv > 0:
                    p["tribe_id"] = iv
            elif k in ("name", "map", "tribe", "player_id"):
                sv = str(v).strip()
                if sv:
                    p[k] = sv
        p["last_seen"] = int(time.time())
        self._dirty = True
        if save:
            self.save(force=True)
        else:
            self.touch()
        return p

    def add_online_seconds(self, eos: str, seconds: float) -> None:
        if seconds <= 0:
            return
        p = self.ensure_profile(eos)
        p["online_seconds"] = float(p.get("online_seconds") or 0.0) + min(float(seconds), 86400.0 * 7)
        self._dirty = True

    def bind(self, qq: str, eos: str, method: str = "游戏内绑定") -> Dict[str, Any]:
        qq = str(qq).strip()
        eos = str(eos).strip()
        now = int(time.time())
        # 一个角色只保留一个 QQ 绑定；一个 QQ 只绑定一个角色
        for k in [k for k, v in self.bindings.items() if str(v.get("eos") or "") == eos]:
            self.bindings.pop(k, None)
        rec = {"qq": qq, "eos": eos, "bound_at": now, "method": method}
        self.bindings[qq] = rec
        self.save(force=True)
        return rec

    def unbind_eos(self, eos: str) -> int:
        removed = [k for k, v in self.bindings.items() if str(v.get("eos") or "") == str(eos)]
        for k in removed:
            self.bindings.pop(k, None)
        if removed:
            self.save(force=True)
        return len(removed)

    def by_qq(self, qq: Any) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
        rec = self.bindings.get(str(qq or "").strip())
        if not rec:
            return None
        p = self.ensure_profile(str(rec.get("eos") or ""))
        return rec, p

    @staticmethod
    def fmt_time(ts: Any) -> str:
        try:
            t = float(ts or 0)
        except (TypeError, ValueError):
            return "—"
        if t <= 0:
            return "—"
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


# ---------------------------------------------------------------------------
#  定时任务：清理野生龙 / 存档 + 游戏内倒计时公告
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
#  存档文件备份（只复制 .ark；自动删除仅限本程序在 CrossChatAutoSaves 里创建的备份）
# ---------------------------------------------------------------------------

SAVE_BACKUP_SUBDIR = "CrossChatAutoSaves"
# 本程序自动备份的文件名：CrossChat_<原名>[_序号]_YYYYMMDD-HHMMSS.ark
RE_SAVE_BACKUP_NAME = re.compile(r"^CrossChat_(?P<stem>.+)_(?P<stamp>\d{8}-\d{6})\.ark$")
# 游戏（ARK）自己轮转生成的历史备份快照（不是当前存档）：
#   <存档名>_DD.MM.YYYY_HH.MM.SS.ark 或 <存档名>_YYYYMMDD-HHMMSS.ark
# 例：Aberration_WP_26.12.2026_06.46.01.ark、TheIsland_WP_20261228-123456.ark
# 备份时这些一律跳过，只复制当前主存档（如 Aberration_WP.ark）一份，避免点一次「立即存档」复制出几十个历史存档。
RE_ARK_WORLD_SNAPSHOT = re.compile(r"^(?P<base>.+)_(?:\d{2}\.\d{2}\.\d{4}_\d{2}\.\d{2}\.\d{2}|\d{8}-\d{6})$")


def pick_folder_dialog(initial: str = "", title: str = "选择文件夹") -> str:
    """在运行本程序的 Windows 电脑上弹出系统「选择文件夹」对话框。

    返回用户选中的文件夹绝对路径；点取消返回 ""。由后端弹框（浏览器拿不到完整本地路径），
    通过 Windows 自带的 PowerShell + System.Windows.Forms.FolderBrowserDialog 实现，
    不依赖 tkinter（打包后的 exe 不需要额外带 Tcl/Tk）。
    """
    if os.name != "nt":
        raise RuntimeError("当前系统不支持图形「选择文件夹」对话框，请手动填写路径")
    init_b64 = base64.b64encode(str(initial or "").strip().encode("utf-8")).decode("ascii")
    title_b64 = base64.b64encode(str(title or "选择文件夹").encode("utf-8")).decode("ascii")
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "Add-Type -AssemblyName System.Windows.Forms\n"
        f"$title = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{title_b64}'))\n"
        f"$init = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{init_b64}'))\n"
        "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog\n"
        "$dlg.Description = $title\n"
        "$dlg.ShowNewFolderButton = $true\n"
        "if ($init -and (Test-Path -LiteralPath $init -PathType Container)) { $dlg.SelectedPath = $init }\n"
        "$owner = New-Object System.Windows.Forms.Form\n"
        "$owner.TopMost = $true\n"
        "$owner.StartPosition = 'CenterScreen'\n"
        "$owner.WindowState = 'Minimized'\n"
        "$owner.ShowInTaskbar = $false\n"
        "$r = $dlg.ShowDialog($owner)\n"
        "$owner.Dispose()\n"
        "if ($r -eq [System.Windows.Forms.DialogResult]::OK -and $dlg.SelectedPath) {\n"
        "  [Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($dlg.SelectedPath)))\n"
        "}\n"
    )
    enc = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW, timeout=900, check=False,
    )
    out = (proc.stdout or b"").decode("ascii", "ignore").strip()
    if proc.returncode != 0 and not out:
        err = (proc.stderr or b"").decode("utf-8", "ignore").strip() or f"退出码 {proc.returncode}"
        raise RuntimeError(f"打开「选择文件夹」对话框失败：{err[:200]}")
    if not out:
        return ""
    try:
        return base64.b64decode(out).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


def _safe_filename_part(text: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(text or "").strip())
    s = s.strip("._")
    return s or "map"


def cleanup_old_save_backups(backup_root: Path, keep_days: float, now: Optional[float] = None) -> List[str]:
    """删除本程序自动备份的过期文件，返回被删路径列表。

    安全约束（只删自己的）：
      - 只在 <备份目录>/CrossChatAutoSaves/<地图>/ 这两层之内找；
      - 只删文件名完全匹配 CrossChat_<...>_YYYYMMDD-HHMMSS.ark 的本程序自动备份（时间取自文件名，本地时间）；
      - 不符合命名规则的文件（游戏自身存档、开服器的 *.arkrbf、其它软件的备份、手动放进去的文件）一律不动；
      - 只删文件，不删目录；只看创建时文件名，不改/不读其它内容。
    """
    now_ts = time.time() if now is None else now
    cutoff = now_ts - max(0.0, float(keep_days)) * 86400.0
    removed: List[str] = []
    if not backup_root.is_dir():
        return removed
    try:
        map_dirs = [d for d in backup_root.iterdir() if d.is_dir()]
    except OSError:
        return removed
    for map_dir in map_dirs:
        try:
            files = list(map_dir.iterdir())
        except OSError:
            continue
        for f in files:
            try:
                if not f.is_file() or not f.name.startswith("CrossChat_"):
                    continue
                m = RE_SAVE_BACKUP_NAME.match(f.name)
                if not m:
                    continue
                ts = dt.datetime.strptime(m.group("stamp"), "%Y%m%d-%H%M%S").timestamp()
                if ts >= cutoff:
                    continue
                f.unlink()
                removed.append(str(f))
            except (OSError, ValueError, OverflowError):
                continue
    return removed


WAKE_TASK_NAME = "CrossChatWakeTimer"
# 电源选项里「睡眠 → 允许唤醒定时器」的固定 GUID（SUB_SLEEP / RTCWAKE）
_POWER_SUB_SLEEP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
_POWER_WAKE_TIMERS = "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d"


def _run_wake_hold(seconds: int) -> int:
    """--wake-hold 专用极简模式：被 Windows 任务计划程序唤醒后调用，只把系统保持清醒一小段时间，
    让常驻的 CrossChat 完成到点的清野 / 存档，然后退出，系统随后照常回到睡眠。"""
    hold = max(1, min(int(seconds or 0), 900))
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            k32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
            k32.SetThreadExecutionState.restype = ctypes.c_uint32
            k32.SetThreadExecutionState(0x80000000 | 0x00000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
            try:
                time.sleep(hold)
            finally:
                k32.SetThreadExecutionState(0x80000000)  # ES_CONTINUOUS：释放
            return 0
        except Exception:  # noqa: BLE001
            pass
    time.sleep(min(hold, 5))
    return 0


def _wake_launch_command() -> Tuple[str, str]:
    """返回任务计划里唤醒时执行的命令与参数（打包后直接是 CrossChat.exe；源码运行是 python bot.py）。"""
    if FROZEN:
        return sys.executable, "--wake-hold 120"
    return sys.executable, f'"{Path(__file__).resolve()}" --wake-hold 120'


def build_wake_task_xml(command: str, arguments: str, daily_times: Optional[List[str]] = None,
                        interval_minutes: Optional[int] = None, now_ts: Optional[float] = None) -> str:
    """生成 Windows 任务计划程序 XML：触发时 WakeToRun=true（唤醒睡眠中的电脑）并运行 --wake-hold。"""
    from xml.sax.saxutils import escape as _xe

    now = dt.datetime.fromtimestamp(now_ts if now_ts is not None else time.time())
    user = ((os.environ.get("USERDOMAIN", "") or "") + "\\" + (os.environ.get("USERNAME", "") or "")).strip("\\")
    if not user:
        user = os.environ.get("USERNAME", "") or "SYSTEM"
    triggers: List[str] = []
    if interval_minutes:
        step = max(1, min(10080, int(interval_minutes)))
        start = now + dt.timedelta(minutes=step)
        triggers.append(
            "    <TimeTrigger>\n"
            f"      <StartBoundary>{start.strftime('%Y-%m-%dT%H:%M:%S')}</StartBoundary>\n"
            "      <Enabled>true</Enabled>\n"
            "      <Repetition>\n"
            f"        <Interval>PT{step}M</Interval>\n"
            "        <StopAtDurationEnd>false</StopAtDurationEnd>\n"
            "      </Repetition>\n"
            "    </TimeTrigger>"
        )
    else:
        seen = set()
        for t in (daily_times or []):
            try:
                h, m = (int(x) for x in str(t).split(":")[:2])
                if not (0 <= h <= 23 and 0 <= m <= 59) or (h, m) in seen:
                    continue
                seen.add((h, m))
            except (TypeError, ValueError):
                continue
            start = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if start <= now:
                start += dt.timedelta(days=1)
            triggers.append(
                "    <CalendarTrigger>\n"
                f"      <StartBoundary>{start.strftime('%Y-%m-%dT%H:%M:%S')}</StartBoundary>\n"
                "      <Enabled>true</Enabled>\n"
                "      <ScheduleByDay>\n"
                "        <DaysInterval>1</DaysInterval>\n"
                "      </ScheduleByDay>\n"
                "    </CalendarTrigger>"
            )
    if not triggers:
        raise ValueError("没有可用的唤醒触发时间（请检查每日时刻 / 间隔分钟数）")
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <RegistrationInfo>\n"
        "    <Author>CrossChat</Author>\n"
        "    <Description>CrossChat 定时清野/存档：到点自动唤醒电脑执行任务（由程序自动维护，请勿手动修改）</Description>\n"
        "  </RegistrationInfo>\n"
        "  <Triggers>\n"
        + "\n".join(triggers) + "\n"
        "  </Triggers>\n"
        "  <Principals>\n"
        '    <Principal id="Author">\n'
        f"      <UserId>{_xe(user)}</UserId>\n"
        "      <LogonType>InteractiveToken</LogonType>\n"
        "      <RunLevel>LeastPrivilege</RunLevel>\n"
        "    </Principal>\n"
        "  </Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>false</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <IdleSettings>\n"
        "      <StopOnIdleEnd>false</StopOnIdleEnd>\n"
        "      <RestartOnIdle>false</RestartOnIdle>\n"
        "    </IdleSettings>\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>false</Hidden>\n"
        "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n"
        "    <DisallowStartOnRemoteAppSession>false</DisallowStartOnRemoteAppSession>\n"
        "    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>\n"
        "    <WakeToRun>true</WakeToRun>\n"
        "    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>\n"
        "    <Priority>7</Priority>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{_xe(command)}</Command>\n"
        f"      <Arguments>{_xe(arguments)}</Arguments>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )
    return xml


class WakeTaskManager:
    """通过 Windows 任务计划程序维护「到点自动唤醒电脑」任务（WakeToRun）。

    启用定时任务（清野/存档任一）且 tasks.wake_computer=true 时：生成任务 XML 并注册为当前用户任务
    CrossChatWakeTimer（每日各时刻、或间隔模式按间隔重复），任务带 WakeToRun=true：
    到点由 Windows 唤醒睡眠/休眠中的电脑并执行 `CrossChat.exe --wake-hold 120`（把系统保持清醒约 2 分钟），
    常驻的 CrossChat 调度循环在唤醒后 1 秒内检测到到点并执行清野/存档；随后该小进程退出，电脑可照常继续睡眠。
    关闭定时任务 / 关闭 wake_computer / 程序正常退出时删除该任务，不留孤儿唤醒。
    不需要管理员权限（当前用户任务、LeastPrivilege）。非 Windows 平台为空操作。
    """

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        import threading

        self._lock = threading.Lock()
        self.registered = False
        self.last_ok = False
        self.last_message = "尚未同步唤醒任务"
        self.last_action = ""
        self.last_time = 0.0
        self.triggers_desc = ""
        self.wake_timers_ac: Optional[int] = None

    @staticmethod
    def _run(cmd: List[str], timeout: float = 25.0) -> Tuple[int, str]:
        try:
            cp = subprocess.run(cmd, capture_output=True, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as exc:  # noqa: BLE001
            return -1, str(exc)
        raw = (cp.stdout or b"") + b"\n" + (cp.stderr or b"")
        try:
            text = raw.decode("mbcs", "replace")
        except Exception:  # noqa: BLE001
            text = raw.decode("utf-8", "replace")
        return int(cp.returncode or 0), text.strip()

    def _query_wake_timers_ac(self) -> Optional[int]:
        """读取当前电源计划的「允许唤醒定时器（交流电源）」索引：0=禁用 1=启用 2=仅重要唤醒计时器；读不到返回 None。"""
        rc, out = self._run(["powercfg", "/q", "SCHEME_CURRENT", _POWER_SUB_SLEEP, _POWER_WAKE_TIMERS], timeout=10.0)
        if rc != 0 or not out:
            return None
        for line in out.splitlines():
            low = line.lower()
            if "0x" not in low:
                continue
            if "交流" in line or " ac " in f" {low} " or "a.c." in low:
                m = re.search(r"0x([0-9a-f]+)", low)
                if m:
                    try:
                        return int(m.group(1), 16)
                    except ValueError:
                        return None
        return None

    def sync(self) -> Dict[str, Any]:
        """按当前配置创建 / 删除唤醒任务（阻塞调用，请放到线程里执行）。"""
        with self._lock:
            if os.name != "nt":
                self.registered = False
                self.last_ok = False
                self.last_message = "仅 Windows 支持到点自动唤醒电脑"
                return self.status()
            if os.environ.get("CROSSCHAT_DISABLE_WAKE_TASK") == "1":
                # 自动化测试 / 调试时禁止改动真实系统的计划任务
                self.registered = False
                self.last_ok = True
                self.last_message = "已跳过唤醒任务（CROSSCHAT_DISABLE_WAKE_TASK=1）"
                return self.status()
            tk = self.bridge.config.get("tasks") or {}
            want = bool(tk.get("wake_computer", True)) and bool(tk.get("wipe_enabled") or tk.get("save_enabled"))
            self.wake_timers_ac = self._query_wake_timers_ac()
            self.last_time = time.time()
            if not want:
                rc, _out = self._run(["schtasks", "/Delete", "/TN", WAKE_TASK_NAME, "/F"])
                self.registered = False
                self.last_ok = True
                self.last_action = "deleted" if rc == 0 else "none"
                self.last_message = "未注册唤醒任务（未启用定时任务，或关闭了「到点自动唤醒电脑」）"
                self.triggers_desc = ""
                return self.status()
            try:
                cmd, args = _wake_launch_command()
                mode = str(tk.get("mode") or "daily")
                if mode == "interval":
                    interval = max(1, int(tk.get("interval_minutes") or 60))
                    xml = build_wake_task_xml(cmd, args, interval_minutes=interval)
                    desc = f"每 {interval} 分钟"
                else:
                    times = list(tk.get("daily_times") or ["04:00"])
                    xml = build_wake_task_xml(cmd, args, daily_times=times)
                    desc = "每日 " + "、".join(str(x) for x in times)
            except Exception as exc:  # noqa: BLE001
                self.registered = False
                self.last_ok = False
                self.last_message = f"生成唤醒任务失败：{exc}"
                log.warning("[自动唤醒] %s", self.last_message)
                return self.status()
            xml_path = self.bridge.config_path.parent / "_wake_task.xml"
            try:
                xml_path.write_bytes(xml.encode("utf-16"))
            except OSError as exc:
                self.registered = False
                self.last_ok = False
                self.last_message = f"写入唤醒任务文件失败：{exc}"
                log.warning("[自动唤醒] %s", self.last_message)
                return self.status()
            rc, out = self._run(["schtasks", "/Create", "/TN", WAKE_TASK_NAME, "/XML", str(xml_path), "/F"])
            if rc == 0:
                self.registered = True
                self.last_ok = True
                self.last_action = "created"
                self.triggers_desc = desc
                self.last_message = f"已注册 Windows 唤醒任务：{desc} 自动唤醒电脑（任务计划程序 → {WAKE_TASK_NAME}）"
                log.info("[自动唤醒] %s", self.last_message)
            else:
                self.registered = False
                self.last_ok = False
                self.last_action = "failed"
                self.last_message = (
                    f"注册 Windows 唤醒任务失败：{(out or '').replace(chr(10), ' ')[:220]}"
                    f"（可右键以管理员身份运行 cmd 手动导入：schtasks /Create /TN {WAKE_TASK_NAME} /XML \"{xml_path}\" /F）"
                )
                log.warning("[自动唤醒] %s", self.last_message)
            return self.status()

    def remove(self) -> None:
        """程序正常退出时移除唤醒任务，避免没人执行任务却把电脑叫醒。"""
        if os.name != "nt":
            return
        if os.environ.get("CROSSCHAT_DISABLE_WAKE_TASK") == "1":
            return
        try:
            with self._lock:
                self._run(["schtasks", "/Delete", "/TN", WAKE_TASK_NAME, "/F"], timeout=15.0)
                self.registered = False
                self.last_ok = True
                self.last_action = "deleted"
                self.last_message = "程序已退出：已移除 Windows 唤醒任务"
                self.last_time = time.time()
        except Exception:  # noqa: BLE001
            pass

    def status(self) -> Dict[str, Any]:
        return {
            "supported": os.name == "nt",
            "registered": bool(self.registered),
            "ok": bool(self.last_ok),
            "message": self.last_message,
            "action": self.last_action,
            "triggers": self.triggers_desc,
            "task_name": WAKE_TASK_NAME,
            "wake_timers_ac": self.wake_timers_ac,
            "wake_timers_disabled": self.wake_timers_ac == 0,
            "time_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.last_time)) if self.last_time else "",
        }


class SleepBlocker:
    """阻止 Windows「空闲自动睡眠」（SetThreadExecutionState 的 ES_SYSTEM_REQUIRED）。

    为什么需要：电脑一睡眠，进程里所有 asyncio 定时循环（定时清野 / 定时存档 / 更新检测等）都会暂停；
    在服务器上 24 小时挂机时应当保持系统清醒，任务才会准点执行。
    注意：
      - 只阻止「无人操作一段时间后系统自动睡眠」，不会阻止用户手动睡眠 / 合盖策略 / 关屏；
      - 该状态按线程生效，所以在一个常驻后台线程里设置并保持；
      - 非 Windows 平台只是空操作。
    """

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    def __init__(self, enabled_getter):
        self._enabled_getter = enabled_getter
        self._thread: Optional[Any] = None
        self._stop = None
        self._wake_evt = None
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        import threading

        self._stop = threading.Event()
        self._wake_evt = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sleep-blocker", daemon=True)
        self._thread.start()

    def poke(self) -> None:
        """配置变更后立即让后台线程按新开关重设一次。"""
        evt = self._wake_evt
        if evt is not None:
            evt.set()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        self.poke()
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=2.0)
        self._thread = None
        self._active = False

    def _run(self) -> None:
        k32 = None
        if os.name == "nt":
            try:
                import ctypes

                k32 = ctypes.windll.kernel32
                k32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
                k32.SetThreadExecutionState.restype = ctypes.c_uint32
            except Exception:  # noqa: BLE001
                k32 = None
        last_want: Optional[bool] = None
        while self._stop is not None and not self._stop.is_set():
            try:
                want = bool(self._enabled_getter()) if k32 is not None else False
            except Exception:  # noqa: BLE001
                want = False
            if want:
                # 周期重设一次，防止某些电源策略/驱动把状态清掉
                try:
                    ok = k32.SetThreadExecutionState(self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED)
                    self._active = bool(ok)
                except Exception:  # noqa: BLE001
                    self._active = False
                if last_want is not True:
                    log.info("[防睡眠] 已开启：程序运行期间阻止 Windows 自动空闲睡眠")
            else:
                if last_want is not False:
                    try:
                        if k32 is not None:
                            k32.SetThreadExecutionState(self.ES_CONTINUOUS)
                    except Exception:  # noqa: BLE001
                        pass
                    self._active = False
                    if last_want is True:
                        log.info("[防睡眠] 已关闭：不再阻止 Windows 自动睡眠")
            last_want = want
            evt = self._wake_evt
            stop = self._stop
            if evt is not None and stop is not None:
                evt.wait(30.0 if want else 2.0)
                evt.clear()
                if stop.is_set():
                    break
        if k32 is not None:
            try:
                k32.SetThreadExecutionState(self.ES_CONTINUOUS)
            except Exception:  # noqa: BLE001
                pass
        self._active = False


class TasksScheduler:
    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self._task: Optional[asyncio.Task] = None
        self._next_run: Optional[float] = None
        self._sig = ""
        self._cycle = 0
        self._announced: set = set()
        self.last_result: Optional[Dict[str, Any]] = None
        # 最近一次「清理野生龙」和「存档」的结果分别保留（清野+存档同时开时，存档结果不会把清野结果覆盖掉）
        self.last_results: Dict[str, Dict[str, Any]] = {}
        # 最近一次因电脑睡眠 / 程序没运行而错过宽限期、被跳过的计划（面板显示 + 日志 + 可选 QQ 提醒）
        self.last_skipped: Optional[Dict[str, Any]] = None
        self._running = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="tasks-scheduler")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    @staticmethod
    def _sig_of(tk: Dict[str, Any]) -> str:
        keys = ("wipe_enabled", "save_enabled", "mode", "interval_minutes", "daily_times",
                "announce", "announce_minutes", "wipe_text", "save_text", "target")
        return json.dumps({k: tk.get(k) for k in keys}, sort_keys=True, ensure_ascii=False)

    @staticmethod
    def _next_daily_after(now_ts: float, times: List[str]) -> float:
        now = dt.datetime.fromtimestamp(now_ts)
        cands: List[float] = []
        for off in (0, 1, 2):
            day = (now + dt.timedelta(days=off)).date()
            for t in times:
                try:
                    h, m = (int(x) for x in str(t).split(":")[:2])
                    if not (0 <= h <= 23 and 0 <= m <= 59):
                        continue
                    cand = dt.datetime.combine(day, dt.time(h, m)).timestamp()
                except (TypeError, ValueError):
                    continue
                if cand > now_ts + 0.5:
                    cands.append(cand)
        return min(cands) if cands else now_ts + 86400.0

    def _reset(self, tk: Dict[str, Any]) -> None:
        self._sig = self._sig_of(tk)
        self._announced.clear()
        self._cycle += 1
        now = time.time()
        if not (tk.get("wipe_enabled") or tk.get("save_enabled")):
            self._next_run = None
            return
        if tk.get("mode") == "interval":
            self._next_run = now + max(1, int(tk.get("interval_minutes") or 60)) * 60.0
        else:
            self._next_run = self._next_daily_after(now, list(tk.get("daily_times") or ["04:00"]))

    def _advance(self, tk: Dict[str, Any]) -> None:
        now = time.time()
        if tk.get("mode") == "interval":
            step = max(1, int(tk.get("interval_minutes") or 60)) * 60.0
            nxt = self._next_run if self._next_run is not None else now
            nxt += step
            while nxt <= now:
                nxt += step
            self._next_run = nxt
        else:
            self._next_run = self._next_daily_after(now, list(tk.get("daily_times") or ["04:00"]))
        self._cycle += 1
        self._announced.clear()

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.sleep(0.5)
                tk = self.bridge.config.get("tasks") or {}
                sig = self._sig_of(tk)
                if sig != self._sig or self._next_run is None:
                    self._reset(tk)
                if self._next_run is None:
                    continue
                now = time.time()
                # 倒计时公告（对启用中的每一项任务分别发）
                if tk.get("announce"):
                    for kind, flag, text_key in (("wipe", "wipe_enabled", "wipe_text"),
                                                 ("save", "save_enabled", "save_text")):
                        if not tk.get(flag):
                            continue
                        for m in tk.get("announce_minutes") or []:
                            try:
                                mi = int(m)
                            except (TypeError, ValueError):
                                continue
                            target = self._next_run - mi * 60.0
                            if target <= now <= target + 90.0:
                                key = (self._cycle, kind, mi)
                                if key in self._announced:
                                    continue
                                self._announced.add(key)
                                text_tpl = str(tk.get(text_key) or "")
                                text = render_template(text_tpl, minutes=mi, **{"分钟": mi})
                                if text.strip():
                                    await self.bridge.broadcast_to_plugins(
                                        {"type": "chat", "sender": "系统", "text": text},
                                        only_maps=self.bridge.task_target_maps(),
                                    )
                                    self.bridge.log_event("task", f"{'清理野生龙' if kind == 'wipe' else '存档'}倒计时公告（还有 {mi} 分钟）: {text}")
                if now >= self._next_run - 0.1:
                    due_labels = []
                    if tk.get("wipe_enabled"):
                        due_labels.append("清理野生龙")
                    if tk.get("save_enabled"):
                        due_labels.append("存档")
                    late = time.time() - self._next_run
                    grace = max(1, min(1440, int(tk.get("missed_grace_minutes") or 15))) * 60.0
                    if due_labels and late > grace:
                        # 错过太多（通常是电脑睡眠 / 休眠，或程序当时没运行）：直接跳过本次，不补跑，
                        # 避免中午唤醒时突然清龙；记录日志并按需发 QQ 提醒，然后顺延到下一个计划时间。
                        plan_ts = self._next_run
                        plan_text = time.strftime("%Y-%m-%d %H:%M", time.localtime(plan_ts))
                        late_min = int(late // 60)
                        grace_min = int(grace // 60)
                        self._advance(tk)
                        nxt = self._next_run
                        next_text = time.strftime("%Y-%m-%d %H:%M", time.localtime(nxt)) if nxt else ""
                        skip = {
                            "time": int(time.time()),
                            "time_text": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "plan": plan_text, "late_minutes": late_min,
                            "grace_minutes": grace_min, "labels": list(due_labels),
                            "next_run_text": next_text,
                        }
                        self.last_skipped = skip
                        msg = (f"定时任务已错过：计划 {plan_text} 的{'、'.join(due_labels)}"
                               f"晚了 {late_min} 分钟（超过宽限期 {grace_min} 分钟，可能电脑睡眠或程序未运行），"
                               f"本次已跳过不补跑，下次执行：{next_text}")
                        self.bridge.log_event("warn", msg)
                        await self._notify_skipped(tk, skip)
                        continue
                    if due_labels:
                        self.bridge.log_event("task", f"定时任务到点：开始执行{'、'.join(due_labels)}")
                    cycle0 = self._cycle
                    self._running = True
                    try:
                        for kind, flag in (("wipe", "wipe_enabled"), ("save", "save_enabled")):
                            if tk.get(flag):
                                await self.bridge.run_task_action(kind, scheduled=True)
                    finally:
                        self._running = False
                        # 执行期间若用户在面板保存并改过定时设置（_reset 会 +1 cycle），不要用旧配置覆盖新的下次执行时间
                        if self._cycle == cycle0:
                            self._advance(tk)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("定时任务调度出错")
                await asyncio.sleep(2.0)

    async def _notify_skipped(self, tk: Dict[str, Any], skip: Dict[str, Any]) -> None:
        """错过的定时任务是否发 QQ 群提醒（沿用 tasks.notify_qq 开关与 templates.task_missed）。"""
        if not tk.get("notify_qq", True):
            return
        try:
            render = getattr(self.bridge, "render", None)
            send_group = getattr(self.bridge, "send_group", None)
            if not callable(render) or not callable(send_group):
                return
            text = render(
                "task_missed",
                labels="、".join(skip.get("labels") or []),
                time=skip.get("plan") or "",
                late_minutes=skip.get("late_minutes") or 0,
                grace_minutes=skip.get("grace_minutes") or 0,
                next=skip.get("next_run_text") or "",
                **{"计划": skip.get("plan") or ""},
            )
            text = str(text or "").strip()
            if not text:
                return
            sent = await send_group(text)
            if sent:
                self.bridge.log_event("task", f"已发送定时任务错过 QQ 提醒：{text}")
        except Exception:  # noqa: BLE001
            log.warning("发送定时任务错过提醒失败", exc_info=True)

    def status(self) -> Dict[str, Any]:
        tk = self.bridge.config.get("tasks") or {}
        now = time.time()
        nxt = self._next_run
        if nxt is not None and nxt < now - 5:
            nxt = None
        last_results: Dict[str, Any] = {}
        for k in ("wipe", "save"):
            if self.last_results.get(k):
                last_results[k] = self.last_results[k]
        return {
            "next_run": nxt,
            "next_run_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(nxt)) if nxt else "",
            "seconds_left": max(0, int(nxt - now)) if nxt else 0,
            "running": bool(self._running),
            "last_result": self.last_result,
            "last_results": last_results,
            "last_skipped": self.last_skipped,
            "missed_grace_minutes": max(1, min(1440, int(tk.get("missed_grace_minutes") or 15))),
        }


# ---------------------------------------------------------------------------
#  游戏插件（CrossChat.dll）一键部署到各服务器实例
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
#  自动寻找服务器实例目录（ASM 开服器的 Servers 目录 / 任意磁盘上的 ShooterGame）
# ---------------------------------------------------------------------------

# 自动扫描时跳过的目录（系统目录、缓存、大型游戏库等），避免扫盘太慢
_ARK_SKIP_DIRS = {
    "windows", "program files", "program files (x86)", "programdata", "$recycle.bin",
    "system volume information", "appdata", "perflogs", "msocache", "recovery",
    "config.msi", "node_modules", ".git", "steamlibrary", "steamapps", "steamcmd",
    "nvidia", "amd", "intel", "drivers", "temp", "tmp", "cache", "logs", "log",
    "__pycache__", "winsxs", "installer", "boot", "efi", "onedrivetemp",
}
_ABS_WIN_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _is_instance_dir(p: Path) -> bool:
    """判断一个目录是不是 ARK 服务器实例目录。

    除了 ShooterGame\\Binaries\\Win64，还要有 ARK 服务端的特征（ArkApi、ArkAscendedServer*.exe
    或 ShooterGame\\Saved\\Config\\WindowsServer），避免把其它虚幻引擎游戏目录误认成方舟实例。
    """
    try:
        sg = p / "ShooterGame"
        win64 = sg / "Binaries" / "Win64"
        if not win64.is_dir():
            return False
        if (win64 / "ArkApi").is_dir():
            return True
        if (sg / "Saved" / "Config" / "WindowsServer").is_dir():
            return True
        with os.scandir(win64) as it:
            for entry in it:
                try:
                    if entry.is_file() and entry.name.lower().startswith("arkascended"):
                        return True
                except OSError:
                    continue
    except OSError:
        pass
    return False


def _iter_subdirs(d: Path):
    try:
        with os.scandir(d) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        yield Path(entry.path)
                except OSError:
                    continue
    except OSError:
        return


def find_instances_under(root: Path, max_depth: int = 4, max_dirs: int = 6000,
                         time_budget: float = 6.0) -> List[Path]:
    """在 root 下按广度优先查找服务器实例目录（含 ShooterGame\\Binaries\\Win64 的那层）。

    root 自身深度为 0；实例目录最多出现在 max_depth 层（例如 D:\\asmdata\\Servers\\Server2
    相对 D:\\ 是第 3 层）。带目录数量与时间上限，避免全盘扫描卡住面板。
    """
    root = Path(root)
    if not root.is_dir():
        return []
    found: List[Path] = []
    seen = set()
    queue: deque = deque([(root, 0)])
    visited = 0
    t0 = time.monotonic()
    while queue:
        cur, depth = queue.popleft()
        key = os.path.normcase(str(cur))
        if key in seen:
            continue
        seen.add(key)
        if _is_instance_dir(cur):
            found.append(cur)
            continue
        if depth >= max_depth:
            continue
        visited += 1
        if visited > max_dirs or time.monotonic() - t0 > time_budget:
            break
        for sub in _iter_subdirs(cur):
            nm = sub.name.lower()
            if nm in _ARK_SKIP_DIRS or nm.startswith("$"):
                continue
            if nm == "shootergame":
                continue
            queue.append((sub, depth + 1))
    return found


def _fixed_drive_roots() -> List[Path]:
    out: List[Path] = []
    for ch in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        p = Path(f"{ch}:\\")
        try:
            if p.is_dir():
                out.append(p)
        except OSError:
            continue
    return out


def _clean_path_text(value: str) -> str:
    return str(value or "").strip().strip('"').strip("'").strip()


def _asm_config_candidates(path: Path) -> List[Path]:
    """从 ARK Server Manager 的 userconfig.json / user.config 中读取数据目录候选。"""
    out: List[Path] = []
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="ignore")
    except OSError:
        return out
    values: List[str] = []
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, str) and any(t in str(k).lower() for t in ("dir", "folder", "path", "config")):
                    values.append(v)
    else:
        for m in re.finditer(r"<value>([^<]+)</value>", raw):
            values.append(m.group(1))
    for v in values:
        v = _clean_path_text(v)
        if not _ABS_WIN_PATH_RE.match(v):
            continue
        p = Path(v)
        out.append(p)
        if p.name.lower() in ("profiles", "servers"):
            # G:\asmdata\Profiles → 同时把父目录（asmdata）作为候选
            out.append(p.parent)
    return out


def _profile_install_dirs(profile_dir: Path) -> List[Path]:
    """读取 ASM 的 *.profile 文件里的服务器安装目录（InstallDirectory）。"""
    out: List[Path] = []
    try:
        files = [f for f in profile_dir.glob("*.profile") if f.is_file()][:200]
    except OSError:
        return out
    for f in files:
        try:
            raw = f.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        cands: List[str] = []
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if data is not None:
            stack = [data]
            while stack:
                cur = stack.pop()
                if isinstance(cur, dict):
                    for k, v in cur.items():
                        kl = str(k).lower()
                        if isinstance(v, str) and any(t in kl for t in ("installdir", "serverdir", "serverpath", "installpath")):
                            cands.append(v)
                        elif isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(cur, list):
                    stack.extend(x for x in cur if isinstance(x, (dict, list)))
        for m in re.finditer(r'"(?:InstallDirectory|InstallDir|ServerPath|ServerInstallDir|InstallPath)"\s*:\s*"([^"]+)"', raw, re.I):
            cands.append(m.group(1).replace("\\\\", "\\"))
        for m in re.finditer(r"(?im)^\s*(?:InstallDirectory|InstallDir|ServerPath|ServerInstallDir|InstallPath)\s*[=:]\s*(.+?)\s*$", raw):
            cands.append(m.group(1).strip().strip('"'))
        for c in cands:
            c = _clean_path_text(c)
            if _ABS_WIN_PATH_RE.match(c):
                out.append(Path(c))
    return out


def discover_server_roots(hint: str = "", config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """自动寻找 ARK 服务器实例根目录（放各实例的文件夹）。

    查找顺序（找到实例即停止继续扫盘）：
      1. 提示路径 hint（面板输入框里填的，可能填成了开服器目录、实例目录或存档目录）；
      2. 配置里各地图日志路径反推、ASM 的 userconfig.json / user.config 数据目录、*.profile 里的 InstallDirectory；
      3. 以上都没找到时，再按磁盘逐个浅层扫描（深度 ≤ 4，跳过系统目录）。
    返回 {"ok", "best", "roots":[{path, instances:[...], arkapi, source}], "instances":[...], "hint"}。
    """
    hint = _clean_path_text(hint)
    config = config or {}
    found: Dict[str, Dict[str, Any]] = {}
    scan_dirs: List[Tuple[Path, str]] = []
    seen_scan = set()
    dir_names: Dict[str, str] = {}

    def add_inst(p: Path, source: str) -> None:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if not _is_instance_dir(rp):
            return
        key = os.path.normcase(str(rp))
        if key not in found:
            found[key] = {
                "name": rp.name, "path": str(rp), "source": source,
                "arkapi": (rp / "ShooterGame" / "Binaries" / "Win64" / "ArkApi").is_dir(),
            }

    def add_scan(p: Path, source: str) -> None:
        p = Path(_clean_path_text(str(p)))
        try:
            if not p.is_dir():
                return
        except OSError:
            return
        key = os.path.normcase(str(p))
        if key in seen_scan:
            return
        seen_scan.add(key)
        scan_dirs.append((p, source))
        dir_names[key] = source

    if hint:
        hp = Path(hint)
        try:
            if hp.is_dir():
                if _is_instance_dir(hp):
                    add_inst(hp, "手动填写")
                add_scan(hp, "填写的路径")
                for name in ("userconfig.json", "user.config"):
                    cfg_file = hp / name
                    if cfg_file.is_file():
                        for cand in _asm_config_candidates(cfg_file):
                            add_scan(cand, "开服器配置")
                            try:
                                if cand.is_dir() and (cand.name.lower() == "profiles"
                                                      or any(cand.glob("*.profile"))):
                                    for pdir_inst in _profile_install_dirs(cand):
                                        if _is_instance_dir(pdir_inst):
                                            add_inst(pdir_inst, "开服器配置")
                                        else:
                                            add_scan(pdir_inst, "开服器配置")
                            except OSError:
                                pass
                for pdir in (hp / "Profiles", hp / "profiles"):
                    if pdir.is_dir():
                        for cand in _profile_install_dirs(pdir):
                            if _is_instance_dir(cand):
                                add_inst(cand, "开服器配置")
                            else:
                                add_scan(cand, "开服器配置")
        except OSError:
            pass
        if _is_instance_dir(hp):
            add_inst(hp, "手动填写的实例目录")

    # 地图日志路径反推实例目录
    for entry in config.get("maps") or []:
        if not isinstance(entry, dict):
            continue
        try:
            inst = find_instance_dir(entry, str(config.get("servers_root") or ""))
        except Exception:  # noqa: BLE001
            inst = None
        if inst is not None:
            add_inst(inst, "地图日志路径")

    # ASM 用户配置（Bletch1971 的 ARK Server Manager 把数据目录记录在 %LOCALAPPDATA% 下）
    if not found:
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            try:
                for cfg_file in Path(local_app).glob("Bletch1971,Alessio1989/ARK_Server_Manager.exe_Url_*/*/user.config"):
                    for cand in _asm_config_candidates(cfg_file):
                        add_scan(cand, "开服器配置")
            except OSError:
                pass

    def run_scans(budget_each: float = 4.0) -> None:
        for p, source in scan_dirs:
            before = len(found)
            for inst in find_instances_under(p, max_depth=4, max_dirs=5000, time_budget=budget_each):
                add_inst(inst, source)
            if len(found) > before:
                # 提示路径 / 开服器数据目录里已经有实例了，不必再跑后面的盘
                break

    run_scans()

    if not found:
        # 最后兜底：浅扫各磁盘（D:\asmdata\Servers\Server2 这种结构第 3 层就能命中）
        for drive in _fixed_drive_roots():
            for inst in find_instances_under(drive, max_depth=4, max_dirs=4000, time_budget=2.5):
                add_inst(inst, "磁盘扫描")

    # 按实例的父目录分组，父目录即「服务器实例根目录」
    groups: Dict[str, Dict[str, Any]] = {}
    for info in found.values():
        parent = str(Path(info["path"]).parent)
        key = os.path.normcase(parent)
        if key not in groups:
            groups[key] = {"path": parent, "source": info.get("source") or "", "instances": [], "arkapi": 0}
        groups[key]["instances"].append(info["name"])
        if info.get("arkapi"):
            groups[key]["arkapi"] += 1
    roots = list(groups.values())
    for r in roots:
        r["instances"] = sorted(r["instances"], key=str.lower)
    roots.sort(key=lambda r: (-len(r["instances"]), -int(r.get("arkapi") or 0), r["path"].lower()))
    instances = sorted(found.values(), key=lambda x: x["path"].lower())
    best = roots[0]["path"] if roots else ""
    return {"ok": bool(best), "hint": hint, "best": best, "roots": roots, "instances": instances}


class PluginDeployer:
    """把 CrossChat.dll 部署到开服器各实例（ShooterGame\\Binaries\\Win64\\ArkApi\\Plugins\\CrossChat\\）。

    DLL 需要先用 VS2022 或 GitHub Actions 编译（本程序不能凭空编译 C++），
    然后在面板里上传或放到程序旁边，再点一键部署。
    """

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self._cache_time = 0.0
        self._cache: Optional[Dict[str, Any]] = None

    @staticmethod
    def _valid_dll(p: Path) -> bool:
        try:
            if p.is_file() and p.stat().st_size > 2048:
                with open(p, "rb") as f:
                    return f.read(2) == b"MZ"
        except OSError:
            return False
        return False

    def builtin_dll(self) -> Optional[Path]:
        """程序内嵌的 CrossChat.dll（随 exe 在线更新同步升级，最不容易过期）。"""
        for p in (RESOURCE_DIR / "CrossChat.dll", RESOURCE_DIR / "plugin" / "dist" / "CrossChat.dll"):
            if self._valid_dll(p):
                return p
        return None

    def external_dll(self) -> Optional[Path]:
        """exe 旁边或开发目录下的外部 DLL（手动上传替换或源码开发调试用）。"""
        base = BASE_DIR
        cands = [
            base / "CrossChat.dll",
            base / "plugin" / "dist" / "CrossChat.dll",
            base / "plugin" / "CrossChat.dll",
            base / "dist" / "CrossChat.dll",
            base.parent / "plugin" / "dist" / "CrossChat.dll",
            base.parent / "plugin" / "CrossChat.dll",
        ]
        for p in cands:
            if self._valid_dll(p):
                return p
        return None

    def search_dll(self) -> Optional[Path]:
        # 默认优先用程序内置的新插件，避免在线更新 exe 后被旁边残留的旧 CrossChat.dll 挡住；
        # 只有用户显式点过「上传 CrossChat.dll」时（plugin_deploy_use_external=True）才优先用外部文件。
        ext = self.external_dll()
        if self.bridge.config.get("plugin_deploy_use_external") and ext is not None:
            return ext
        return self.builtin_dll() or ext

    def search_info(self) -> Optional[Path]:
        base = BASE_DIR
        res = RESOURCE_DIR
        cands = [
            res / "PluginInfo.json",
            res / "plugin" / "configs" / "PluginInfo.json",
            base / "plugin" / "configs" / "PluginInfo.json",
            base.parent / "plugin" / "configs" / "PluginInfo.json",
            base / "PluginInfo.json",
        ]
        for p in cands:
            if p.is_file():
                return p
        return None

    def servers_root(self) -> str:
        root = str(self.bridge.config.get("servers_root") or "").strip()
        if root:
            return root
        roots = set()
        for entry in self.bridge.config.get("maps") or []:
            inst = find_instance_dir(entry, "")
            if inst is not None:
                roots.add(str(inst.parent))
        return roots.pop() if len(roots) == 1 else ""

    def scan_instances(self, root: Optional[str] = None) -> List[Dict[str, Any]]:
        root = _clean_path_text(self.servers_root() if root is None else root)
        if not root:
            return []
        rp = Path(root)
        if not rp.is_dir():
            return []
        dirs: List[Path] = []
        if (rp / "ShooterGame" / "Binaries" / "Win64").is_dir():
            dirs.append(rp)
        try:
            for sub in sorted(rp.iterdir(), key=lambda x: x.name.lower()):
                if sub.is_dir() and (sub / "ShooterGame" / "Binaries" / "Win64").is_dir():
                    dirs.append(sub)
        except OSError:
            dirs = []
        if not dirs:
            # 填的是上两级目录（如 D:\asmdata 或开服器目录）时，再往下找几层
            dirs = find_instances_under(rp, max_depth=3, max_dirs=3000, time_budget=4.0)

        online_maps = {c.map_name for c in self.bridge.clients.values()}
        out: List[Dict[str, Any]] = []
        for d in dirs:
            win64 = d / "ShooterGame" / "Binaries" / "Win64"
            arkapi = win64 / "ArkApi"
            plugin_dir = arkapi / "Plugins" / "CrossChat"
            dll = plugin_dir / "CrossChat.dll"
            installed = dll.is_file()
            dll_size = 0
            try:
                if installed:
                    dll_size = dll.stat().st_size
            except OSError:
                pass
            pending_hot_update = False
            try:
                pending_hot_update = (plugin_dir / "CrossChat.dll.ArkApi").is_file() or (plugin_dir / "CrossChat.dll.arkapi").is_file()
            except OSError:
                pass
            log_path = ""
            try:
                logs_dir = d / "ShooterGame" / "Saved" / "Logs"
                newest = None
                if logs_dir.is_dir():
                    files = [p for p in logs_dir.glob("ShooterGame*.log") if p.is_file()]
                    if files:
                        newest = max(files, key=lambda p: p.stat().st_mtime)
                log_path = str(newest) if newest else str(logs_dir / "ShooterGame.log")
            except OSError:
                log_path = ""
            out.append({
                "name": d.name,
                "path": str(d),
                "arkapi": arkapi.is_dir(),
                "installed": installed,
                "dll_size": dll_size,
                "pending_hot_update": pending_hot_update,
                "plugin_online": d.name in online_maps,
                "log": log_path,
            })
        return out

    def status(self, force: bool = False) -> Dict[str, Any]:
        now = time.time()
        if not force and self._cache is not None and now - self._cache_time < 2.0:
            return self._cache
        dll = self.search_dll()
        root = self.servers_root()
        try:
            instances = self.scan_instances() if root else []
        except Exception as exc:  # noqa: BLE001
            log.warning("扫描服务器实例失败: %s", exc)
            instances = []
        data = {
            "dll_found": dll is not None,
            "dll_path": str(dll or ""),
            "dll_size": dll.stat().st_size if dll else 0,
            "dll_source": ("builtin" if (dll is not None and dll == self.builtin_dll()) else "external"),
            "root": root,
            "root_exists": bool(root and Path(root).is_dir()),
            "instances": instances,
            "upload_dir": str(BASE_DIR),
        }
        self._cache = data
        self._cache_time = now
        return data

    def discover(self, hint: str = "") -> Dict[str, Any]:
        """自动寻找服务器实例根目录（供面板「自动寻找服务器路径」按钮调用）。"""
        return discover_server_roots(hint or self.servers_root(), self.bridge.config)

    def deploy(self, root_override: str = "") -> Dict[str, Any]:
        dll = self.search_dll()
        if dll is None:
            raise RuntimeError(
                "还没有 CrossChat.dll：请先编译插件（GitHub Actions 或 VS2022），"
                "再在面板「游戏插件部署」里上传 DLL 或把它放到 CrossChat.exe 旁边"
            )
        root = _clean_path_text(root_override) or self.servers_root()
        instances = self.scan_instances(root) if root and Path(root).is_dir() else []
        if not instances:
            # 用户填的可能是开服器目录、存档目录、实例目录或压根没保存——自动找一次
            hint = root if root and Path(root).is_dir() else ""
            disc = discover_server_roots(hint, self.bridge.config)
            best = str(disc.get("best") or "")
            if best and (not root or best != root):
                root = best
                self.bridge.config["servers_root"] = best
                try:
                    save_config(self.bridge.config_path, self.bridge.config)
                except Exception:  # noqa: BLE001
                    log.exception("保存自动找到的 servers_root 失败")
                log.info("自动找到服务器实例根目录并已保存: %s", best)
                instances = self.scan_instances(root)
            elif best:
                root = best
                instances = self.scan_instances(root)
        if not root or not Path(root).is_dir():
            raise RuntimeError(
                "还没有设置有效的「服务器实例根目录」（例如 D:\\asmdata\\Servers）。"
                "请点「自动寻找服务器路径」，或填写放各实例的文件夹（不是开服器程序目录/存档目录）。"
                + (f" 当前填写：{root}" if root else " 当前为空。")
            )
        if not instances:
            raise RuntimeError(
                f"在 {root} 下没有找到包含 ShooterGame\\Binaries\\Win64 的服务器实例。"
                "请填放各实例的文件夹（如 D:\\asmdata\\Servers），或点「自动寻找服务器路径」。"
            )
        info_src = self.search_info()
        info_default: Dict[str, Any] = {
            "FullName": "CrossChat 跨服聊天",
            "Description": "跨地图公屏聊天互通，并可通过 crosschat-bot 与 QQ 群双向转发",
            "Version": 1, "MinApiVersion": 1.18, "Dependencies": [],
        }
        if info_src is not None:
            try:
                loaded_info = json.loads(info_src.read_text(encoding="utf-8-sig"))
                if isinstance(loaded_info, dict) and "FullName" in loaded_info:
                    info_default.update(loaded_info)
            except Exception:  # noqa: BLE001
                pass
        # 允许 AsaApi 官方热重载卸载插件（默认即为 False，显式写入防止旧配置禁卸载）
        info_default["PreventUnloading"] = False
        dll_data = dll.read_bytes()
        hub = self.bridge.config["hub"]
        results: List[Dict[str, Any]] = []
        for inst in instances:
            name = inst["name"]
            try:
                if not inst["arkapi"]:
                    results.append({"name": name, "ok": False, "message": "已跳过：该实例没有 ArkApi 目录（未安装 AsaApi）"})
                    continue
                plugin_dir = Path(inst["path"]) / "ShooterGame" / "Binaries" / "Win64" / "ArkApi" / "Plugins" / "CrossChat"
                plugin_dir.mkdir(parents=True, exist_ok=True)

                def _atomic_put(target: Path, data: bytes) -> None:
                    tmp = target.with_name(target.name + ".cc_tmp")
                    try:
                        tmp.write_bytes(data)
                        os.replace(tmp, target)
                    finally:
                        if tmp.exists():
                            try:
                                tmp.unlink()
                            except OSError:
                                pass

                # 1) 先尝试直接原子替换 CrossChat.dll（实例未运行或未被锁定时立即生效）
                direct_ok = True
                try:
                    _atomic_put(plugin_dir / "CrossChat.dll", dll_data)
                except OSError:
                    direct_ok = False

                # 2) 再写入 AsaApi 官方热更新入口 CrossChat.dll.ArkApi：
                #    AsaApi 每 5 秒扫描一次，运行中的已加载插件会自动 Unload → 替换 DLL → Load（无需重启游戏服）；
                #    若实例尚未运行/重启，启动加载插件时也会优先把 .dll.ArkApi 覆盖进 CrossChat.dll 并删除它。
                #    即使 direct_ok 也保留它，确保「运行中但文件改名替换成功」的情况也会触发热重载。
                _atomic_put(plugin_dir / "CrossChat.dll.ArkApi", dll_data)
                (plugin_dir / "PluginInfo.json").write_text(
                    json.dumps(info_default, ensure_ascii=False, indent=2), encoding="utf-8")
                cfg_file = plugin_dir / "config.json"
                if not cfg_file.exists():
                    plugin_cfg = {
                        "MapName": name,
                        "HubHost": "127.0.0.1",
                        "HubPort": int(hub.get("port") or 10101),
                        "Token": str(hub.get("token") or ""),
                        "ServerPort": 0,
                        "HeartbeatSeconds": 15,
                        "ForwardModes": [0],
                    }
                    cfg_file.write_text(json.dumps(plugin_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                msg = (
                    "已部署新插件；运行中的实例将由 AsaApi 在几秒内自动热重载生效（无需重启游戏服）"
                    if direct_ok else
                    "DLL 被运行中的实例占用，已写入官方热更新包，AsaApi 将在几秒内自动替换并重载（无需停服）"
                ) + "；稍后点「刷新状态」，「热更新待生效」消失即表示已生效（未消失可在服务器空闲时重启一次该实例）"
                results.append({"name": name, "ok": True, "message": msg, "direct_ok": direct_ok,
                                "log": inst.get("log") or ""})
            except Exception as exc:  # noqa: BLE001
                log.exception("部署插件到实例失败: %s", name)
                results.append({"name": name, "ok": False, "message": f"失败：{exc}"})
        self._cache = None
        return {"ok": any(r["ok"] for r in results), "results": results, "dll": str(dll), "root": root}


# ---------------------------------------------------------------------------
#  NapCat 一键安装（下载 → 解压 → 运行安装器 → 自动配置 OneBot → 启动 → 显示二维码）
# ---------------------------------------------------------------------------

def _fmt_mb(num: Any) -> str:
    try:
        return f"{float(num or 0) / 1048576:.1f}"
    except (TypeError, ValueError):
        return "0.0"


class NapCatManager:
    """管理本机 NapCat（QQ 机器人框架）的下载、安装、启动与 OneBot 自动配置。

    设计目标：面板上只给用户一个大按钮，其余步骤全部自动完成。
    """

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self.task: Optional[asyncio.Task] = None
        self.state: Dict[str, Any] = {
            "phase": "idle", "message": "", "detail": "", "error": "",
            "percent": 0.0, "downloaded": 0, "total": 0, "speed": 0.0,
        }
        self.sources: List[Dict[str, Any]] = []
        self.sources_ts = 0.0
        self._proc: Optional[subprocess.Popen] = None
        self._webui_url = ""
        self._verify_url = ""
        self._last_log_scan = 0.0
        self._qr_cache_key: Any = None
        self._qr_cache_val = ""
        self._qq_cache: Optional[Tuple[float, Optional[Path]]] = None
        self._launch_ts = 0.0
        # NapCat 登录状态（从 napcat.log 识别：已登录成功 / 登录失败原因，如“当前账号已登录,无法重复登录”）
        self._login_ok = False
        self._login_error = ""
        self._login_scan_ts = 0.0
        self._launch_wall_ts = 0.0
        # 快速登录（免扫码）状态
        self._quick_login_failed = False
        self._awaiting_qr = False
        # 掉线自动恢复（watchdog）
        self._watch_task: Optional[asyncio.Task] = None
        self._offline_reason = ""
        self._offline_since = 0.0
        self._recover_attempts = 0
        self._recover_first_ts = 0.0
        self._last_recover_ts = 0.0
        self._recover_paused = False
        self._last_qr_retry_ts = 0.0
        self._risk_ctrl_until = 0.0
        self._last_online_check_ts = 0.0
        self._online_bad_count = 0
        self._online_check_inflight = False

    # ---------------- 路径与配置 ----------------

    def install_dir(self) -> Path:
        raw = str(self.bridge.config.get("napcat", {}).get("install_dir") or "").strip()
        if raw:
            try:
                return Path(raw).expanduser().resolve()
            except OSError:
                return Path(raw).expanduser()
        return BASE_DIR / "napcat"

    def log_dir(self) -> Path:
        return self.install_dir() / "logs"

    def pid_file(self) -> Path:
        return self.install_dir() / "napcat.pid"

    def keep_running_file(self) -> Path:
        """标记「用户希望 QQ 机器人保持在线」：自动恢复只在有这个标记或进程仍在运行时生效。"""
        return self.install_dir() / "keep_running.flag"

    def _set_want_running(self, want: bool) -> None:
        p = self.keep_running_file()
        try:
            if want:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(int(time.time())), encoding="utf-8")
            elif p.exists():
                p.unlink()
        except OSError:
            pass

    def _want_running(self) -> bool:
        try:
            return self.keep_running_file().exists()
        except OSError:
            return False

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            try:
                import ctypes
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                k32 = ctypes.windll.kernel32
                h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
                if not h:
                    return False
                try:
                    exit_code = ctypes.c_ulong(0)
                    ok = k32.GetExitCodeProcess(h, ctypes.byref(exit_code))
                    return bool(ok) and exit_code.value == 259  # STILL_ACTIVE
                finally:
                    k32.CloseHandle(h)
            except Exception:  # noqa: BLE001
                return False
        try:
            os.kill(pid, 0)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _read_pid(self) -> int:
        try:
            raw = self.pid_file().read_text(encoding="utf-8").strip()
            pid = int(raw)
            return pid if pid > 0 else 0
        except Exception:  # noqa: BLE001
            return 0

    def _kill_pid(self, pid: int) -> None:
        if pid <= 0:
            return
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=CREATE_NO_WINDOW, timeout=10)
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                os.kill(pid, 9)
            except Exception:  # noqa: BLE001
                pass

    def _ws_target(self) -> Tuple[bool, int]:
        """返回 (面板配置的 OneBot 地址是否指向本机, 端口)。"""
        url = str(self.bridge.config["onebot"].get("ws_url") or "ws://127.0.0.1:3001").strip()
        try:
            sp = urllib.parse.urlsplit(url)
            host = (sp.hostname or "127.0.0.1").lower()
            port = int(sp.port or 3001)
        except ValueError:
            return False, 3001
        is_local = host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")
        return is_local, (port if 0 < port < 65536 else 3001)

    def _set(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if v is not None:
                self.state[k] = v

    # ---------------- 随程序附带的离线框架包 ----------------

    def bundled_zip(self) -> Optional[Path]:
        """查找随程序附带的离线 QQ 机器人框架包（和 exe 放在同一个压缩包里、解压后位于 exe 旁的
        frameworks\\NapCat.Shell.zip 或 NapCat.Shell.zip）。找到就无需联网下载。"""
        dirs: List[Path] = []
        for root in (BASE_DIR, RESOURCE_DIR):
            for rel in ("frameworks", "", "napcat", "napcat/downloads", "downloads"):
                d = (root / rel) if rel else root
                if d not in dirs:
                    dirs.append(d)
        try:
            for d in (self.install_dir() / "frameworks", self.install_dir() / "downloads"):
                if d not in dirs:
                    dirs.append(d)
        except OSError:
            pass
        for d in dirs:
            try:
                if not d.is_dir():
                    continue
                entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for p in entries:
                try:
                    if not p.is_file():
                        continue
                    nm = p.name.lower()
                    if not nm.endswith(".zip"):
                        continue
                    if nm != NAPCAT_SHELL_ZIP_NAME.lower() and not nm.startswith("napcat.shell"):
                        continue
                    if p.stat().st_size < 1024 * 1024:
                        continue
                    if zipfile.is_zipfile(p):
                        return p
                except OSError:
                    continue
        return None

    async def _install_bundled(self, zip_path: Path) -> Path:
        """直接解压随程序附带的离线包（不需要联网下载）。"""
        install_dir = self.install_dir()
        downloads = install_dir / "downloads"
        downloads.mkdir(parents=True, exist_ok=True)
        dest = downloads / NAPCAT_SHELL_ZIP_NAME
        try:
            if zip_path.resolve() != dest.resolve():
                shutil.copyfile(zip_path, dest)
        except OSError:
            dest = zip_path
        self._set(phase="extracting", message="正在安装随程序附带的离线 QQ 机器人程序（不用下载）…",
                  detail="", percent=0.0, downloaded=0, total=0, speed=0.0)
        await asyncio.sleep(0.05)
        target = install_dir / "NapCat.Shell"
        self._extract_zip(dest, target)
        shell = self.find_shell_dir()
        if shell is None:
            raise RuntimeError("解压后没有找到 NapCat 启动程序（NapCatWinBootMain.exe）")
        return shell

    # ---------------- 版本 / 下载源 ----------------

    @staticmethod
    def _pick_asset(assets: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """只挑 NapCat.Shell.zip（Windows 手动版：体积小，用你自己装好的 QQ，不下载 QQ）。"""
        for a in assets:
            if str(a.get("name") or "").lower() == NAPCAT_SHELL_ZIP_NAME.lower():
                return {"name": a["name"], "size": int(a.get("size") or 0), "url": a["url"], "kind": "shell", "prio": 0}
        return None

    def _repo_list(self) -> List[str]:
        repos = list(NAPCAT_REPOS)
        selected = str(self.bridge.config.get("napcat", {}).get("source") or "auto").strip()
        if selected and selected != "auto" and selected not in repos:
            repos.insert(0, selected)
        return repos

    async def refresh_sources(self) -> None:
        session = self.bridge.session
        if session is None:
            raise RuntimeError("机器人尚未就绪")

        async def fetch_one(idx: int, repo: str) -> Dict[str, Any]:
            url = f"https://api.github.com/repos/{repo}/releases?per_page=5"
            try:
                async with session.get(
                    url,
                    timeout=aiohttp.ClientTimeout(total=12),
                    headers={"User-Agent": "CrossChat-Bot", "Accept": "application/vnd.github+json"},
                ) as resp:
                    if resp.status == 404:
                        raise RuntimeError("仓库或 Release 不存在")
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    data = await resp.json(content_type=None)
            except Exception as exc:  # noqa: BLE001
                return {"repo": repo, "index": idx, "ok": False, "error": str(exc)[:100], "tag": "",
                        "published_at": "", "asset": None}
            picked = None
            all_assets: List[Dict[str, Any]] = []
            rel_info: Dict[str, Any] = {}
            for rel in (data if isinstance(data, list) else []):
                if not isinstance(rel, dict):
                    continue
                assets = []
                for a in rel.get("assets") or []:
                    if not isinstance(a, dict):
                        continue
                    nm = str(a.get("name") or "")
                    link = str(a.get("browser_download_url") or "")
                    if nm and link:
                        assets.append({"name": nm, "size": int(a.get("size") or 0), "url": link})
                best = self._pick_asset(assets)
                if best:
                    picked = best
                    all_assets = assets
                    rel_info = {"tag": str(rel.get("tag_name") or ""), "published_at": str(rel.get("published_at") or ""),
                                "prerelease": bool(rel.get("prerelease"))}
                    break
            if not picked:
                return {"repo": repo, "index": idx, "ok": False, "error": "没有可用的安装包（Release 可能已被清空）",
                        "tag": "", "published_at": "", "asset": None}
            return {"repo": repo, "index": idx, "ok": True, "error": "", "asset": picked,
                    "assets": all_assets, **rel_info}

        results = await asyncio.gather(*(fetch_one(i, r) for i, r in enumerate(self._repo_list())))
        self.sources = sorted(results, key=lambda s: s["index"])
        self.sources_ts = time.time()

    def candidates(self) -> List[Dict[str, Any]]:
        """按仓库顺序返回可用的 NapCat.Shell.zip 下载源。"""
        selected = str(self.bridge.config.get("napcat", {}).get("source") or "auto").strip()
        out = []
        for s in self.sources:
            if not s.get("ok") or not s.get("asset"):
                continue
            if selected and selected != "auto" and s["repo"] != selected:
                continue
            asset = s["asset"]
            out.append({"repo": s["repo"], "tag": s.get("tag") or "", "asset": asset,
                        "shell_asset": asset,
                        "kind": asset.get("kind") or "shell", "prio": 0, "repo_index": s["index"]})
        out.sort(key=lambda c: (c["prio"], c["repo_index"]))
        return out

    def sources_view(self) -> List[Dict[str, Any]]:
        return [{
            "repo": s["repo"], "ok": bool(s.get("ok")), "tag": s.get("tag") or "",
            "asset": (s.get("asset") or {}).get("name") or "", "error": s.get("error") or "",
        } for s in self.sources]

    # ---------------- 本地文件探测 ----------------

    def find_shell_dir(self) -> Optional[Path]:
        """在安装目录里查找 NapCat 程序目录（含 napcat.bat / launcher.bat）。"""
        root = self.install_dir()
        if not root.is_dir():
            return None
        skip = {"downloads", "logs", "__pycache__", "node_modules"}
        markers = ("napcatwinbootmain.exe", "napcat.bat", "launcher.bat", "launcher-win10.bat", "napcat.mjs")
        found: List[Path] = []
        queue: List[Tuple[Path, int]] = [(root, 0)]
        while queue:
            d, depth = queue.pop(0)
            if d != root and d.name.lower() in skip:
                continue
            try:
                entries = list(d.iterdir())
            except OSError:
                continue
            names = {e.name.lower() for e in entries}
            if d != root and any(m in names for m in markers):
                found.append(d)
                continue
            if depth >= 2:
                continue
            for e in entries:
                try:
                    if e.is_dir() and e.name.lower() not in skip:
                        queue.append((e, depth + 1))
                except OSError:
                    pass
        if not found:
            return None
        try:
            return max(found, key=lambda p: p.stat().st_mtime)
        except OSError:
            return found[0]

    def find_qq(self) -> Optional[Path]:
        """查找电脑上用户自己安装的 QQ（QQNT）。不会下载 QQ，找不到就返回 None。

        顺序与 NapCat 官方 launcher 一致：先读 QQ 卸载注册表项（HKLM\\...\\Uninstall\\QQ）
        取 UninstallString 所在目录下的 QQ.exe，再兜底常见安装路径。
        """
        # 面板「高级选项」里手动填写的 QQ 路径优先（QQ 装在非默认位置时用）
        override = str(self.bridge.config.get("napcat", {}).get("qq_path") or "").strip()
        if override:
            try:
                p = Path(override).expanduser()
                return p if p.is_file() else None
            except OSError:
                return None
        cache = self._qq_cache
        now = time.monotonic()
        if cache is not None and now - cache[0] < 4.0:
            return cache[1]
        found: Optional[Path] = None
        if os.name == "nt":
            try:
                import winreg

                keys = (
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\QQ"),
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\QQ"),
                    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\QQ"),
                )
                for root, sub in keys:
                    try:
                        with winreg.OpenKey(root, sub) as k:
                            val, _ = winreg.QueryValueEx(k, "UninstallString")
                    except OSError:
                        continue
                    raw = str(val or "").strip().strip('"')
                    if raw:
                        cand = Path(raw).expanduser().parent / "QQ.exe"
                        try:
                            if cand.is_file():
                                found = cand
                                break
                        except OSError:
                            pass
            except Exception:  # noqa: BLE001
                pass
            if found is None:
                candidates: List[Path] = []
                for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
                    base = os.environ.get(env)
                    if base:
                        candidates.append(Path(base) / "Tencent" / "QQNT" / "QQ.exe")
                for c in candidates:
                    try:
                        if c.is_file():
                            found = c
                            break
                    except OSError:
                        continue
        self._qq_cache = (now, found)
        return found

    def _config_dirs(self, shell: Path) -> List[Path]:
        """NapCat 存放 onebot11 配置的目录（兼容 Shell / Node / 一键版）。"""
        dirs: List[Path] = []
        cands = [
            shell / "config",
            shell / "napcat" / "config",
            shell / "resources" / "app" / "napcat" / "config",
            shell / "resources" / "app" / "napcat-develop" / "config",
        ]
        versions = shell / "versions"
        if versions.is_dir():
            try:
                for ver in versions.iterdir():
                    if not ver.is_dir():
                        continue
                    for app_name in ("napcat", "napcat-develop"):
                        cands.append(ver / "resources" / "app" / app_name / "config")
            except OSError:
                pass
        for p in cands:
            try:
                if p.is_dir() and p not in dirs:
                    dirs.append(p)
            except OSError:
                continue
        return dirs

    def _load_meta(self) -> Dict[str, Any]:
        p = self.install_dir() / NAPCAT_META_FILE
        try:
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
        except Exception:  # noqa: BLE001
            pass
        return {}

    def _save_meta(self, meta: Dict[str, Any]) -> None:
        try:
            d = self.install_dir()
            d.mkdir(parents=True, exist_ok=True)
            (d / NAPCAT_META_FILE).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    # ---------------- 快速登录（记住登录过的 QQ，更新/重启免扫码） ----------------

    def quick_login_qq(self) -> str:
        val = str(self.bridge.config.get("napcat", {}).get("quick_login_qq") or "").strip()
        return val if re.fullmatch(r"[1-9]\d{4,11}", val) else ""

    def _session_qq_from_files(self, shell: Optional[Path] = None) -> str:
        """从 NapCat 的 onebot11_<QQ号>.json 推断本机登录成功过的 QQ 号（取最新一个）。"""
        shell = shell or self.find_shell_dir()
        if shell is None:
            return ""
        best: Optional[Tuple[float, str]] = None
        for d in self._config_dirs(shell):
            try:
                for p in d.glob("onebot11_[0-9]*.json"):
                    m = re.match(r"onebot11_([1-9]\d{4,11})\.json$", p.name)
                    if not m:
                        continue
                    try:
                        mt = p.stat().st_mtime
                    except OSError:
                        continue
                    if best is None or mt > best[0]:
                        best = (mt, m.group(1))
            except OSError:
                continue
        return best[1] if best else ""

    def effective_quick_login_qq(self, shell: Optional[Path] = None) -> str:
        return self.quick_login_qq() or self._session_qq_from_files(shell)

    def remember_login_qq(self, qq: Any) -> None:
        """记录登录成功的 QQ 号（持久化到 config.json），下次启动用它快速登录，免得再扫码。"""
        s = re.sub(r"\D", "", str(qq or ""))
        if not re.fullmatch(r"[1-9]\d{4,11}", s):
            return
        if self.quick_login_qq() == s:
            return
        self.bridge.config.setdefault("napcat", {})["quick_login_qq"] = s
        try:
            save_config(self.bridge.config_path, self.bridge.config)
        except Exception:  # noqa: BLE001
            pass
        self.bridge.log_event("napcat", f"已记住登录 QQ {s}：下次启动自动快速登录（免扫码）")

    def quick_password_md5(self) -> str:
        val = re.sub(r"\s+", "", str(self.bridge.config.get("napcat", {}).get("quick_password_md5") or "")).lower()
        return val if re.fullmatch(r"[0-9a-f]{32}", val) else ""

    def _login_env_vars(self, shell: Optional[Path] = None) -> Dict[str, str]:
        env: Dict[str, str] = {}
        quick_qq = self.effective_quick_login_qq(shell)
        if quick_qq:
            env["NAPCAT_QUICK_ACCOUNT"] = quick_qq
        md5 = self.quick_password_md5()
        if md5:
            env["NAPCAT_QUICK_PASSWORD_MD5"] = md5
        return env

    def sync_auto_login_config(self, shell: Optional[Path] = None) -> bool:
        """把快速登录账号 / 密码回退 MD5 写入 NapCat 的 config/.env 与 webui.json。

        修复 NapCat v4.18.x 的一个关键缺陷：被踢下线后它内部走 Lke -> t1(false) 重启 Worker，
        不会把 -q 参数传给新 Worker（只有 t1(true) 传），导致新 Worker 以为没指定快速登录而停在二维码界面，
        且 OneBot 端口要登录成功后才监听，表现为 3001 端口长期拒绝连接。
        NapCat 启动时会读取 config/.env 到 process.env，并由主进程原样继承给所有 Worker（含 t1(false) 重启的），
        所以写入 NAPCAT_QUICK_ACCOUNT（+ 可选 NAPCAT_QUICK_PASSWORD_MD5）后，丢了 -q 也能自动快速登录/密码回退登录。
        """
        shell = shell or self.find_shell_dir()
        if shell is None:
            return False
        quick_qq = self.effective_quick_login_qq(shell)
        if not quick_qq:
            return False
        env_kv = {"NAPCAT_QUICK_ACCOUNT": quick_qq}
        md5 = self.quick_password_md5()
        if md5:
            env_kv["NAPCAT_QUICK_PASSWORD_MD5"] = md5
        try:
            cfg_dir = shell / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            env_path = cfg_dir / ".env"
            keep: List[str] = []
            if env_path.is_file():
                for ln in env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                    k = ln.split("=", 1)[0].strip() if "=" in ln else ""
                    if k in ("NAPCAT_QUICK_ACCOUNT", "NAPCAT_QUICK_PASSWORD_MD5"):
                        continue
                    keep.append(ln)
            for k, v in env_kv.items():
                keep.append(f"{k}={v}")
            env_path.write_text("\n".join(keep).strip() + "\n", encoding="utf-8")
        except OSError:
            pass
        for d in self._config_dirs(shell):
            try:
                wp = d / "webui.json"
                if wp.is_file():
                    data = json.loads(wp.read_text(encoding="utf-8-sig"))
                    if isinstance(data, dict) and data.get("autoLoginAccount") != quick_qq:
                        data["autoLoginAccount"] = quick_qq
                        self._write_json(wp, data)
            except Exception:  # noqa: BLE001
                continue
        return True

    # ---------------- OneBot 配置自动写入 ----------------

    def _onebot_entry(self) -> Dict[str, Any]:
        _is_local, port = self._ws_target()
        token = str(self.bridge.config["onebot"].get("access_token") or "")
        return {
            "enable": True,
            "name": "CrossChat",
            "host": "127.0.0.1",
            "port": port,
            "reportSelfMessage": False,
            "enableForcePushEvent": True,
            "messagePostFormat": "array",
            "token": token,
            "debug": False,
            "heartInterval": 30000,
        }

    @staticmethod
    def _default_onebot_config(entry: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "network": {
                "httpServers": [],
                "httpSseServers": [],
                "httpClients": [],
                "websocketServers": [dict(entry)],
                "websocketClients": [],
                "plugins": [],
            },
            "musicSignUrl": "",
            "enableLocalFile2Url": False,
            "parseMultMsg": False,
            "imageDownloadProxy": "",
        }

    @staticmethod
    def _write_json(path: Path, data: Dict[str, Any]) -> None:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _patch_onebot_file(self, path: Path, entry: Dict[str, Any]) -> int:
        """确保某个 onebot11*.json 里存在指向本机端口的 WebSocket 服务器；返回 1 表示该文件已就绪。"""
        data: Any = None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:  # noqa: BLE001
                try:
                    os.replace(path, path.with_name(path.name + ".crosschat.bak"))
                except OSError:
                    pass
                data = None
        if not isinstance(data, dict):
            self._write_json(path, self._default_onebot_config(entry))
            return 1

        changed = False
        net = data.get("network")
        if not isinstance(net, dict):
            net = {}
            data["network"] = net
            changed = True
        servers = net.get("websocketServers")
        if not isinstance(servers, list):
            servers = []
            net["websocketServers"] = servers
            changed = True

        target = None
        for s in servers:
            if not isinstance(s, dict):
                continue
            host = str(s.get("host") or "")
            try:
                sport = int(s.get("port") or 0)
            except (TypeError, ValueError):
                sport = 0
            if s.get("name") == "CrossChat" or (host in ("127.0.0.1", "localhost", "::1", "") and sport == entry["port"]):
                target = s
                break
        if target is None:
            servers.append(dict(entry))
            changed = True
        else:
            for k, v in entry.items():
                if k == "name" and target.get("name"):
                    continue
                if target.get(k) != v:
                    target[k] = v
                    changed = True

        if changed:
            bak = path.with_name(path.name + ".crosschat.bak")
            if not bak.exists():
                try:
                    bak.write_bytes(path.read_bytes())
                except OSError:
                    pass
            self._write_json(path, data)
        return 1

    def ensure_onebot_config(self) -> int:
        """把跨服机器人的 OneBot 正向 WS 服务器写入 NapCat 配置；返回已就绪的配置文件数量。"""
        shell = self.find_shell_dir()
        if shell is None:
            return 0
        entry = self._onebot_entry()
        ensured = 0
        for d in self._config_dirs(shell):
            try:
                ensured += self._patch_onebot_file(d / "onebot11.json", entry)
                for p in d.glob("onebot11_*.json"):
                    if p.is_file():
                        ensured += self._patch_onebot_file(p, entry)
            except OSError:
                continue
        return ensured

    # ---------------- 下载 / 解压 / 安装 ----------------

    async def _download_one(self, href: str, tmp: Path, expected: int) -> None:
        session = self.bridge.session
        if session is None:
            raise RuntimeError("机器人尚未就绪")
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=45)
        self._set(percent=0.0, downloaded=0, total=int(expected or 0), speed=0.0)
        async with session.get(href, timeout=timeout, headers={"User-Agent": "CrossChat-Bot"}) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            try:
                total = int(resp.headers.get("Content-Length") or expected or 0)
            except ValueError:
                total = int(expected or 0)
            done = 0
            last_t = time.monotonic()
            last_b = 0
            speed = 0.0
            with open(tmp, "wb") as f:
                async for chunk in resp.content.iter_chunked(65536):
                    f.write(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if now - last_t >= 0.3:
                        speed = (done - last_b) / (now - last_t)
                        last_t, last_b = now, done
                        if total:
                            self._set(
                                downloaded=done, total=total, speed=speed,
                                percent=round(done * 100.0 / total, 1),
                                message=f"正在下载安装包 {_fmt_mb(done)} / {_fmt_mb(total)} MB",
                                detail=f"{_fmt_mb(speed)} MB/s",
                            )
                        else:
                            self._set(downloaded=done, speed=speed,
                                      message=f"正在下载安装包 {_fmt_mb(done)} MB",
                                      detail=f"{_fmt_mb(speed)} MB/s")
        if done < 100:
            raise RuntimeError("下载到的文件为空")
        if tmp.suffix.lower() == ".zip" and not zipfile.is_zipfile(tmp):
            raise RuntimeError("下载到的不是有效 zip（下载链接可能已失效）")
        if total and done < total * 0.98:
            raise RuntimeError(f"下载不完整（{_fmt_mb(done)} / {_fmt_mb(total)} MB）")

    async def _download(self, url: str, dest: Path, expected: int = 0) -> None:
        mirrors = self.bridge.config.get("napcat", {}).get("mirrors") or []
        if isinstance(mirrors, str):
            mirrors = [mirrors]
        hrefs = [url] + [str(m).rstrip("/") + "/" + url for m in mirrors if str(m).strip()]
        tmp = dest.with_name(dest.name + ".part")
        last_err: Optional[Exception] = None
        for i, href in enumerate(hrefs):
            try:
                if i > 0:
                    self._set(message="下载不太顺利，正在自动换一条线路重试…")
                    self.bridge.log_event("napcat", "GitHub 直连下载失败，自动尝试加速镜像")
                await self._download_one(href, tmp, expected)
                os.replace(tmp, dest)
                return
            except asyncio.CancelledError:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                try:
                    tmp.unlink()
                except OSError:
                    pass
        raise RuntimeError(f"下载安装包失败：{last_err}")

    @staticmethod
    def _extract_zip(zip_path: Path, dest: Path) -> None:
        dest = dest.resolve()
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                name = info.filename.replace("\\", "/")
                if not name or name.endswith("/"):
                    continue
                target = (dest / name).resolve()
                if target != dest and dest not in target.parents:
                    raise RuntimeError(f"安装包包含非法路径：{info.filename}")
            z.extractall(dest)

    async def _install_one(self, cand: Dict[str, Any], force: bool) -> Path:
        """下载并解压 NapCat.Shell.zip（只用用户已装好的 QQ，不会自动下载 QQ）。"""
        install_dir = self.install_dir()
        downloads = install_dir / "downloads"
        downloads.mkdir(parents=True, exist_ok=True)
        asset = cand["asset"]
        dest = downloads / asset["name"]
        expected = int(asset.get("size") or 0)
        need_download = force or not dest.exists() or (expected and dest.stat().st_size < expected)
        if not need_download and not zipfile.is_zipfile(dest):
            need_download = True
        if need_download:
            size_txt = f"约 {max(1, round(expected / 1048576))} MB" if expected else "约 36 MB"
            self._set(phase="downloading", error="", detail="",
                      message=f"正在下载 QQ 机器人程序（{size_txt}，只下机器人不下载 QQ）…",
                      percent=0.0, downloaded=0, total=expected, speed=0.0)
            await self._download(asset["url"], dest, expected)
        self._set(phase="extracting", message="正在解压 QQ 机器人程序…", detail="", percent=0.0, downloaded=0, total=0)
        await asyncio.sleep(0.05)
        target = install_dir / "NapCat.Shell"
        self._extract_zip(dest, target)
        shell = self.find_shell_dir()
        if shell is None:
            raise RuntimeError("解压后没有找到 NapCat 启动程序（NapCatWinBootMain.exe）")
        return shell

    def _install_task_running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start_install(self, force: bool = False) -> bool:
        if self._install_task_running():
            return False
        self.state.update({"phase": "checking", "message": "正在获取最新版本信息…", "detail": "",
                           "error": "", "percent": 0.0, "downloaded": 0, "total": 0, "speed": 0.0})
        self.bridge.log_event("napcat", "开始安装 QQ 机器人程序（优先使用随程序附带的离线包，没有才联网下载）")
        self.task = asyncio.create_task(self._install_task(bool(force)))
        return True

    async def _install_task(self, force: bool) -> None:
        try:
            picked: Optional[Tuple[Dict[str, Any], Path]] = None
            # 1) 优先用随程序附带的离线框架包（一次都不联网，直接解压安装）
            bundled = self.bundled_zip()
            if bundled is not None:
                try:
                    self._set(phase="extracting", error="",
                              message="检测到随程序附带的离线 QQ 机器人程序，正在安装（不用下载）…",
                              detail="", percent=0.0, downloaded=0, total=0, speed=0.0)
                    self.bridge.log_event("napcat", f"使用随程序附带的离线框架包：{bundled}（无需下载）")
                    shell = await self._install_bundled(bundled)
                    picked = ({"repo": "bundled", "tag": NAPCAT_BUNDLED_VERSION,
                               "asset": {"name": bundled.name}}, shell)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self.bridge.log_event("warn", f"离线框架包安装失败，改为联网下载：{exc}")
                    picked = None

            # 2) 没带离线包（或离线包装失败）才联网下载
            if picked is None:
                if force or not self.sources or time.time() - self.sources_ts > 600:
                    await self.refresh_sources()
                if not self.sources:
                    raise RuntimeError("没能获取 NapCat 下载地址，请检查服务器能否访问 GitHub")
                cands = self.candidates()
                if not cands:
                    errs = "；".join(f"{s['repo']}：{s.get('error') or '不可用'}" for s in self.sources[:2])
                    raise RuntimeError("没有可用的 NapCat 下载源" + (f"（{errs}）" if errs else ""))

                last_err = ""
                for i, cand in enumerate(cands[:3]):
                    try:
                        shell = await self._install_one(cand, force)
                        picked = (cand, shell)
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        last_err = str(exc)
                        self.bridge.log_event("warn", f"下载源 {cand['repo']} 安装失败：{exc}")
                        if i + 1 < len(cands[:3]):
                            self._set(phase="downloading", message="这个下载源没成功，正在自动换下一个…",
                                      detail=last_err[:120], percent=0.0, downloaded=0, total=0)
                            await asyncio.sleep(0.8)
                if picked is None:
                    raise RuntimeError(last_err or "安装失败")

            cand, shell = picked
            self._save_meta({
                "repo": cand["repo"], "tag": cand["tag"], "asset": cand["asset"]["name"],
                "kind": "shell", "shell": str(shell), "installed_at": int(time.time()),
            })
            if self.find_qq() is None:
                self._set(phase="need_qq", message="", detail="", error="",
                          percent=0.0, downloaded=0, total=0, speed=0.0)
                self.bridge.log_event("napcat", "QQ 机器人程序已准备好；还没有检测到电脑版 QQ，等安装好 QQ 后再启动")
                return
            self.bridge.log_event("napcat", f"QQ 机器人程序已准备好（{cand['repo']} {cand['tag']}），正在启动…")
            await self._launch_task()
            self.bridge.log_event("napcat", "NapCat 已启动，等待扫码登录")
        except asyncio.CancelledError:
            self._set(phase="idle", message="")
            raise
        except Exception as exc:  # noqa: BLE001
            self._set(phase="error", error=str(exc), message="没有成功", detail="",
                      percent=0.0, downloaded=0, total=0, speed=0.0)
            self.bridge.log_event("error", f"QQ 机器人准备失败：{exc}")
        finally:
            self.task = None

    # ---------------- 启动 / 停止 ----------------

    def _port_open(self, port: int, timeout: float = 0.25) -> bool:
        if not port:
            return False
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
                return True
        except OSError:
            return False

    def _proc_alive(self) -> bool:
        p = self._proc
        return p is not None and p.poll() is None

    def _kill_tree(self, proc: Optional[subprocess.Popen]) -> None:
        if proc is None:
            return
        if proc.poll() is None:
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=CREATE_NO_WINDOW, timeout=10)
                except Exception:  # noqa: BLE001
                    pass
            else:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
        try:
            proc.wait(timeout=4)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _start_napcat(self, shell: Path) -> subprocess.Popen:
        """启动 NapCat。

        新版 Shell 包（配合用户自己安装的 QQ）：直接调用 NapCatWinBootMain.exe 并传入 QQ.exe 路径，
        与官方 launcher-user.bat 等价，不需要管理员权限、不会弹黑框或 UAC。
        旧版布局（napcat.bat / launcher.bat）保留脚本方式兜底。
        """
        logs = self.log_dir()
        logs.mkdir(parents=True, exist_ok=True)
        log_path = logs / "napcat.log"
        # 保留上一份日志到 napcat.prev.log：避免重启直接覆盖掉导致掉线/崩溃原因无法追查
        try:
            if log_path.is_file() and log_path.stat().st_size > 0:
                os.replace(str(log_path), str(logs / "napcat.prev.log"))
        except OSError:
            pass
        out = open(log_path, "wb")
        try:
            boot = shell / "NapCatWinBootMain.exe"
            hook = shell / "NapCatWinBootHook.dll"
            qq = self.find_qq()
            self.sync_auto_login_config(shell)
            env = os.environ.copy()
            if boot.is_file() and hook.is_file() and qq is not None:
                env.update({
                    "NAPCAT_PATCH_PACKAGE": str(shell / "qqnt.json"),
                    "NAPCAT_LOAD_PATH": str(shell / "loadNapCat.js"),
                    "NAPCAT_INJECT_PATH": str(hook),
                    "NAPCAT_LAUNCHER_PATH": str(boot),
                    "NAPCAT_MAIN_PATH": str(shell / "napcat.mjs"),
                })
                env.update(self._login_env_vars(shell))
                cmd = [str(boot), str(qq), str(hook)]
                quick_qq = self.effective_quick_login_qq(shell)
                if quick_qq:
                    # 官方 launcher 等价写法：NapCatWinBootMain.exe QQ.exe hook.dll -q <QQ号>
                    # （之前多传一个裸 QQ 号在 -q 前面，可能被当成 QQ.exe 的文件参数，不规范）
                    self.remember_login_qq(quick_qq)
                    cmd += ["-q", quick_qq]
                    msg = f"将用上次登录过的 QQ {quick_qq} 自动快速登录（免扫码"
                    msg += "；已配置密码 MD5，票据失效会自动密码回退登录）" if self.quick_password_md5() else "）"
                    self.bridge.log_event("napcat", msg)
                kwargs: Dict[str, Any] = {"cwd": str(shell), "env": env, "stdin": subprocess.DEVNULL,
                                          "stdout": out, "stderr": subprocess.STDOUT}
                if os.name == "nt":
                    kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
                self.bridge.log_event("napcat", f"使用 {qq} 启动 QQ 机器人")
                proc = subprocess.Popen(cmd, **kwargs)
            else:
                script = None
                for name in ("napcat.bat", "launcher-win10.bat", "launcher.bat", "napcat.quick.bat"):
                    if (shell / name).exists():
                        script = shell / name
                        break
                if script is None:
                    raise RuntimeError("安装目录里没有找到 NapCat 启动程序（NapCatWinBootMain.exe / napcat.bat / launcher.bat）")
                kwargs = {"cwd": str(shell), "stdin": subprocess.DEVNULL, "stdout": out, "stderr": subprocess.STDOUT}
                if os.name == "nt":
                    kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
                    cmd = ["cmd.exe", "/c", str(script)]
                else:
                    cmd = [str(script)]
                proc = subprocess.Popen(cmd, **kwargs)
        finally:
            try:
                out.close()
            except Exception:  # noqa: BLE001
                pass
        self._proc = proc
        self._set_want_running(True)
        try:
            self.pid_file().write_text(str(proc.pid), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        self._offline_reason = ""
        self._offline_since = 0.0
        self._webui_url = ""
        self._last_log_scan = 0.0
        self._login_ok = False
        self._login_error = ""
        self._login_scan_ts = 0.0
        self._launch_wall_ts = time.time()
        self._risk_ctrl_until = 0.0
        self._quick_login_failed = False
        self._awaiting_qr = False
        self._qr_cache_key = None
        self._qr_cache_val = ""
        self._last_qr_retry_ts = time.time()
        self._online_bad_count = 0
        self._last_online_check_ts = 0.0
        return proc

    def has_install(self) -> bool:
        return self.find_shell_dir() is not None

    async def _launch_task(self) -> bool:
        shell = self.find_shell_dir()
        if shell is None:
            raise RuntimeError("还没有下载 QQ 机器人程序，请先点「一键下载」")
        if self.find_qq() is None:
            # 不自动下载 QQ：提示用户自己安装电脑版 QQ
            self._set(phase="need_qq", message="", error="", detail="")
            return False
        ok, _port = self._ws_target()
        if not ok:
            new_url = "ws://127.0.0.1:3001"
            self.bridge.config["onebot"]["ws_url"] = new_url
            save_config(self.bridge.config_path, self.bridge.config)
            await self.bridge.onebot.restart()
            self.bridge.log_event("napcat", f"面板里的连接地址不是本机，已自动改为 {new_url}")
        self._set(phase="launching", message="正在启动 QQ 机器人…", detail="", error="", percent=0.0)
        # 如果之前启动的 QQ 机器人（含句柄/PID 文件丢失的后台残留进程）还在跑，先停掉再重启，避免两个 NapCat/QQ 互顶
        self._stop_processes()
        await asyncio.sleep(0.8)
        ensured = self.ensure_onebot_config()
        self.sync_auto_login_config(shell)
        self._launch_ts = time.monotonic()
        proc = self._start_napcat(shell)
        if ensured == 0:
            # 首次启动时 NapCat 才会创建配置目录：等它出现后写入 OneBot 配置，再重启一次使其生效
            for _ in range(20):
                await asyncio.sleep(1.2)
                if proc.poll() is not None:
                    break
                if self.ensure_onebot_config() > 0:
                    self.sync_auto_login_config(shell)
                    self._kill_tree(proc)
                    await asyncio.sleep(1.2)
                    proc = self._start_napcat(shell)
                    break
        await asyncio.sleep(0.6)
        if proc.poll() is not None and proc.returncode not in (0, None):
            tail = " / ".join(self._tail_lines(self.log_dir() / "napcat.log", 2))
            raise RuntimeError("QQ 机器人启动失败" + (f"：{tail}" if tail else f"（退出码 {proc.returncode}）"))
        self._set(phase="waiting_login", message="请用手机 QQ 扫描二维码登录（建议用专门的小号）", detail="")
        return True

    def start_launch(self) -> bool:
        if self._install_task_running():
            return False
        if self.find_shell_dir() is None:
            return False
        self.state.update({"phase": "launching", "message": "正在启动 QQ 机器人…", "detail": "",
                           "error": "", "percent": 0.0})
        self.task = asyncio.create_task(self._launch_safe())
        return True

    async def _launch_safe(self) -> None:
        try:
            if await self._launch_task():
                self.bridge.log_event("napcat", "NapCat 已启动，等待扫码登录")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._set(phase="error", error=str(exc), message="启动失败", detail="")
            self.bridge.log_event("error", f"NapCat 启动失败：{exc}")
        finally:
            self.task = None

    def _find_leftover_napcat_pids(self) -> List[int]:
        """找出后台残留的自带 NapCat 进程（NapCatWinBootMain.exe 及其拉起的 QQ.exe，或命令行带 NapCat 的 QQ.exe）。

        只匹配 NapCat 自己的启动器和它启动的 QQ，绝不匹配 SnowLuma 等其它框架的 QQ 进程。
        """
        if os.name != "nt":
            return []
        ps = (
            "$all = Get-CimInstance Win32_Process; "
            "$bootIds = @($all | Where-Object { $_.Name -eq 'NapCatWinBootMain.exe' } | ForEach-Object { [int]$_.ProcessId }); "
            "$all | Where-Object { $_.Name -eq 'NapCatWinBootMain.exe' -or "
            "($_.Name -eq 'QQ.exe' -and ($bootIds -contains [int]$_.ParentProcessId -or $_.CommandLine -match 'NapCat')) } "
            "| ForEach-Object { $_.ProcessId }"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW, timeout=15,
            )
            out = r.stdout.decode("utf-8", errors="ignore")
        except Exception:  # noqa: BLE001
            return []
        pids: List[int] = []
        for tok in out.split():
            if tok.isdigit() and int(tok) > 0:
                pids.append(int(tok))
        return sorted(set(pids))

    def _stop_processes(self) -> int:
        """停止所有已知的自带 NapCat 进程（句柄进程、PID 文件残留进程、孤儿 NapCatWinBootMain 进程树）。"""
        count = 0
        proc = self._proc
        if proc is not None and proc.poll() is None:
            self._kill_tree(proc)
            count += 1
        self._proc = None
        old_pid = self._read_pid()
        if old_pid and self._pid_alive(old_pid):
            self._kill_pid(old_pid)
            count += 1
        try:
            self.pid_file().unlink()
        except OSError:
            pass
        for pid in self._find_leftover_napcat_pids():
            if pid and self._pid_alive(pid):
                self._kill_pid(pid)
                count += 1
        self._webui_url = ""
        self._login_ok = False
        self._login_error = ""
        self._login_scan_ts = 0.0
        self._quick_login_failed = False
        self._awaiting_qr = False
        self._qr_cache_key = None
        self._qr_cache_val = ""
        self._risk_ctrl_until = 0.0
        self._verify_url = ""
        self._set_want_running(False)
        self._reset_recover_state()
        self.state.update({"phase": "idle", "message": "", "detail": "", "error": ""})
        return count

    def stop(self) -> Tuple[bool, str]:
        if self._install_task_running():
            return False, "正在安装中，请稍候"
        count = self._stop_processes()
        _ok, port = self._ws_target()
        port_busy = self._port_open(port) or self._port_open(6099)
        if count > 0:
            msg = "已停止 QQ 机器人" + ("（已清理后台残留的 NapCat 进程）" if count > 1 else "")
            self.bridge.log_event("napcat", msg)
            if port_busy:
                msg += "；本机相关端口仍被其它程序占用（若是 SnowLuma 等已有框架占用属正常）"
            return True, msg
        if port_busy:
            # 端口还开着但找不到自带 NapCat 进程：很可能是 SnowLuma 等外部框架的端口，不能再报失败卡住用户
            return True, "未发现自带 NapCat 进程；本机相关端口仍被占用（若是 SnowLuma 等已有框架占用属正常）"
        self._set_want_running(False)
        return True, "QQ 机器人本来就没有运行"

    # ---------------- 挂机掉线自动恢复（watchdog） ----------------

    def _reset_recover_state(self) -> None:
        self._offline_reason = ""
        self._offline_since = 0.0
        self._recover_attempts = 0
        self._recover_first_ts = 0.0
        self._last_recover_ts = 0.0
        self._recover_paused = False
        self._online_bad_count = 0

    def note_bot_offline(self, detail: str = "") -> None:
        """OneBot 收到 bot_offline 通知时调用（WS 还连着但 QQ 已被踢下线）。"""
        reason = f"QQ 被踢下线（bot_offline）{('：' + detail[:120]) if detail else ''}"
        self._offline_reason = reason
        if self._offline_since <= 0:
            self._offline_since = time.time()
        self.bridge.log_event("warn", f"收到 QQ 机器人掉线通知：{reason}")

    def start_watch(self) -> None:
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(self._watch_loop(), name="napcat-watch")

    async def _watch_loop(self) -> None:
        while True:
            try:
                await self._watch_iter()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("NapCat 掉线自动恢复检测出错")
            await asyncio.sleep(10)

    async def _watch_iter(self) -> None:
        now = time.time()
        reason = self._watch_tick(now)
        if reason:
            await self._recover_now(reason, now)
            return
        # OneBot WS 还连着时，每 30 秒主动调一次 get_status 校验 QQ 账号是否真的在线
        # （QQ 被踢/静默离线时，NapCat 的 3001 WebSocket 端口可能仍然保持连接，只看 WS 会误判为正常）
        nap_cfg = self.bridge.config.get("napcat") or {}
        if str(nap_cfg.get("mode") or "builtin") != "builtin" or not bool(nap_cfg.get("auto_recover", True)):
            return
        if self._offline_reason or not self._want_running():
            return
        if self._install_task_running() or (self.task is not None and not self.task.done()):
            return
        if not bool(getattr(self.bridge.onebot, "connected", False)):
            return
        now_mono = time.monotonic()
        if now_mono - self._last_online_check_ts < 30.0:
            return
        if self._launch_ts > 0 and (now_mono - self._launch_ts) < 90.0:
            return
        self._last_online_check_ts = now_mono
        clients = [c for c in (getattr(self.bridge.onebot, "clients", None) or []) if c.active and c.connected]
        if not clients:
            return
        results = await asyncio.gather(*(c.check_online() for c in clients), return_exceptions=True)
        if any(r is False for r in results):
            self._online_bad_count += 1
            self.bridge.log_event(
                "warn",
                f"QQ 机器人 OneBot 仍连着，但检测到 QQ 账号处于离线状态（第 {self._online_bad_count}/2 次确认）",
            )
            if self._online_bad_count >= 2:
                self._online_bad_count = 0
                self._offline_reason = "QQ 账号已离线（在线状态检测未通过）"
                if self._offline_since <= 0:
                    self._offline_since = now
                await self._recover_now("kicked", time.time())
        elif results and all(r is True for r in results):
            self._online_bad_count = 0

    def _unpause_if_cooled(self, now: float) -> None:
        """15 分钟冷却到期自动解除暂停（原先 _watch_tick 先检查 _recover_paused 直接返回，导致永远不调用这里而永久暂停）。"""
        if self._recover_paused and self._recover_first_ts > 0 and (now - self._recover_first_ts) > 900:
            self._recover_attempts = 0
            self._recover_first_ts = 0.0
            self._recover_paused = False
            self._last_recover_ts = 0.0
            self.bridge.log_event("napcat", "QQ 机器人自动恢复冷却结束，已重新开始守护")

    def _recover_backoff_ok(self, now: float) -> bool:
        self._unpause_if_cooled(now)
        if self._recover_attempts >= 4:
            if not self._recover_paused:
                self._recover_paused = True
                if self._recover_first_ts <= 0:
                    self._recover_first_ts = now
                self.bridge.log_event(
                    "warn",
                    "QQ 机器人已连续自动恢复 4 次仍未连上，先暂停 15 分钟避免频繁重启"
                    "（冷却后会自动重试；若面板显示二维码请用手机 QQ 扫码，扫上后会立即恢复正常守护）。",
                )
            return False
        delay = 0.0 if self._recover_attempts <= 0 else min(300.0, 20.0 * (2 ** (self._recover_attempts - 1)))
        return (now - self._last_recover_ts) >= delay

    def _watch_tick(self, now: Optional[float] = None) -> str:
        """检查是否需要自动恢复；返回 ''（不用动）或 'process_dead' / 'kicked' / 'stuck' / 'qr_stuck'。"""
        now = time.time() if now is None else float(now)
        nap_cfg = self.bridge.config.get("napcat") or {}
        if str(nap_cfg.get("mode") or "builtin") != "builtin":
            return ""
        if not bool(nap_cfg.get("auto_recover", True)):
            return ""
        if self._install_task_running() or (self.task is not None and not self.task.done()):
            return ""
        shell = self.find_shell_dir()
        if shell is None or self.find_qq() is None:
            return ""
        self._unpause_if_cooled(now)
        proc_alive = self._proc_alive()
        pid = self._read_pid()
        pid_alive = bool(pid and self._pid_alive(pid))
        running = proc_alive or pid_alive
        connected = bool(getattr(self.bridge.onebot, "connected", False))
        # 不管 WS 是否连着都扫一次本地日志，保证浏览器没开着面板时也能发现 [KickedOffLine]/离线日志
        self._scan_log()
        if connected:
            if self._offline_reason:
                # WS 还连着但日志/bot_offline 报告已离线：给 NapCat 自己的 Worker 重启留一点缓冲，超过 25 秒没恢复就接管
                if self._offline_since <= 0:
                    self._offline_since = now
                if now - self._offline_since < 25.0 or not self._recover_backoff_ok(now):
                    return ""
                return "kicked"
            self._offline_since = 0.0
            self._recover_attempts = 0
            self._recover_first_ts = 0.0
            self._recover_paused = False
            if running and not self._want_running():
                self._set_want_running(True)
            return ""
        # 账号风控安静期：30 分钟内看门狗不自动重启，避免反复登录腾讯服务器把风控越刷越重
        if time.time() < self._risk_ctrl_until:
            return ""
        if not running:
            if not self._want_running():
                return ""
            if not self._recover_backoff_ok(now):
                return ""
            return "process_dead"
        # 进程还在但 OneBot 没连上
        if self._launch_ts > 0 and (time.monotonic() - self._launch_ts) < 45:
            return ""
        if self._login_ok and (time.monotonic() - self._launch_ts) < 75:
            return ""
        if self._awaiting_qr:
            # 不再永久死等扫码：每 10 分钟自动重启重试一次快速登录/密码回退（密码 MD5 配好后基本不会再卡在扫码）
            self._offline_since = 0.0
            if not self._want_running():
                return ""
            if now - max(self._last_qr_retry_ts, self._last_recover_ts) < 600.0:
                return ""
            return "qr_stuck"
        if self._offline_since <= 0:
            self._offline_since = now
        threshold = 25.0 if self._offline_reason else 75.0
        if now - self._offline_since < threshold:
            return ""
        if not self._recover_backoff_ok(now):
            return ""
        return "kicked" if self._offline_reason else "stuck"

    def _kill_ws_port_occupants(self) -> None:
        """清理占用本机 OneBot WS 端口的残留进程，避免旧进程半死占着端口导致新 NapCat 绑定失败。"""
        if os.name != "nt":
            return
        _ok, port = self._ws_target()
        if port <= 0:
            return
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True,
                                 timeout=10, creationflags=CREATE_NO_WINDOW).stdout or ""
        except Exception:  # noqa: BLE001
            return
        pids = set()
        suffix = f":{port}"
        for ln in out.splitlines():
            parts = ln.split()
            if len(parts) >= 5 and parts[1].endswith(suffix) and parts[3].upper() == "LISTENING":
                try:
                    pid = int(parts[4])
                    if pid > 0 and pid != os.getpid():
                        pids.add(pid)
                except ValueError:
                    continue
        for pid in pids:
            self._kill_pid(pid)

    async def _recover_now(self, reason: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else float(now)
        is_qr_retry = reason == "qr_stuck"
        if is_qr_retry:
            self._last_qr_retry_ts = now
            self._last_recover_ts = now
            desc = "已停在扫码界面一段时间未登录"
            msg = f"QQ 机器人{desc}，正在自动重启并尝试快速登录/密码回退（若仍失败可在面板扫码）…"
            self.bridge.log_event("warn", msg)
        else:
            if not self._recover_backoff_ok(now):
                return False
            if self._recover_attempts <= 0:
                self._recover_first_ts = now
            self._recover_attempts += 1
            self._last_recover_ts = now
            desc = {
                "process_dead": "QQ 机器人进程已退出",
                "kicked": self._offline_reason or "QQ 被踢下线",
                "stuck": "OneBot 端口长时间无响应（可能 QQ 掉线）",
            }.get(reason, reason)
            self.bridge.log_event(
                "warn",
                f"检测到 QQ 机器人掉线（{desc}），正在自动重启并快速登录（第 {self._recover_attempts}/4 次）…",
            )
        # 先清理残留进程
        try:
            old_pid = self._read_pid()
            if self._proc is not None and self._proc.poll() is None:
                self._kill_tree(self._proc)
            if old_pid and self._pid_alive(old_pid):
                self._kill_pid(old_pid)
            self._proc = None
            self._kill_ws_port_occupants()
            try:
                self.pid_file().unlink()
            except OSError:
                pass
            await asyncio.sleep(1.5)
            ok = await self._launch_task()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.bridge.log_event("error", f"自动重启 QQ 机器人失败：{exc}")
            return False
        if ok:
            self._offline_since = 0.0
            self._offline_reason = ""
            self._online_bad_count = 0
            tip = "QQ 机器人已自动重启，正在用记住的 QQ 快速登录"
            tip += "（已配置密码 MD5，票据失效会自动密码回退）" if self.quick_password_md5() else "（登录态失效时面板会显示二维码）"
            self.bridge.log_event("napcat", tip)
            return True
        return False

    # ---------------- 日志 / 二维码 / WebUI 识别 ----------------

    @staticmethod
    def _tail_lines(path: Path, n: int) -> List[str]:
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 8192))
                data = f.read()
        except OSError:
            return []
        text = ANSI_RE.sub("", data.decode("utf-8", "replace")).replace("\r", "\n")
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        return lines[-n:] if n > 0 else lines

    @staticmethod
    def _normalize_webui_url(url: str) -> str:
        """把 NapCat 日志里的 `http://[::]:6099/...` / `http://0.0.0.0:6099/...` 换成浏览器能访问的本机地址。"""
        raw = str(url or "").strip()
        if not raw:
            return ""
        try:
            sp = urllib.parse.urlsplit(raw)
        except ValueError:
            return raw
        host = (sp.hostname or "").lower()
        if host in ("", "0.0.0.0", "::", "::0", "::1"):
            host = "127.0.0.1"
            netloc = f"{host}:{sp.port}" if sp.port else host
            return urllib.parse.urlunsplit((sp.scheme or "http", netloc, sp.path, sp.query, sp.fragment))
        if host == "localhost":
            return raw
        return raw

    @staticmethod
    def _login_error_from_text(text: str) -> str:
        """从 NapCat 日志里识别登录失败原因（没有则返回空串）。"""
        conflict = list(re.finditer(r"当前账号\s*[（(]?\s*(\d{5,12})?\s*[）)]?\s*已登录\s*[,，]\s*无法重复登录", text))
        if conflict:
            m = conflict[-1]
            qq = m.group(1) or ""
            who = f"QQ {qq} " if qq else "这个 QQ "
            return (f"{who}已经登录在另一个 QQ 客户端/机器人框架里，QQ 不允许同一个号同时登录两个，所以扫码后被拒绝。"
                    "解决：① 先彻底退出/停掉服务器上登着这个 QQ 的客户端或框架，再重新扫码；② 换一个 QQ 小号来扫码；"
                    "③ 如果那个已登录的框架本来就能用（其它 OneBot 框架），直接在下方「QQ 机器人账号绑定」里填它的 OneBot WebSocket 地址即可，不需要用这里的 NapCat。")
        fail = list(re.finditer(r"(?:Login Error\s*,\s*ErrInfo:\s*|登录失败\s*[：:]?\s*|快速登录失败\s*[：:]?\s*|二维码登录失败\s*[：:]?\s*)([^\r\n]{0,200})", text))
        if fail:
            for fm in reversed(fail):
                if "168" in fm.group(1) and ("风险" in fm.group(1) or "serverErrorCode" in fm.group(1)) or "近期存在安全风险" in fm.group(1) or "恢复账号使用" in fm.group(1):
                    return "QQ 账号被腾讯风控限制（serverErrorCode 168：近期存在安全风险，部分功能受限）"
            detail = fail[-1].group(1).strip(" \t\"'")
            return "NapCat 登录失败" + (f"：{detail[:140]}" if detail else "（请查看下方 NapCat 日志）")
        return ""

    def _scan_login_state(self, text: str) -> None:
        ok_keys = ("已通知主进程登录成功", "Worker进程已登录成功", "自动快速登录成功", "密码回退登录成功",
                   "自动密码回退登录成功", "二维码登录成功", "login-success")
        ok_pos = max((text.rfind(k) for k in ok_keys), default=-1)
        err_msg = self._login_error_from_text(text)
        err_pos = -1
        if err_msg:
            # 取最后一条登录错误出现的位置，和成功位置比较（日志是追加的）
            pats = (r"当前账号\s*[（(]?\s*\d{5,12}?\s*[）)]?\s*已登录\s*[,，]\s*无法重复登录",
                    r"(?:Login Error\s*,\s*ErrInfo:\s*|登录失败\s*[：:]?\s*|快速登录失败\s*[：:]?\s*|二维码登录失败\s*[：:]?\s*)")
            for pat in pats:
                for m in re.finditer(pat, text):
                    if m.start() > err_pos:
                        err_pos = m.start()
        qfail = list(re.finditer(r"(?:快速登录失败|自动快速登录失败|quick login fail)", text, re.I))
        qfail_pos = qfail[-1].start() if qfail else -1
        qfail_end = qfail[-1].end() if qfail else -1
        # NapCat 打印了登录二维码 => 当前处于“等待扫码”状态（即使日志前面有过旧的登录成功记录）
        qr = list(re.finditer(r"二维码解码URL|qrcode\.png|获取登录二维码|登录二维码", text))
        qr_pos = qr[-1].start() if qr else -1
        # 是否出现过（早于登录成功的）快速登录失败
        quick_failed = qfail_pos >= 0 and qfail_pos > ok_pos
        # 真正的登录错误；快速登录失败不算致命（NapCat 会自动回退到二维码）
        fatal = ""
        if err_msg and err_pos >= 0:
            if qfail_pos >= 0 and qfail_pos <= err_pos <= qfail_end + 2:
                fatal = ""
            else:
                fatal = err_msg
        # 被踢下线 / 离线 / 登录失效等日志：在最后一次登录成功之后出现则记为掉线原因
        offline_pats = (
            r"\[KickedOffLine\]\s*([^\r\n]{0,160})",
            r"\[SelfOffline\][^\r\n]{0,120}",
            r"账号状态变更为离线[^\r\n]{0,80}",
            r"(?:账号已离线|已离线|被踢下线)[^\r\n]{0,120}",
            r"登录服务重启失败[^\r\n]{0,120}",
            r"(?:登录态|令牌|token)[^\r\n]{0,40}(?:失效|过期|expired)[^\r\n]{0,40}",
        )
        offline_reason = ""
        offline_pos = -1
        for op in offline_pats:
            for om in re.finditer(op, text, re.I):
                if om.start() > offline_pos:
                    offline_pos = om.start()
                    offline_reason = re.sub(r"\s+", " ", om.group(0)).strip()[:140]
        # 密码回退登录若触发腾讯滑块验证码 / 新设备验证，NapCat 会在日志给出验证链接；提取出来给面板一键打开
        vurl = ""
        vpos = -1
        for vpat in (r"proofWaterUrl[\"'\s:=]+(https?://[^\s\"'<>\\]+)",
                     r"jumpUrl[\"'\s:=]+(https?://[^\s\"'<>\\]+)",
                     r"(?:密码回退[^\r\n]{0,30}(?:验证|验证码)[^\r\n]{0,80}?)(https?://[^\s\"'<>]+)"):
            for vm in re.finditer(vpat, text):
                if vm.start() > vpos:
                    vpos = vm.start()
                    vurl = vm.group(1).rstrip(".,;)'\"")
        if ok_pos >= 0 and ok_pos > vpos:
            self._verify_url = ""
        elif vpos >= 0 and vpos > qr_pos:
            self._verify_url = vurl

        # 腾讯账号级风控（错误码 168 / 近期存在安全风险）：不是程序故障，重装/频繁重启只会加重风控
        risk_pos = -1
        for rm in re.finditer(r"近期存在安全风险|恢复账号使用|serverErrorCode[\"'\s:=]+168", text):
            risk_pos = max(risk_pos, rm.start())
        risk_ctrl = risk_pos >= 0 and risk_pos > ok_pos
        if risk_ctrl:
            self._risk_ctrl_until = time.time() + 1800.0
            self._login_error = ("QQ 账号被腾讯风控限制（错误码 168：近期存在安全风险，部分功能受限）。"
                                 "这是腾讯对该 QQ 号的限制，重装 NapCat 没用；请用手机 QQ 登录该号按提示解除限制。")
            self._login_ok = False
        elif ok_pos >= 0 and ok_pos > max(err_pos, qr_pos):
            self._risk_ctrl_until = 0.0
            self._login_error = ""
            self._login_error = ""
            self._login_ok = True
            self._quick_login_failed = False
            self._awaiting_qr = False
            self._offline_reason = ""
        elif fatal:
            self._login_error = fatal
            self._login_ok = False
            self._awaiting_qr = qr_pos >= 0 and qr_pos > ok_pos
        elif qr_pos >= 0 and qr_pos > ok_pos:
            self._login_error = ""
            self._login_ok = False
            self._quick_login_failed = quick_failed
            self._awaiting_qr = True
        elif quick_failed:
            self._login_error = ""
            self._login_ok = False
            self._quick_login_failed = True
        if offline_pos >= 0 and offline_pos > max(ok_pos, qr_pos):
            if offline_reason.startswith("[KickedOffLine]"):
                offline_reason = "QQ 被踢下线：" + offline_reason[len("[KickedOffLine]"):].strip(" []")
            self._offline_reason = offline_reason
        elif ok_pos >= 0 and ok_pos > offline_pos:
            self._offline_reason = ""

    def _scan_log(self) -> None:
        now = time.monotonic()
        if now - self._last_log_scan < 1.5:
            return
        self._last_log_scan = now
        for path in (self.log_dir() / "napcat.log", self.log_dir() / "installer.log"):
            if not path.exists():
                continue
            try:
                with open(path, "rb") as f:
                    f.seek(0, os.SEEK_END)
                    size = f.tell()
                    f.seek(max(0, size - 262144))
                    text = ANSI_RE.sub("", f.read().decode("utf-8", "replace"))
            except OSError:
                continue
            matches = list(re.finditer(r"WebUi User Panel Url:\s*(https?://[^\s\"'<>]+)", text))
            if matches:
                url = self._normalize_webui_url(matches[-1].group(1).rstrip(".,;)"))
                if url != self._webui_url:
                    self._webui_url = url
            if path.name == "napcat.log":
                self._scan_login_state(text)

    def _resolve_webui_url(self) -> str:
        if self._webui_url:
            return self._normalize_webui_url(self._webui_url)
        shell = self.find_shell_dir()
        if shell is None:
            return ""
        for d in self._config_dirs(shell):
            p = d / "webui.json"
            if not p.exists():
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and data.get("token"):
                    host = str(data.get("host") or "127.0.0.1")
                    if host in ("0.0.0.0", "::", "::0", ""):
                        host = "127.0.0.1"
                    port = int(data.get("port") or 6099)
                    return f"http://{host}:{port}/webui?token={data['token']}"
            except Exception:  # noqa: BLE001
                continue
        return ""

    def _qrcode_data_url(self, shell: Optional[Path]) -> str:
        if shell is None:
            return ""
        paths: List[Path] = []
        for pat in ("cache/qrcode*.png", "cache/*.png", "napcat/cache/*.png", "qrcode*.png"):
            try:
                paths.extend(p for p in shell.glob(pat) if p.is_file())
            except OSError:
                continue
        now = time.time()
        newest: Optional[Tuple[float, int, Path]] = None
        for p in paths:
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_size > 200 and now - st.st_mtime <= 15 * 60:
                if newest is None or st.st_mtime > newest[0]:
                    newest = (st.st_mtime, st.st_size, p)
        if newest is None:
            return ""
        key = (str(newest[2]), newest[0], newest[1])
        if key != self._qr_cache_key:
            try:
                data = base64.b64encode(newest[2].read_bytes()).decode("ascii")
            except OSError:
                return ""
            self._qr_cache_key = key
            self._qr_cache_val = "data:image/png;base64," + data
        return self._qr_cache_val

    # ---------------- 状态汇总（供 API / 面板） ----------------

    def status(self) -> Dict[str, Any]:
        install_dir = self.install_dir()
        shell = self.find_shell_dir()
        installed = shell is not None
        meta = self._load_meta() if installed else {}
        busy = self._install_task_running()
        _local, ws_port = self._ws_target()
        running = self._proc_alive() or (installed and (self._port_open(ws_port) or self._port_open(6099)))
        connected = bool(getattr(self.bridge.onebot, "connected", False))
        qq_path = self.find_qq()
        self._scan_log()
        login_error = self._login_error
        login_ok = False
        if running and not connected and not login_error:
            if self._login_ok:
                login_ok = True
            else:
                # 登录成功后 NapCat 才会生成 onebot11_<QQ号>.json（基于我们的 onebot11.json 模板）
                shell_dir = shell
                if shell_dir is not None and self._proc is not None and self._launch_wall_ts > 0:
                    try:
                        for d in self._config_dirs(shell_dir):
                            try:
                                for cfgp in d.glob("onebot11_[0-9]*.json"):
                                    if cfgp.stat().st_mtime >= self._launch_wall_ts - 0.5:
                                        login_ok = True
                                        break
                            except OSError:
                                pass
                            if login_ok:
                                break
                    except OSError:
                        pass

        phase = str(self.state.get("phase") or "idle")
        message = str(self.state.get("message") or "")
        error_out = str(self.state.get("error") or "")
        if not busy:
            if connected:
                phase = "connected"
            elif running and login_error:
                phase = "error"
                message = "QQ 登录没有成功"
                error_out = login_error
                if time.time() < self._risk_ctrl_until:
                    message = ("账号触发了腾讯安全风控，机器人已进入 30 分钟安静期（暂停自动重启，防止频繁登录加重限制）。"
                               "解除方法：① 在手机上安装/打开最新版「手机 QQ」并登录机器人这个 QQ 号；"
                               "② 按 QQ 弹出的提示完成安全验证/解除限制（恢复账号使用）；"
                               "③ 确认手机 QQ 上提示已恢复正常后，回到这里点下方「重试启动」，再用手机 QQ 扫码登录。"
                               "注意：解除前不要再点「重新下载 QQ 机器人」或频繁点「重试启动」。")
            elif running and login_ok:
                phase = "logged_in"
                if self._proc is None:
                    # 机器人是上次打开 CrossChat 时保留下来的、仍在后台运行，正在连回它
                    message = "检测到 QQ 机器人已在后台运行并已登录，正在连接它的 OneBot 服务…几秒内会自动变成「已连接」。"
                else:
                    message = ("QQ 已经扫码登录成功，但跨服机器人还没连上 OneBot。"
                               "常见原因：3001 端口被其它 QQ 机器人/框架占用，或 OneBot 配置没有生效。"
                               "请看下面日志，或在「高级选项」里停止后重新启动 QQ 机器人。")
            elif running:
                phase = "waiting_login"
                _qlq = self.effective_quick_login_qq(shell)
                _has_pw = bool(self.quick_password_md5())
                if self._verify_url:
                    message = ("密码自动重登触发了腾讯安全验证（滑块/新设备验证），点下面「去验证」按钮在网页完成一次验证即可，不用扫码；"
                               "验证通过后会自动登录。")
                elif self._awaiting_qr and not _has_pw:
                    message = ("程序只记住了你的 QQ 号，并没有保存密码；这次掉线把本地免扫码登录票据也作废了，所以只能重新扫码。"
                               "想以后掉线免扫码自动重登：扫码登录成功后，到下方「高级选项 → 密码回退登录」直接填入 QQ 密码保存。"
                               "（电脑版 QQ 不要同时登同一个号）")
                elif self._awaiting_qr and self._quick_login_failed:
                    message = ("快速登录票据已失效，且已配置的密码回退未能直接登录（可能密码已修改，或触发了安全验证）。"
                               "请检查高级选项里填的密码是否正确，或用手机 QQ 扫下方二维码登录。")
                elif self._awaiting_qr:
                    message = ("请用手机 QQ 扫描下面的二维码登录（登录成功后会记住这个 QQ，本地票据有效期间重启 CrossChat 免扫码）。"
                               "注意电脑版 QQ 上不要同时登同一个号。")
                elif self._quick_login_failed:
                    message = (f"上次记住的 QQ {_qlq} 自动登录没成功（可能登录态过期，或这个 QQ 正在桌面 QQ 上登录）。"
                               "请直接用手机 QQ 扫下面的二维码登录一次；登录成功后会自动重新记住，下次又能免扫码。")
                elif _qlq:
                    message = (f"正在用上次记住的 QQ {_qlq} 自动快速登录（免扫码）…"
                               "如果十几秒后还停在这里，直接用手机 QQ 扫下面的二维码登录即可。")
            elif phase == "error":
                pass
            elif installed and qq_path is None:
                phase = "need_qq"
            elif installed:
                # 刚点启动的十几秒里 QQ / NapCat 还在初始化、端口尚未监听，先保持「正在启动/等待扫码」状态
                if phase in ("launching", "waiting_login") and (time.monotonic() - self._launch_ts) < 25:
                    pass
                else:
                    phase = "installed"
            else:
                phase = "idle"
        if phase == "need_qq":
            message = ("QQ 机器人程序已准备好，还差最后一步：电脑上还没有安装 QQ。"
                       "请在下面自己下载并安装电脑版 QQ（一路点「下一步」即可），装好后回到这里点「我已装好 QQ，继续」。")

        qrcode = ""
        if shell is not None and not connected and (running or busy or phase in ("waiting_login", "launching")):
            qrcode = self._qrcode_data_url(shell)

        log_tail: List[str] = []
        bundled = self.bundled_zip()
        if busy or phase in ("error", "waiting_login", "launching", "installing", "logged_in"):
            for name in ("napcat.log", "installer.log"):
                p = self.log_dir() / name
                if p.exists():
                    log_tail = self._tail_lines(p, 8)
        result = {
            "phase": phase,
            "message": message,
            "detail": str(self.state.get("detail") or ""),
            "error": error_out,
            "percent": float(self.state.get("percent") or 0.0) if busy else 0.0,
            "downloaded": int(self.state.get("downloaded") or 0) if busy else 0,
            "total": int(self.state.get("total") or 0) if busy else 0,
            "speed": float(self.state.get("speed") or 0.0) if busy else 0.0,
            "installed": installed,
            "qq_installed": qq_path is not None,
            "qq_path": str(qq_path or ""),
            "running": bool(running),
            "connected": connected,
            "busy": bool(busy),
            "version": str(meta.get("tag") or ""),
            "source": str(meta.get("repo") or ""),
            "asset": str(meta.get("asset") or ""),
            "install_dir": str(install_dir),
            "qrcode": qrcode,
            "webui_url": self._resolve_webui_url(),
            "verify_url": self._verify_url,
            "has_password_md5": bool(self.quick_password_md5()),
            "log": log_tail,
            "selected_source": str(self.bridge.config.get("napcat", {}).get("source") or "auto"),
            "sources": self.sources_view(),
            "bundled": bundled is not None,
            "bundled_name": bundled.name if bundled else "",
            "mode": str(self.bridge.config.get("napcat", {}).get("mode") or "builtin"),
            "quick_login_qq": self.effective_quick_login_qq(shell),
            "quick_login_failed": bool(self._quick_login_failed),
            "awaiting_qr": bool(self._awaiting_qr),
            "auto_recover": bool((self.bridge.config.get("napcat") or {}).get("auto_recover", True)),
            "recover_attempts": int(self._recover_attempts),
            "recover_paused": bool(self._recover_paused),
            "offline_reason": str(self._offline_reason or ""),
        }
        # 接入方式二：使用服务器上已经登录好的 QQ 机器人框架（OneBot v11 WS），不装/不启动自带 NapCat、不扫码
        if result["mode"] == "existing":
            result.update({
                "phase": "external",
                "connected": bool(connected),
                "busy": False,
                "error": "",
                "qrcode": "",
                "log": [],
                "message": ("" if connected else
                            "还没有连接到你现有的 QQ 机器人框架。请在下面填写它的 OneBot WebSocket 地址/Token/群号"
                            "（或点「检测本机已登录的 QQ 机器人」自动查找），保存后即可；不需要自带 NapCat、不需要扫码。"),
            })
        return result

    async def close(self) -> None:
        watch = self._watch_task
        self._watch_task = None
        if watch is not None and not watch.done():
            watch.cancel()
            try:
                await watch
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        task = self.task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self.task = None
        # 退出/更新 CrossChat 时默认不再结束 QQ 机器人：让它继续在线，下次打开几秒内自动连回，
        # 不会被要求重新扫码或重新登录。需要停掉机器人可在面板点「停止 QQ 机器人」。
        # （确实想在退出时一并关掉，可在 config.json 的 napcat.keep_alive_on_exit 改成 false）
        proc = self._proc
        if proc is not None and proc.poll() is None:
            if bool(self.bridge.config.get("napcat", {}).get("keep_alive_on_exit", True)):
                self.bridge.log_event("napcat", "CrossChat 退出：QQ 机器人继续在后台运行，下次打开会自动连上（需要停止可在面板点「停止 QQ 机器人」）")
            else:
                try:
                    self.stop()
                except Exception:  # noqa: BLE001
                    pass


# ---------------------------------------------------------------------------
#  SnowLuma 一键部署（低风控：接管官方 QQ 客户端会话转 OneBot v11，CrossChat 免费接入）
# ---------------------------------------------------------------------------

SNOWLUMA_VERSION = "2.4.2"
SNOWLUMA_ZIP_NAME = f"SnowLuma-v{SNOWLUMA_VERSION}-win-x64.zip"
SNOWLUMA_RELEASE_URL = (
    f"https://github.com/TomyJan/SnowLuma/releases/download/v{SNOWLUMA_VERSION}/{SNOWLUMA_ZIP_NAME}"
)
SNOWLUMA_API_ASSET_URL = "https://api.github.com/repos/TomyJan/SnowLuma/releases/assets/727767787"
SNOWLUMA_ZIP_SIZE = 43361462
SNOWLUMA_ZIP_SHA256 = "0912926c5e73260f35b000278a8658493fc9452f36782c32fa86f0e825bad81a"
SNOWLUMA_DEFAULT_MIRRORS = ["https://gh-proxy.com/", "https://ghproxy.net/", "https://ghfast.top/"]


def _sl_endpoints_from_config(raw: Any, uin: str = "", source: str = "") -> List[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return []
    nets = raw.get("networks") if isinstance(raw.get("networks"), dict) else raw
    ws_list = nets.get("wsServers") if isinstance(nets, dict) else None
    if not isinstance(ws_list, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in ws_list:
        if not isinstance(item, dict) or item.get("enabled") is False:
            continue
        if str(item.get("role") or "Universal").strip().lower() == "api":
            continue
        try:
            port = int(item.get("port") or 0)
        except (TypeError, ValueError):
            continue
        if port <= 0:
            continue
        host = str(item.get("host") or "127.0.0.1").strip() or "127.0.0.1"
        if host in ("0.0.0.0", "::", "*"):
            host = "127.0.0.1"
        p = str(item.get("path") or "/").strip() or "/"
        if not p.startswith("/"):
            p = "/" + p
        out.append({
            "ws_url": f"ws://{host}:{port}{'' if p == '/' else p}",
            "port": port,
            "access_token": str(item.get("accessToken") or item.get("access_token") or "").strip(),
            "uin": str(uin or ""),
            "name": str(item.get("name") or "ws-default"),
            "source": source,
        })
    return out


def read_snowluma_ws_endpoints(root: Path) -> List[Dict[str, Any]]:
    """只读解析 SnowLuma 目录 config/onebot.json 与 config/onebot_<uin>.json 中的 WS 服务端配置（不修改任何文件）。"""
    cfg_dir = Path(root) / "config"
    if not cfg_dir.is_dir():
        return []
    files: List[Path] = []
    try:
        g = cfg_dir / "onebot.json"
        if g.is_file():
            files.append(g)
        files.extend(sorted(cfg_dir.glob("onebot_*.json"), key=lambda p: p.name))
    except OSError:
        return []
    by_name: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for f in files:
        try:
            raw = json.loads(f.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            continue
        m = re.fullmatch(r"onebot_(\d+)\.json", f.name, flags=re.I)
        uin = m.group(1) if m else ""
        for ep in _sl_endpoints_from_config(raw, uin, f.name):
            key = str(ep["name"]) + "@" + str(ep["port"])
            if key not in by_name:
                order.append(key)
            by_name[key] = ep
    return [by_name[k] for k in order]


def discover_snowluma_roots(extra_dir: str = "") -> List[Path]:
    """查找本机可能的 SnowLuma 运行目录（用于「已有框架」自动探测其 WS 端口和 Token）。"""
    roots: List[Path] = []

    def add(d: Any) -> None:
        try:
            p = Path(str(d)).expanduser()
            if p not in roots and (p / "index.mjs").is_file() and (p / "native").is_dir():
                roots.append(p)
        except OSError:
            pass

    for cand in [BASE_DIR / "snowluma", BASE_DIR / "SnowLuma", BASE_DIR.parent / "SnowLuma"]:
        add(cand)
        try:
            if cand.is_dir():
                for sub in cand.iterdir():
                    if sub.is_dir():
                        add(sub)
        except OSError:
            pass
    for drive in ("D:", "C:"):
        try:
            droot = Path(drive + "/")
            if not droot.is_dir():
                continue
            for p in droot.iterdir():
                if p.is_dir() and "snowluma" in p.name.lower():
                    add(p)
                    for sub in p.iterdir():
                        if sub.is_dir() and sub.name.lower() != "config":
                            add(sub)
        except OSError:
            pass
    if extra_dir:
        add(extra_dir)
    # 正在运行的 node.exe（ExecutablePath 就在 SnowLuma 目录下）
    if os.name == "nt":
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process -Filter \"Name = 'node.exe'\" "
                 "| ForEach-Object { $_.ExecutablePath }"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW, timeout=8,
            )
            for line in r.stdout.decode("utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.lower().endswith("node.exe"):
                    add(Path(line).parent)
        except Exception:  # noqa: BLE001
            pass
    return roots


class SnowLumaManager:
    """一键部署/启动官方原版 SnowLuma，并自动接管已登录的官方 QQ、自动同步 OneBot WS 地址与 Token。"""

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self.task: Optional[asyncio.Task] = None
        self._watch_task: Optional[asyncio.Task] = None
        self._proc: Optional[subprocess.Popen] = None
        self.state: Dict[str, Any] = {
            "phase": "idle", "message": "", "detail": "", "error": "",
            "percent": 0.0, "downloaded": 0, "total": 0, "speed": 0.0,
        }
        self._webui_token = ""
        self._procs_info: List[Dict[str, Any]] = []
        self._api_ws_endpoints: List[Dict[str, Any]] = []
        self._last_api_ts = 0.0
        self._last_sync_ts = 0.0
        self._last_recover_ts = 0.0
        self._recover_first_ts = 0.0
        self._recover_attempts = 0
        self._attach_tried: Dict[int, float] = {}
        self._qq_running = False
        self._sl_ws_url = ""
        self._sl_uins: List[str] = []
        self._bundled_cache: Optional[Tuple[float, Optional[Path]]] = None

    # ---------------- 配置与路径 ----------------

    def cfg(self) -> Dict[str, Any]:
        return self.bridge.config.get("snowluma") or {}

    def install_dir(self) -> Path:
        raw = str(self.cfg().get("install_dir") or "").strip()
        if raw:
            try:
                return Path(raw).expanduser().resolve()
            except OSError:
                return Path(raw).expanduser()
        return BASE_DIR / "snowluma"

    def log_dir(self) -> Path:
        return self.install_dir() / "logs"

    def pid_file(self) -> Path:
        return self.install_dir() / "snowluma.pid"

    def keep_running_file(self) -> Path:
        return self.install_dir() / "snowluma.keep_running"

    def webui_port(self) -> int:
        return int(self.cfg().get("webui_port") or 5099)

    def webui_url(self) -> str:
        return f"http://127.0.0.1:{self.webui_port()}"

    def _set_want_running(self, want: bool) -> None:
        try:
            p = self.keep_running_file()
            if want:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(int(time.time())), encoding="utf-8")
            elif p.exists():
                p.unlink()
        except OSError:
            pass

    def _want_running(self) -> bool:
        try:
            return self.keep_running_file().exists()
        except OSError:
            return False

    def _set(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if v is not None:
                self.state[k] = v

    def _ensure_webui_password(self) -> str:
        pwd = str(self.cfg().get("webui_password") or "").strip()
        if len(pwd) < 10:
            # 满足长度/大小写/数字/特殊符号规则；只保存在本机 config.json 并传给 SnowLuma 环境变量
            pwd = "Sl@" + uuid.uuid4().hex[:16] + "aA1"
            self.bridge.config.setdefault("snowluma", {})["webui_password"] = pwd
            try:
                save_config(self.bridge.config_path, self.bridge.config)
            except OSError:
                pass
        return pwd

    def find_root(self) -> Optional[Path]:
        d = self.install_dir()
        try:
            if (d / "index.mjs").is_file() and (d / "node.exe").is_file():
                return d
            if d.is_dir():
                for sub in sorted(d.iterdir(), key=lambda p: p.name):
                    if sub.is_dir() and (sub / "index.mjs").is_file() and (sub / "node.exe").is_file():
                        return sub
        except OSError:
            pass
        return None

    def has_install(self) -> bool:
        return self.find_root() is not None

    def _is_valid_sl_zip(self, path: Path) -> bool:
        try:
            if not path.is_file() or not zipfile.is_zipfile(path):
                return False
            with zipfile.ZipFile(path) as z:
                names = [n.replace("\\", "/") for n in z.namelist()]
            has_entry = any(n == "index.mjs" or n.endswith("/index.mjs") for n in names)
            has_native = any("native/snowluma-win32-x64.node" in n for n in names)
            return bool(has_entry and has_native)
        except Exception:  # noqa: BLE001
            return False

    def _verify_official_zip(self, path: Path) -> bool:
        try:
            if path.stat().st_size != SNOWLUMA_ZIP_SIZE or not self._is_valid_sl_zip(path):
                return False
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            return h.hexdigest() == SNOWLUMA_ZIP_SHA256
        except Exception:  # noqa: BLE001
            return False

    def bundled_zip(self) -> Optional[Path]:
        """查找本地已有的官方完整包（放在 exe 旁、frameworks/ 或下载缓存目录均可），有就不联网下载。"""
        if self._bundled_cache and time.monotonic() - self._bundled_cache[0] < 20:
            return self._bundled_cache[1]
        found: Optional[Path] = None
        dirs: List[Path] = []
        for d in (BASE_DIR / "frameworks", BASE_DIR, self.install_dir() / "downloads",
                  self.install_dir(), BASE_DIR / "downloads"):
            if d not in dirs:
                dirs.append(d)
        for d in dirs:
            try:
                if not d.is_dir():
                    continue
                for p in sorted(d.iterdir(), key=lambda x: x.name.lower()):
                    nm = p.name.lower()
                    if not nm.endswith(".zip") or "snowluma" not in nm or "-lite" in nm:
                        continue
                    if self._is_valid_sl_zip(p):
                        found = p
                        break
            except OSError:
                continue
            if found is not None:
                break
        self._bundled_cache = (time.monotonic(), found)
        return found

    # ---------------- 进程启停 ----------------

    def _proc_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _tracked_alive(self) -> bool:
        if self._proc_alive():
            return True
        try:
            pid = int(self.pid_file().read_text(encoding="utf-8").strip())
        except Exception:  # noqa: BLE001
            pid = 0
        return bool(pid and self.bridge.napcat._pid_alive(pid))

    def _kill_tracked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self.bridge.napcat._kill_tree(self._proc)
        self._proc = None
        pid = 0
        try:
            pid = int(self.pid_file().read_text(encoding="utf-8").strip())
        except Exception:  # noqa: BLE001
            pid = 0
        if pid and pid != os.getpid() and self.bridge.napcat._pid_alive(pid) and os.name == "nt":
            # 安全校验：PID 文件对应的进程必须是 node.exe，避免 PID 被系统复用后误杀其它进程
            try:
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     f"(Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue).ProcessName"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW, timeout=5,
                )
                pname = r.stdout.decode("utf-8", errors="ignore").strip().lower()
                if pname != "node":
                    pid = 0
            except Exception:  # noqa: BLE001
                pid = 0
        if pid and self.bridge.napcat._pid_alive(pid):
            self.bridge.napcat._kill_pid(pid)
        try:
            self.pid_file().unlink(missing_ok=True)
        except OSError:
            pass

    def _start_process(self) -> subprocess.Popen:
        root = self.find_root()
        if root is None:
            raise RuntimeError("SnowLuma 尚未安装或解压不完整")
        pwd = self._ensure_webui_password()
        env = os.environ.copy()
        env.update({
            "SNOWLUMA_ACCEPT_EULA": "1",
            "SNOWLUMA_ACCEPT_PRIVACY": "1",
            "SNOWLUMA_WEBUI_HOST": "127.0.0.1",
            "SNOWLUMA_WEBUI_PORT": str(self.webui_port()),
            "SNOWLUMA_WEBUI_BOOTSTRAP_PASSWORD": pwd,
            "SNOWLUMA_HOOK_AUTOLOAD": "1" if bool(self.cfg().get("auto_attach", True)) else "0",
            # 关闭自动更新检查：服务器无代理，避免每次启动请求 GitHub 超时
            "SNOWLUMA_UPDATE_CHECK": "0",
        })
        ws_port = int(self.cfg().get("ws_port") or 3001)
        if ws_port != 3001:
            env["SNOWLUMA_ONEBOT_WS_PORT"] = str(ws_port)
        logs = self.log_dir()
        logs.mkdir(parents=True, exist_ok=True)
        log_path = logs / "snowluma-console.log"
        try:
            if log_path.is_file() and log_path.stat().st_size > 0:
                os.replace(str(log_path), str(logs / "snowluma-console.prev.log"))
        except OSError:
            pass
        out = open(log_path, "wb")
        try:
            kwargs: Dict[str, Any] = {"cwd": str(root), "env": env, "stdin": subprocess.DEVNULL,
                                      "stdout": out, "stderr": subprocess.STDOUT}
            if os.name == "nt":
                kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            proc = subprocess.Popen([str(root / "node.exe"), str(root / "index.mjs")], **kwargs)
        finally:
            try:
                out.close()
            except Exception:  # noqa: BLE001
                pass
        self._proc = proc
        self._set_want_running(True)
        try:
            self.pid_file().write_text(str(proc.pid), encoding="utf-8")
        except OSError:
            pass
        self._recover_attempts = 0
        self._recover_first_ts = 0.0
        self._webui_token = ""
        self.state.update({"phase": "starting", "message": "SnowLuma 已启动，正在等待管理后台就绪…",
                           "error": "", "detail": ""})
        self.bridge.log_event("napcat", "SnowLuma 已启动（自动接管官方 QQ 模式），等待管理后台就绪")
        return proc

    def start_launch(self) -> Tuple[bool, str]:
        if self._install_task_running():
            return False, "正在安装中，请稍候"
        if not self.has_install():
            return False, "还没有安装 SnowLuma，请先点「一键部署 SnowLuma」"
        # 释放 3001 端口并避免自带 NapCat 与 SnowLuma 同时互顶 QQ
        try:
            self.bridge.napcat.stop()
        except Exception:  # noqa: BLE001
            pass
        self._kill_tracked()
        if self.bridge.napcat._port_open(self.webui_port(), timeout=0.3):
            return False, f"端口 {self.webui_port()} 已被其它程序占用（可能是另一个 SnowLuma 正在运行，请先退出它或改用其它 webui_port）"
        try:
            self._start_process()
        except Exception as exc:  # noqa: BLE001
            return False, f"启动 SnowLuma 失败：{exc}"
        if self.bridge.session is not None:
            asyncio.create_task(self._tick_once())
        return True, "SnowLuma 正在启动"

    def stop(self) -> Tuple[bool, str]:
        if self._install_task_running():
            return False, "正在安装中，请稍候"
        self._set_want_running(False)
        self._kill_tracked()
        self._webui_token = ""
        self._procs_info = []
        self.state.update({"phase": "stopped" if self.has_install() else "idle",
                           "message": "", "detail": "", "error": ""})
        self.bridge.log_event("napcat", "已停止 SnowLuma（官方 QQ 客户端不受影响，仍可正常在线）")
        return True, "已停止 SnowLuma"

    def open_qq(self) -> Tuple[bool, str]:
        qq = self.bridge.napcat.find_qq()
        if qq is None:
            return False, "还没有检测到电脑版官方 QQ。请先在服务器上安装官方 QQ（https://im.qq.com/），装好后回来再点「启动官方 QQ」"
        try:
            if os.name == "nt":
                os.startfile(str(qq))  # type: ignore[attr-defined]
            else:
                subprocess.Popen([str(qq)], cwd=str(qq.parent))
            return True, f"已在服务器桌面打开官方 QQ（{qq}）。请在该 QQ 窗口扫码登录并保持它运行，SnowLuma 会自动接管"
        except Exception as exc:  # noqa: BLE001
            return False, f"打开 QQ 失败：{exc}"

    # ---------------- 一键部署 ----------------

    def _install_task_running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start_deploy(self, force: bool = False, accept_eula: bool = False) -> bool:
        if self._install_task_running():
            return False
        if not (accept_eula or bool(self.cfg().get("accept_eula"))):
            raise ValueError("请先勾选「我已阅读并同意 SnowLuma EULA 与隐私政策（非商业自托管使用）」")
        self.bridge.config.setdefault("snowluma", {})["accept_eula"] = True
        # 自动切到 SnowLuma 接入方式并关掉自带 NapCat，用户不用再去底部重复点保存
        self.bridge.config.setdefault("napcat", {})["mode"] = "snowluma"
        try:
            save_config(self.bridge.config_path, self.bridge.config)
        except OSError:
            pass
        self._set(phase="checking", message="准备部署 SnowLuma（优先使用国内镜像源下载）…",
                  detail="", error="", percent=0.0, downloaded=0, total=0, speed=0.0)
        self.task = asyncio.create_task(self._deploy_safe(bool(force)))
        return True

    async def _deploy_safe(self, force: bool) -> None:
        try:
            await self._deploy_task(force)
        except asyncio.CancelledError:
            self._set(phase="stopped", message="已取消部署")
            raise
        except Exception as exc:  # noqa: BLE001
            self._set(phase="error", error=str(exc), message="SnowLuma 部署失败")
            self.bridge.log_event("error", f"SnowLuma 部署失败：{exc}")
        finally:
            self.task = None

    async def _download_one(self, href: str, tmp: Path, label: str) -> None:
        session = self.bridge.session
        if session is None:
            raise RuntimeError("机器人尚未就绪")
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=30)
        headers = {"User-Agent": "CrossChat-Bot"}
        if "api.github.com" in href.lower():
            headers["Accept"] = "application/octet-stream"
        self._set(percent=0.0, downloaded=0, total=SNOWLUMA_ZIP_SIZE, speed=0.0,
                  detail="优先走国内镜像，失败自动换线路")
        async with session.get(href, timeout=timeout, headers=headers) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            try:
                total = int(resp.headers.get("Content-Length") or SNOWLUMA_ZIP_SIZE)
            except ValueError:
                total = SNOWLUMA_ZIP_SIZE
            done = 0
            last_t = time.monotonic()
            last_b = 0
            start_t = last_t
            with open(tmp, "wb") as f:
                async for chunk in resp.content.iter_chunked(65536):
                    if time.monotonic() - start_t > 240:
                        raise RuntimeError("该线路下载超过 4 分钟未完成，自动换下一个镜像源")
                    f.write(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if now - last_t >= 0.3:
                        speed = (done - last_b) / max(1e-3, now - last_t)
                        last_t, last_b = now, done
                        self._set(percent=round(min(100.0, done * 100.0 / max(1, total)), 1),
                                  downloaded=done, total=total, speed=speed,
                                  message=f"正在通过 {label} 下载 SnowLuma 完整包（内置 Node.js）…",
                                  detail=f"已下 {_fmt_mb(done)} / {_fmt_mb(total)} MB · {_fmt_mb(speed)} MB/s")
        if done < 1024 * 1024 or not self._is_valid_sl_zip(tmp):
            raise RuntimeError("下载到的不是有效的 SnowLuma 完整包 zip")
        if done != SNOWLUMA_ZIP_SIZE:
            self.bridge.log_event("napcat", f"SnowLuma：{label} 下载大小与官方不同（{done} 字节），继续做完整性校验")

    async def _download_official(self, dest: Path) -> None:
        mirrors = self.cfg().get("mirrors") or SNOWLUMA_DEFAULT_MIRRORS
        hrefs: List[Tuple[str, str]] = []
        for m in mirrors:
            ms = str(m).strip()
            if ms:
                hrefs.append((f"镜像 {urllib.parse.urlsplit(ms).netloc or ms}", ms.rstrip("/") + "/" + SNOWLUMA_RELEASE_URL))
        hrefs.append(("GitHub API 官方资产直连", SNOWLUMA_API_ASSET_URL))
        hrefs.append(("GitHub 官方原地址", SNOWLUMA_RELEASE_URL))
        tmp = dest.with_name(dest.name + ".part")
        errs: List[str] = []
        for label, href in hrefs:
            try:
                self._set(message=f"正在尝试 {label}…", detail=href[:110])
                await self._download_one(href, tmp, label)
                self._set(message="下载完成，正在校验官方 SHA-256 防篡改…")
                if not self._verify_official_zip(tmp):
                    raise RuntimeError("SHA-256 与官方校验值不符，已拒绝使用并换下一个来源")
                os.replace(tmp, dest)
                self.bridge.log_event("napcat", f"SnowLuma 完整包下载成功（来源：{label}，SHA-256 校验通过）")
                return
            except asyncio.CancelledError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            except Exception as exc:  # noqa: BLE001
                errs.append(f"{label}: {exc}")
                self.bridge.log_event("napcat", f"SnowLuma：{label} 下载/校验未通过（{exc}），自动换下一个镜像源")
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        raise RuntimeError("所有镜像与官方源均下载失败：" + "；".join(errs[-3:]))

    async def _deploy_task(self, force: bool) -> None:
        self._ensure_webui_password()
        try:
            self.bridge.napcat.stop()
        except Exception:  # noqa: BLE001
            pass
        self._kill_tracked()
        self._set_want_running(False)

        install_dir = self.install_dir()
        downloads = install_dir / "downloads"
        downloads.mkdir(parents=True, exist_ok=True)
        cached = downloads / SNOWLUMA_ZIP_NAME

        zip_path: Optional[Path] = None
        if not force:
            local_bundled = self.bundled_zip()
            if local_bundled is not None:
                zip_path = local_bundled
                self.bridge.log_event("napcat", f"SnowLuma：检测到本地离线包 {local_bundled.name}，不联网下载")
            elif cached.is_file() and self._verify_official_zip(cached):
                zip_path = cached
                self.bridge.log_event("napcat", "SnowLuma：已有下载好且校验通过的官方包缓存，直接解压")

        if zip_path is None:
            self._set(phase="downloading", error="", detail="", percent=0.0, downloaded=0,
                      total=SNOWLUMA_ZIP_SIZE, speed=0.0,
                      message="正在准备下载 SnowLuma v2.4.2 Windows 完整版（约 41.4 MB，优先国内镜像）…")
            await self._download_official(cached)
            zip_path = cached
        else:
            self._set(phase="extracting", message=f"使用本地包 {zip_path.name}，正在解压…", percent=100.0)
            await asyncio.sleep(0.05)

        # 若端口仍被外部其它程序（例如收费机器人魔改 SnowLuma）占用，给出明确提示而不是默默起第二个
        if self.bridge.napcat._port_open(self.webui_port(), timeout=0.4):
            raise RuntimeError(
                f"端口 {self.webui_port()} 仍被另一个正在运行的程序占用（很可能是收费机器人魔改的 SnowLuma 还开着）。"
                f"请先在服务器桌面退出那个 SnowLuma，再回到这里点「一键部署 SnowLuma」；占用进程退出后也能直接复用。")

        self._set(phase="extracting", message="正在解压 SnowLuma 官方完整包…", percent=0.0, detail="")
        await asyncio.sleep(0.05)
        tmp_extract = install_dir / f"_extract_tmp_{os.getpid()}"
        if tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)
        tmp_extract.mkdir(parents=True, exist_ok=True)
        try:
            self.bridge.napcat._extract_zip(zip_path, tmp_extract)
            inner = tmp_extract
            if not (inner / "index.mjs").is_file():
                for sub in tmp_extract.iterdir():
                    if sub.is_dir() and (sub / "index.mjs").is_file():
                        inner = sub
                        break
            if not (inner / "index.mjs").is_file():
                raise RuntimeError("解压后没有找到 index.mjs，请确认是 Windows x64 完整版而非 Lite 版")
            install_dir.mkdir(parents=True, exist_ok=True)
            # 只覆盖程序本体，保留 config/（已配置的 QQ 与 OneBot 网络设置不丢）
            shutil.copytree(inner, install_dir, dirs_exist_ok=True)
        finally:
            shutil.rmtree(tmp_extract, ignore_errors=True)
        self._bundled_cache = None

        if self.find_root() is None:
            raise RuntimeError("SnowLuma 解压后文件不完整")
        self._start_process()
        self._set(phase="starting", message="SnowLuma 已启动，正在等待管理后台就绪（最长约 40 秒）…")
        for _ in range(40):
            await asyncio.sleep(1.0)
            if self.bridge.napcat._port_open(self.webui_port(), timeout=0.4):
                break
            if self._proc is not None and self._proc.poll() is not None:
                raise RuntimeError("SnowLuma 进程启动后意外退出，请查看面板下方日志排查（可能需要 VC++ 运行库或被安全软件拦截原生模块）")
        await self._tick_once(force_api=True)
        self.bridge.log_event("napcat", "SnowLuma 一键部署完成；接下来确保官方电脑 QQ 已登录，会自动完成接管与连接")

    # ---------------- 守护循环与自动接管 ----------------

    def start_watch(self) -> None:
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(self._watch_loop(), name="snowluma-watch")

    async def _watch_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                mode = str((self.bridge.config.get("napcat") or {}).get("mode") or "builtin")
                if mode == "snowluma" and not self._install_task_running():
                    await self._tick_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("SnowLuma 守护检查出错")
            await asyncio.sleep(10)

    async def _webui_login(self) -> str:
        session = self.bridge.session
        if session is None:
            return ""
        if self._webui_token and time.time() - getattr(self, "_webui_token_ts", 0.0) < 3600:
            return self._webui_token
        pwd = self._ensure_webui_password()
        timeout = aiohttp.ClientTimeout(total=5)
        async with session.post(self.webui_url() + "/api/login", json={"password": pwd}, timeout=timeout) as resp:
            if resp.status != 200:
                self._webui_token = ""
                return ""
            data = await resp.json(content_type=None)
        if isinstance(data, dict) and data.get("success") and data.get("token"):
            self._webui_token = str(data["token"])
            self._webui_token_ts = time.time()
            return self._webui_token
        self._webui_token = ""
        return ""

    async def _sl_api(self, method: str, path: str, body: Any = None, timeout: float = 10.0) -> Any:
        session = self.bridge.session
        if session is None:
            return None
        token = await self._webui_login()
        if not token:
            return None
        headers = {"x-snowluma-token": token}
        try:
            async with session.request(method, self.webui_url() + path, json=body,
                                       headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if resp.status == 401:
                    self._webui_token = ""
                    return None
                if resp.status >= 400:
                    return None
                return await resp.json(content_type=None)
        except Exception:  # noqa: BLE001
            return None

    async def _tick_once(self, force_api: bool = False) -> None:
        now = time.time()
        sl_running = self._proc_alive() or self._tracked_alive()
        # 轻量判断官方 QQ 是否在跑（供面板提示）
        self._qq_running = await asyncio.to_thread(self._detect_qq_running)

        if not sl_running:
            if (self._want_running() and bool(self.cfg().get("auto_recover", True))
                    and self.has_install()):
                if self._recover_first_ts <= 0 or now - self._recover_first_ts > 1800:
                    self._recover_first_ts = now
                    self._recover_attempts = 0
                if self._recover_attempts < 8 and now - self._last_recover_ts >= 60:
                    self._last_recover_ts = now
                    self._recover_attempts += 1
                    self._set(phase="starting",
                              message=f"检测到 SnowLuma 已退出，正在自动拉起（第 {self._recover_attempts}/8 次，不影响官方 QQ 登录）…")
                    try:
                        self._start_process()
                    except Exception as exc:  # noqa: BLE001
                        self._set(phase="error", error=str(exc))
                    return
            return

        webui_ok = self.bridge.napcat._port_open(self.webui_port(), timeout=0.3)
        if not webui_ok:
            return

        if force_api or now - self._last_api_ts >= 12:
            self._last_api_ts = now
            data = await self._sl_api("GET", "/api/processes")
            if isinstance(data, dict) and isinstance(data.get("list"), list):
                procs = [p for p in data["list"] if isinstance(p, dict)]
                if bool(self.cfg().get("auto_attach", True)):
                    tried_now = 0
                    for p in procs:
                        if tried_now >= 2:
                            break
                        try:
                            pid = int(p.get("pid") or 0)
                        except (TypeError, ValueError):
                            continue
                        if pid <= 0 or (p.get("injected") and p.get("connected")):
                            continue
                        last_try = float(self._attach_tried.get(pid, 0.0))
                        if now - last_try < 120:
                            continue
                        self._attach_tried[pid] = now
                        tried_now += 1
                        await self._sl_api("POST", f"/api/processes/{pid}/load", timeout=20.0)
                    if tried_now:
                        data = await self._sl_api("GET", "/api/processes")
                        if isinstance(data, dict) and isinstance(data.get("list"), list):
                            procs = [p for p in data["list"] if isinstance(p, dict)]
                self._procs_info = procs[:30]
                uins: List[str] = []
                for p in procs:
                    acc = p.get("account") if isinstance(p.get("account"), dict) else {}
                    u = str(p.get("uin") or acc.get("uin") or "").strip()
                    if u.isdigit() and u not in uins and int(u) > 0:
                        uins.append(u)
                self._sl_uins = uins[:5]
                # 兜底：磁盘配置还没写出来时，通过 WebUI API 读各账号生效的 OneBot WS 配置
                api_eps: List[Dict[str, Any]] = []
                for u in self._sl_uins:
                    cdata = await self._sl_api("GET", f"/api/config/{u}")
                    if isinstance(cdata, dict) and isinstance(cdata.get("config"), dict):
                        api_eps.extend(_sl_endpoints_from_config(cdata["config"], u, "api"))
                self._api_ws_endpoints = api_eps

        if bool(self.cfg().get("auto_attach", True)):
            await self._sync_onebot_config()

    @staticmethod
    def _detect_qq_running() -> bool:
        if os.name != "nt":
            return False
        try:
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq QQ.exe", "/NH"],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=CREATE_NO_WINDOW, timeout=6)
            out = r.stdout.decode("gbk", errors="ignore").lower()
            return "qq.exe" in out
        except Exception:  # noqa: BLE001
            return False

    async def _sync_onebot_config(self) -> None:
        root = self.find_root()
        if root is None:
            return
        disk_eps = read_snowluma_ws_endpoints(root)
        candidates = disk_eps + [e for e in self._api_ws_endpoints if e not in disk_eps]
        # 优先带 Token 的端点
        candidates = [e for e in candidates if e.get("ws_url")]
        if not candidates:
            return
        prefer_port = int(self.cfg().get("ws_port") or 3001)
        candidates.sort(key=lambda e: (0 if e["port"] == prefer_port else 1, 0 if e.get("access_token") else 1))
        best = candidates[0]
        self._sl_ws_url = str(best["ws_url"])
        ob = self.bridge.config.setdefault("onebot", {})
        bindings = ob.get("bindings")
        if not isinstance(bindings, list) or not bindings:
            bindings = [{"id": "b1", "name": "机器人 1", "enabled": True, "ws_url": "",
                         "access_token": "", "bot_qq": 0, "group_id": int(ob.get("group_id") or 0)}]
            ob["bindings"] = bindings
        b0 = bindings[0]
        if not isinstance(b0, dict):
            return
        new_ws = str(best["ws_url"])
        new_tok = str(best.get("access_token") or "")
        if str(b0.get("ws_url") or "") != new_ws or str(b0.get("access_token") or "") != new_tok:
            if time.time() - self._last_sync_ts < 20 and not self._install_task_running():
                return
            self._last_sync_ts = time.time()
            b0["ws_url"] = new_ws
            b0["access_token"] = new_tok
            b0["enabled"] = True
            ob["ws_url"] = new_ws
            ob["access_token"] = new_tok
            try:
                save_config(self.bridge.config_path, self.bridge.config)
            except OSError:
                pass
            await self.bridge.onebot.restart()
            self.bridge.log_event("napcat", f"SnowLuma：已自动同步 OneBot WS 地址与 Token 到 CrossChat（{new_ws}）")

    async def attach_now(self) -> Tuple[bool, str]:
        if not self._tracked_alive():
            return False, "SnowLuma 还没有在运行，请先点「启动 SnowLuma」或「一键部署」"
        self._last_api_ts = 0.0
        self._attach_tried.clear()
        self._last_sync_ts = 0.0
        await self._tick_once(force_api=True)
        await asyncio.sleep(1.5)
        await self._tick_once(force_api=True)
        if self.bridge.onebot.connected:
            return True, "已尝试接管并同步连接，CrossChat 已连上 OneBot"
        return True, "已发送接管/刷新请求（若 QQ 尚未在桌面登录，请先在官方 QQ 窗口登录）"

    async def close(self) -> None:
        watch = self._watch_task
        self._watch_task = None
        if watch is not None and not watch.done():
            watch.cancel()
            try:
                await watch
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        task = self.task
        self.task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        # 默认保持 SnowLuma 后台运行（QQ 会话不会掉线，重启 CrossChat 后几秒内自动连回）
        if bool(self.cfg().get("keep_alive_on_exit", True)) and self._want_running():
            self._proc = None
        else:
            self._set_want_running(False)
            self._kill_tracked()

    # ---------------- 面板状态 ----------------

    def _tail_log(self, max_lines: int = 8) -> List[str]:
        p = self.log_dir() / "snowluma-console.log"
        try:
            if not p.is_file():
                return []
            with open(p, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 8192))
                data = f.read().decode("utf-8", errors="replace")
            lines = [ln.strip() for ln in data.splitlines() if ln.strip()]
            return lines[-max_lines:]
        except OSError:
            return []

    def status(self) -> Dict[str, Any]:
        mode = str((self.bridge.config.get("napcat") or {}).get("mode") or "builtin")
        has_install = self.has_install()
        busy = self._install_task_running()
        sl_running = self._proc_alive() or self._tracked_alive()
        webui_ok = sl_running and self.bridge.napcat._port_open(self.webui_port(), timeout=0.2)
        connected = bool(getattr(self.bridge.onebot, "connected", False))
        attached = any(p.get("injected") and (p.get("connected") or p.get("loggedIn")) for p in self._procs_info)
        uins = [u for u in self._sl_uins if u]

        if busy:
            phase = str(self.state.get("phase") or "downloading")
        elif not has_install:
            phase = "sl_idle"
        elif connected and sl_running:
            phase = "sl_connected"
        elif sl_running and webui_ok and attached:
            phase = "sl_wait_ws"
        elif sl_running and webui_ok:
            phase = "sl_need_qq"
        elif sl_running:
            phase = "sl_starting"
        else:
            phase = "sl_stopped"

        message = str(self.state.get("message") or "") if busy else ""
        error = str(self.state.get("error") or "") if self.state.get("phase") == "error" else ""
        if not message:
            message = {
                "sl_idle": "还没安装 SnowLuma。点下面「一键部署 SnowLuma」自动完成下载、安装、启动和对接。",
                "sl_starting": "SnowLuma 已启动，正在初始化管理后台与 OneBot 服务…",
                "sl_need_qq": ("SnowLuma 已运行。请确保官方电脑版 QQ 已在服务器桌面登录并开着（SnowLuma 接管的是官方 QQ 的会话，不需要再扫一次 NapCat 那种码）。"),
                "sl_wait_ws": "SnowLuma 已接管 QQ，正在自动同步 OneBot WS 连接信息并连接 CrossChat…",
                "sl_connected": "SnowLuma 已接管官方 QQ 会话，CrossChat 已连接 OneBot。重启 CrossChat 不会触发 QQ 重新登录。",
                "sl_stopped": "SnowLuma 已安装，当前未运行。点击「启动 SnowLuma」即可。",
            }.get(phase, "")

        return {
            "mode": str(self.bridge.config.get("napcat", {}).get("mode") or "builtin"),
            "sl_mode": mode,
            "phase": phase,
            "installed": has_install,
            "busy": busy,
            "running": sl_running,
            "webui_ok": webui_ok,
            "webui_url": self.webui_url(),
            "webui_password": self._ensure_webui_password() if has_install else "",
            "qq_installed": self.bridge.napcat.find_qq() is not None,
            "qq_running": self._qq_running,
            "attached": attached,
            "accounts": uins,
            "connected": connected,
            "ws_url": self._sl_ws_url or str(self.bridge.config.get("onebot", {}).get("ws_url") or ""),
            "bundled": self.bundled_zip() is not None,
            "mirrors": list(self.cfg().get("mirrors") or []),
            "install_dir": str(self.find_root() or self.install_dir()),
            "percent": float(self.state.get("percent") or 0.0),
            "downloaded": int(self.state.get("downloaded") or 0),
            "total": int(self.state.get("total") or 0),
            "speed": float(self.state.get("speed") or 0.0),
            "message": message,
            "error": error,
            "detail": str(self.state.get("detail") or ""),
            "log": self._tail_log(8),
            "accept_eula": bool(self.cfg().get("accept_eula")),
        }


# ---------------------------------------------------------------------------
#  ARK 官方更新公告监测（移植自 ark_patch_watch）
# ---------------------------------------------------------------------------
ARK_UPDATE_DINOINDEX_URL = "https://www.dinoindex.com/patch"
ARK_UPDATE_ARKBAIKE_URL = "https://arkbaike.com/data/patch-notes-latest.json"
ARK_UPDATE_ARKBAIKE_FULL_URL = "https://arkbaike.com/data/patch-notes.json"
LEGACY_ASE_DISCORD_CHANNEL_ID = "735188487615283232"
ARK_UPDATE_FORUM_URL = ("https://survivetheark.com/index.php?/forums/topic/"
                        "773786-asa-server-patch-notes-server-v10119-updated-12122026/")
ARK_UPDATE_STEAM_APP_SERVER = "2430930"
ARK_UPDATE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def _discord_message_text(msg: Dict[str, Any]) -> str:
    """汇总 Discord 消息正文 + embeds + 转发快照(message_snapshots)文本，兼容官方公告卡片与 Follow 转发。"""
    parts: List[str] = []
    if isinstance(msg.get("content"), str) and msg["content"].strip():
        parts.append(msg["content"].strip())
    for emb in (msg.get("embeds") or []):
        if not isinstance(emb, dict):
            continue
        for k in ("title", "description"):
            if isinstance(emb.get(k), str) and emb[k].strip():
                parts.append(emb[k].strip())
        for f in (emb.get("fields") or []):
            if isinstance(f, dict):
                if f.get("name"):
                    parts.append(str(f["name"]))
                if f.get("value"):
                    parts.append(str(f["value"]))
    for snap in (msg.get("message_snapshots") or []):
        if isinstance(snap, dict) and isinstance(snap.get("message"), dict):
            sub = _discord_message_text(snap["message"])
            if sub:
                parts.append(sub)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
#  ARK 更新公告中文翻译（本地词库，无需联网）
#  词库 bridge/ark_glossary.json：wikily.gg 中英文对照 + ark.run 恐龙名 + 人工补充
#  翻译方式：先用词库把名称（恐龙/药剂/地图/首领/武器/防具/建筑/资源/道具/模组）替换成中文，
#            再翻译公告里的固定句式（Minor version / Fixed a client crash ... 等），
#            未收录的英文原样保留。
# ---------------------------------------------------------------------------
# 整句/固定句式（在名称替换之前做，含物品名的整句也能整句翻掉）
ARK_NOTICE_SENTENCE_PHRASES = [
    ("Fixed a client crash when loading into a second map", "修复了加载第二张地图时客户端崩溃的问题"),
    ("Increased the number of Potions produced per brew at the Potion Station", "提高了在药剂站每次酿造产出的药剂数量"),
    ("Minor version for Servers", "服务器小版本更新"),
    ("Major version for Servers and Clients", "服务器与客户端大版本更新"),
    ("Major version for Servers", "服务器大版本更新"),
    ("Minor version for Clients", "客户端小版本更新"),
    ("Major version for Clients", "客户端大版本更新"),
    ("Major version", "大版本更新"),
    ("Minor version", "小版本更新"),
    ("Server Patch Notes", "服务器更新说明"),
    ("Please update your servers", "请更新你的服务器"),
    ("Caused by", "由以下原因引起："),
    ("Hotfix", "热修复"),
]
# 零散词（在名称替换之后做，兜底残留的英文单词）
ARK_NOTICE_WORD_PHRASES = [
    ("clients", "客户端"), ("client", "客户端"),
    ("servers", "服务器"), ("server", "服务器"),
    ("Potions", "药剂"), ("Potion", "药剂"),
    ("Fixed", "修复了"), ("Increased", "提高了"),
]

_ARK_GLOSSARY_CACHE: Optional[Tuple[re.Pattern, Dict[str, str]]] = None


def _ark_glossary():
    """加载并缓存并排好的词库（长词优先）。返回 (正则, 小写英文->中文)。"""
    global _ARK_GLOSSARY_CACHE
    if _ARK_GLOSSARY_CACHE is not None:
        return _ARK_GLOSSARY_CACHE
    mapping: Dict[str, str] = {}
    try:
        data = json.loads(ARK_GLOSSARY_FILE.read_text(encoding="utf-8-sig"))
        for cat in (data.get("categories") or {}).values():
            if not isinstance(cat, dict):
                continue
            for k, v in cat.items():
                en = str(k or "").strip()
                zh = str(v or "").strip()
                if len(en) < 2 or not zh or en.lower() == zh.lower():
                    continue
                # 同一个英文名在多个分类里出现时先出现的优先（保留第一个）
                mapping.setdefault(en.lower(), zh)
    except Exception:  # noqa: BLE001
        log.warning("读取 ARK 名称对照词库失败：%s", ARK_GLOSSARY_FILE)
    keys = sorted(mapping.keys(), key=len, reverse=True)
    pat = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(k) for k in keys) + r")(?![A-Za-z0-9])",
                     re.IGNORECASE) if keys else None
    _ARK_GLOSSARY_CACHE = (pat, mapping)
    return _ARK_GLOSSARY_CACHE


def translate_ark_text(text: str) -> str:
    """把 ARK 更新公告翻译成中文（名称用本地对照词库，固定句式整句翻译，其余英文原样保留）。"""
    if not text:
        return text
    out = str(text)
    for en, zh in ARK_NOTICE_SENTENCE_PHRASES:
        out = re.sub(re.escape(en), zh, out, flags=re.I)
    pat, mapping = _ark_glossary()
    protected: Dict[str, str] = {}

    def _hold(m: re.Match) -> str:
        word = m.group(0)
        zh = mapping.get(word.lower())
        if not zh:
            return word
        token = f"\x00{len(protected)}\x00"
        protected[token] = zh
        return token

    if pat is not None:
        out = pat.sub(_hold, out)
    for en, zh in ARK_NOTICE_WORD_PHRASES:
        out = re.sub(r"(?<![A-Za-z0-9])" + re.escape(en) + r"(?![A-Za-z0-9])", zh, out, flags=re.I)
    for token, zh in protected.items():
        out = out.replace(token, zh)
    # 中文与中文之间多余空格去掉；中文与英文/数字之间留一个空格更易读
    out = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", out)
    out = re.sub(r"(?<=[\u4e00-\u9fff])\.(?=\s|$)", "。", out)
    out = re.sub(r"[ \t]+([，。；：！？、])", r"\1", out)
    out = re.sub(r"([，。；：！？、])[ \t]+", r"\1", out)
    return out


class ArkUpdateWatcher:
    """定时监测 ARK 官方更新公告（dinoindex / 官方论坛 / Discord 可选 / SteamCMD 可选），
    检测到版本变化时发到已绑定的 QQ 群。首次检测只记录基线、不推送。"""

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self._task: Optional[asyncio.Task] = None
        self._wake = asyncio.Event()
        self.last_check_at: float = 0.0
        self.last_check_ok = False
        self.last_error = ""
        self.last_summary = ""
        self.last_result: Optional[Dict[str, Any]] = None
        self.last_push_at: float = 0.0
        self.last_push_text = ""
        self.checking = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="ark-update-watcher")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def wake(self) -> None:
        self._wake.set()

    def _cfg(self, override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = copy.deepcopy(DEFAULT_CONFIG["ark_update"])
        cur = self.bridge.config.get("ark_update")
        if isinstance(cur, dict):
            base.update(cur)
        if isinstance(override, dict):
            base.update(override)
        base["enabled"] = bool(base.get("enabled"))
        base["use_arkbaike"] = bool(base.get("use_arkbaike", True))
        base["use_dinoindex"] = bool(base.get("use_dinoindex", True))
        base["use_forum"] = bool(base.get("use_forum", False))
        base["notify_group"] = bool(base.get("notify_group", True))
        try:
            base["interval_sec"] = max(30, min(86400, int(base.get("interval_sec") or 120)))
        except (TypeError, ValueError):
            base["interval_sec"] = 120
        base["discord_token"] = str(base.get("discord_token") or "").strip()
        cid = str(base.get("discord_channel_id") or "").strip()
        if cid in ("", LEGACY_ASE_DISCORD_CHANNEL_ID):
            cid = DEFAULT_CONFIG["ark_update"]["discord_channel_id"]
        base["discord_channel_id"] = cid
        base["steamcmd_path"] = str(base.get("steamcmd_path") or "").strip()
        base["group_ids"] = _norm_group_ids(base.get("group_ids"))
        return base

    def state_path(self) -> Path:
        return self.bridge.config_path.parent / "ark_update_state.json"

    def _load_state(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.state_path().read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                src = data.get("sources")
                if not isinstance(src, dict):
                    src = {k: v for k, v in data.items()
                           if isinstance(v, dict) and ("key" in v or "seen_at" in v)}
                notified = data.get("notified") if isinstance(data.get("notified"), dict) else {}
                return {"sources": dict(src), "notified": dict(notified)}
        except Exception:  # noqa: BLE001
            pass
        return {"sources": {}, "notified": {}}

    def _save_state(self, state: Dict[str, Any]) -> None:
        try:
            p = self.state_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, p)
        except OSError as exc:
            log.warning("保存 ARK 更新监测状态失败 %s: %s", self.state_path(), exc)

    # ---------------- 抓取 ----------------

    async def _fetch_text(self, url: str, headers: Optional[Dict[str, str]] = None,
                          timeout: float = 30) -> str:
        sess = self.bridge.session
        if sess is None or sess.closed:
            raise RuntimeError("网络会话尚未就绪")
        h = {"User-Agent": ARK_UPDATE_UA, "Accept-Language": "en-US,en;q=0.9"}
        if headers:
            h.update(headers)

        async def _get(ssl_arg: Any = None) -> str:
            kw: Dict[str, Any] = {"headers": h, "timeout": aiohttp.ClientTimeout(total=timeout)}
            if ssl_arg is not None:
                kw["ssl"] = ssl_arg
            async with sess.get(url, **kw) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                return await resp.text(errors="replace")

        try:
            return await _get()
        except Exception as exc:  # noqa: BLE001
            # 有些 Windows 服务器缺少/过期根证书，会报 CERTIFICATE_VERIFY_FAILED（论坛源曾出现）。
            # 这里只是读取公开的官方更新公告页面，证书校验失败时回退为不校验证书再试一次。
            text = str(exc).lower()
            if "certificate_verify_failed" not in text and "certificate verify failed" not in text:
                raise
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return await _get(ctx)

    @staticmethod
    def _strip_tags(s: Any) -> str:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(s or ""))).strip()

    async def _fetch_dinoindex(self) -> Dict[str, Any]:
        html = await self._fetch_text(ARK_UPDATE_DINOINDEX_URL, timeout=40)
        info: Dict[str, Any] = {"source": "dinoindex", "url": ARK_UPDATE_DINOINDEX_URL, "ok": False}
        obs = (re.search(r"Observed server build\s*(v[\d.]+)", html)
               or re.search(r"Most listed official servers report\s*(v[\d.]+)", html))
        # 2026-12 新页面：<details class="pt-record" ... data-patch-card ...> 卡片，首个即最新补丁
        m_new = re.search(r'(<details[^>]*data-patch-card[^>]*>)(.*?)</details>', html, re.S)
        if m_new:
            open_tag, seg = m_new.group(1), m_new.group(2)
            ver = (re.search(r'class="pt-build"[^>]*>\s*<strong>\s*([^<]+?)\s*</strong>', seg)
                   or re.search(r"<strong>\s*(v[\d.]+)\s*</strong>", seg))
            kind = re.search(r'class="pt-title"[^>]*>\s*<b>(.*?)</b>', seg, re.S)
            date = re.search(r'<time[^>]*datetime="([^"]+)"', seg)
            plat = re.search(r'data-platforms="([^"]*)"', open_tag)
            bullets = [self._strip_tags(b) for b in
                       re.findall(r'<span class="pt-line">(.*?)</span>', seg, re.S)]
            bullets = [b for b in bullets if b]
            link = re.search(r'href="(https://[^"]+)"', seg)
            ver_s = ver.group(1).strip() if ver else ""
            if ver_s and not ver_s.lower().startswith("v"):
                ver_s = "v" + ver_s
            info.update({
                "ok": bool(ver_s),
                "version": ver_s or None,
                "kind": self._strip_tags(kind.group(1)) if kind else None,
                "date": date.group(1) if date else None,
                "platforms": plat.group(1) if plat else None,
                "bullets": bullets[:6],
                "observed_server_build": obs.group(1) if obs else None,
                "mirror_url": link.group(1) if link else None,
                "full_text": " ".join(bullets[:12]) or None,
            })
            info["key"] = "%s|%s" % (info["version"], info["date"])
            return info
        # 旧版 <article class="is-latest"> 结构兜底
        m = re.search(r'<article[^>]*class="[^"]*is-latest[^"]*"[^>]*>', html)
        if not m:
            info["error"] = "dinoindex 页面未找到补丁卡片（网站结构可能又变了）"
            return info
        tag = m.group(0)
        seg = html[m.end(): m.end() + 4000]
        ver = re.search(r"<h2>\s*(v[\d.]+)\s*</h2>", seg)
        kind = re.search(r"</h2>\s*<p>([^<]+)</p>", seg)
        date = re.search(r'<time[^>]*datetime="([^"]+)"', seg)
        plat = re.search(r'data-platforms="([^"]*)"', tag)
        search = re.search(r'data-search="([^"]*)"', tag)
        bullets = [self._strip_tags(b) for b in
                   re.findall(r"<li>\s*<i[^>]*></i>\s*<span>(.*?)</span>\s*</li>", seg, re.S)]
        mirror = re.search(r'href="(https://steamcommunity\.com/[^"]+)"', seg)
        obs = re.search(r"Most listed official servers report\s*(v[\d.]+)", html)
        info.update({
            "ok": bool(ver),
            "version": ver.group(1) if ver else None,
            "kind": self._strip_tags(kind.group(1)) if kind else None,
            "date": date.group(1) if date else None,
            "platforms": plat.group(1) if plat else None,
            "bullets": bullets[:4],
            "observed_server_build": obs.group(1) if obs else None,
            "mirror_url": mirror.group(1) if mirror else None,
            "full_text": search.group(1) if search else None,
        })
        info["key"] = "%s|%s" % (info["version"], info["date"])
        if obs and not info.get("observed_server_build"):
            info["observed_server_build"] = obs.group(1)
        return info

    @staticmethod
    def _clean_patch_line(text: Any) -> str:
        """清理 Markdown 链接 [文字](url) -> 文字，以及行首的列表符号/标题号。"""
        s = str(text or "").strip()
        s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", s)
        s = re.sub(r"^#{1,6}\s*", "", s)
        s = re.sub(r"^[-•*·]\s*", "", s)
        return re.sub(r"\s+", " ", s).strip()

    async def _fetch_arkbaike(self, max_items: int = 10) -> Dict[str, Any]:
        """方舟百科 arkbaike 的官方 Discord #patch-notes 同步包（免 Token，含冬季仙境等 MOD 更新，自带中文译文）。"""
        raw_data: Optional[Dict[str, Any]] = None
        last_exc: Optional[Exception] = None
        for url in (ARK_UPDATE_ARKBAIKE_URL, ARK_UPDATE_ARKBAIKE_FULL_URL):
            try:
                txt = await self._fetch_text(url, headers={"Accept": "application/json"}, timeout=30)
                data = json.loads(txt)
                if isinstance(data, dict) and isinstance(data.get("items"), list) and data["items"]:
                    raw_data = data
                    break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        info: Dict[str, Any] = {"source": "arkbaike", "url": "https://arkbaike.com/patches", "ok": False}
        if raw_data is None:
            info["error"] = f"arkbaike 补丁接口拉取失败：{last_exc or '返回为空'}"
            return info
        norm: List[Dict[str, Any]] = []
        for it in (raw_data.get("items") or [])[:max_items]:
            if not isinstance(it, dict):
                continue
            msg_id = str(it.get("id") or "").strip()
            if not msg_id:
                continue
            ver_raw = str(it.get("version") or "").strip().lstrip("vV")
            kind = str(it.get("kind") or "").strip().lower()
            title_zh = self._clean_patch_line(it.get("titleZh")) or self._clean_patch_line(it.get("titleEn"))
            title_en = self._clean_patch_line(it.get("titleEn")) or title_zh
            # kind=patch 在 arkbaike 分类里就是「补丁/Mod 更新」（如冬季仙境 v66），其标题含 Mod 也判为 MOD
            is_mod = kind == "patch" or bool(re.search(r"\bmod\b", title_en, re.I))
            bz: List[str] = []
            for x in (it.get("bodyZh") or []):
                c = self._clean_patch_line(x)
                if c and c not in ("Changes", "变更"):
                    bz.append(c)
            be: List[str] = []
            for x in (it.get("bodyEn") or []):
                c = self._clean_patch_line(x)
                if c and c.lower() != "changes":
                    be.append(c)
            norm.append({
                "source": "arkbaike",
                "id": msg_id,
                "key": msg_id,
                "ok": True,
                "version": ("v" + ver_raw) if ver_raw else "",
                "kind": kind,
                "is_mod": is_mod,
                "title_zh": title_zh,
                "title_en": title_en,
                "bullets_zh": bz[:8],
                "bullets_en": be[:8],
                "date": str(it.get("ts") or "")[:10],
                "timestamp": str(it.get("ts") or ""),
                "url": str(it.get("url") or "https://arkbaike.com/patches"),
            })
        if not norm:
            info["error"] = "arkbaike 补丁包内没有可用条目"
            return info
        top = norm[0]
        info.update({
            "ok": True,
            "key": top["id"],
            "version": top["version"],
            "kind": top["kind"],
            "date": top["date"],
            "title_zh": top["title_zh"],
            "title_en": top["title_en"],
            "is_mod": top["is_mod"],
            "items": norm,
            "updated_at": str(raw_data.get("updatedAt") or ""),
        })
        return info

    async def _fetch_forum_thread(self) -> Dict[str, Any]:
        html = await self._fetch_text(ARK_UPDATE_FORUM_URL, timeout=40)
        info: Dict[str, Any] = {"source": "survivetheark-forum", "url": ARK_UPDATE_FORUM_URL, "ok": False}
        title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S)
        net = re.search(r"Current ARK Official Server Network Servers Version:\s*(?:<[^>]+>\s*)*(v[\d.]+)", html)
        head = re.search(r"(v\d{2,3}\.\d+)\s*[-–—]\s*([^<]{3,90}?)\s*[-–—]\s*(\d{1,2}/\d{1,2}/\d{4})", html)
        info.update({
            "ok": bool(title),
            "title": self._strip_tags(title.group(1)) if title else None,
            "network_version": net.group(1) if net else None,
            "first_entry": ("%s - %s - %s" % (head.group(1), self._strip_tags(head.group(2)), head.group(3)))
            if head else None,
            "note": "论坛帖只随大版本更新；小版本(如 v104.12)只发官方 Discord",
        })
        info["key"] = "%s|%s" % (info["network_version"], info["first_entry"])
        return info

    @staticmethod
    def _match_discord_patch(content: str) -> Optional[Tuple[str, str]]:
        """从 Discord 消息正文提取 (版本号, 标题行)。兼容 v104.13、v66 与 Winter Wonderland Mod Update - v66。"""
        text = str(content or "")
        m = re.search(r"(v\d+\.\d+(?:\.\d+)?)\s*[-–—:]?\s*([^\n]{2,90})", text)
        if m:
            return m.group(1), m.group(2).strip("* ").strip()
        m = re.search(r"([^\n]{2,70}?Mod Update\s*[-–—:]\s*v\d+(?:\.\d+)?)", text, re.I)
        if m:
            full = m.group(1).strip("*# ").strip()
            vm = re.search(r"(v\d+(?:\.\d+)?)", full, re.I)
            return (vm.group(1) if vm else "v?"), full
        m = re.search(r"(?:^|\n)\s*#*\s*(v\d{2,4}(?:\.\d+)?)\s*[-–—:]\s*([^\n]{2,90})", text)
        if m:
            return m.group(1), m.group(2).strip("* ").strip()
        return None

    async def _fetch_discord(self, token: str, channel: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {"source": "discord", "ok": False, "configured": bool(token and channel)}
        if not info["configured"]:
            info["note"] = "未配置 Discord Bot Token（可选；不配也能用 arkbaike + dinoindex 免费源）"
            return info
        sess = self.bridge.session
        if sess is None or sess.closed:
            raise RuntimeError("网络会话尚未就绪")
        url = f"https://discord.com/api/v10/channels/{channel}/messages?limit=15"
        try:
            async with sess.get(url, headers={
                "Authorization": "Bot " + token, "User-Agent": ARK_UPDATE_UA, "Accept": "application/json",
            }, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                if resp.status != 200:
                    reasons = {
                        401: "Token 无效或已重置",
                        403: "机器人没有读取该频道的权限（需要 View Channel + Read Message History）",
                        404: "机器人不在该频道所在的服务器（个人机器人一般加不进官方大群）",
                        429: "请求过于频繁，被 Discord 限流",
                    }
                    extra = ""
                    if resp.status in (403, 404):
                        extra = "。提示：默认填的是官方源频道 ID，若你的机器人不在官方服务器里，请先把官方补丁频道「关注(Follow)」到自己的 Discord 服务器频道，然后点下方的「自动识别我的接收频道」按钮"
                    info["error"] = "Discord 接口返回 %s：%s%s" % (resp.status, reasons.get(resp.status, "请求失败"), extra)
                    return info
                data = await resp.json(content_type=None)
        except Exception as exc:  # noqa: BLE001
            info["error"] = "Discord 请求失败：%s" % exc
            return info
        for msg in (data if isinstance(data, list) else []):
            if not isinstance(msg, dict):
                continue
            content = _discord_message_text(msg)
            parsed = self._match_discord_patch(content)
            if parsed:
                info.update({
                    "ok": True,
                    "version": parsed[0],
                    "headline": parsed[1],
                    "timestamp": msg.get("timestamp"),
                    "content": content,
                    "message_id": msg.get("id"),
                })
                info["key"] = info["message_id"]
                return info
        info["note"] = "频道里最近 15 条没有匹配到补丁版本号（确认该频道已关注官方补丁频道，或频道里有更新公告）"
        return info

    async def discord_channels(self, token: str) -> Dict[str, Any]:
        """列出该 Bot Token 所在服务器的文字/公告频道，供面板一键选择（不用手动复制 ID）。"""
        token = (token or "").strip()
        if not token:
            return {"ok": False, "error": "请先填写 Discord Bot Token"}
        sess = self.bridge.session
        if sess is None or sess.closed:
            raise RuntimeError("网络会话尚未就绪")
        headers = {"Authorization": "Bot " + token, "User-Agent": ARK_UPDATE_UA, "Accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with sess.get("https://discord.com/api/v10/users/@me/guilds?limit=200", headers=headers, timeout=timeout) as resp:
                if resp.status == 401:
                    return {"ok": False, "error": "Discord Token 无效（401），请检查是否填的是 Bot Token（不是账号密码或用户 token）"}
                if resp.status != 200:
                    return {"ok": False, "error": f"Discord 获取服务器列表失败：HTTP {resp.status}"}
                guilds = await resp.json(content_type=None)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Discord 请求失败（检查网络能否访问 discord.com）：{exc}"}

        out: List[Dict[str, Any]] = []
        sem = asyncio.Semaphore(4)

        async def _one(g: Dict[str, Any]) -> None:
            gid = str(g.get("id") or "")
            gname = str(g.get("name") or gid)
            if not gid:
                return
            async with sem:
                try:
                    async with sess.get(f"https://discord.com/api/v10/guilds/{gid}/channels",
                                        headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                        if resp.status != 200:
                            return
                        chans = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001
                    return
            for ch in (chans if isinstance(chans, list) else []):
                if isinstance(ch, dict) and ch.get("type") in (0, 5):
                    out.append({
                        "guild_id": gid, "guild_name": gname,
                        "channel_id": str(ch.get("id")), "channel_name": str(ch.get("name") or ""),
                    })

        if isinstance(guilds, list):
            await asyncio.gather(*(_one(g) for g in guilds[:40] if isinstance(g, dict)))
        return {"ok": True, "channels": out}

    async def discord_auto_channel(self, token: str, source_id: str = "") -> Dict[str, Any]:
        """自动找出该机器人所在服务器里「已关注(Follow)了官方补丁频道」的接收频道。

        Discord 跨服转发(Follow)的消息会带 message_reference.channel_id 指向官方源频道，
        扫描机器人所在服务器的文字/公告频道最近消息即可自动定位，免去用户手动复制 ID。
        """
        listed = await self.discord_channels(token)
        if not listed.get("ok"):
            return listed
        chans = listed.get("channels") or []
        source_id = (source_id or "").strip() or DEFAULT_CONFIG["ark_update"]["discord_channel_id"]
        official_sources = {DEFAULT_CONFIG["ark_update"]["discord_channel_id"], "735188458972381194",
                            LEGACY_ASE_DISCORD_CHANNEL_ID}
        target_sources = {source_id} | official_sources
        sess = self.bridge.session
        if sess is None or sess.closed:
            raise RuntimeError("网络会话尚未就绪")
        headers = {"Authorization": "Bot " + token.strip(), "User-Agent": ARK_UPDATE_UA, "Accept": "application/json"}

        def _kw_score(c: Dict[str, Any]) -> int:
            name = (c.get("channel_name") or "").lower()
            score = 0
            for kw in ("patch", "ark-update", "ark_update", "方舟", "补丁", "更新", "patch-notes", "announce"):
                if kw in name:
                    score += 3
            for kw in ("ark", "news", "公告"):
                if kw in name:
                    score += 1
            return -score

        chans = sorted(chans, key=_kw_score)[:60]
        sem = asyncio.Semaphore(5)
        found: List[Dict[str, Any]] = []

        async def _scan(c: Dict[str, Any]) -> None:
            cid = c["channel_id"]
            async with sem:
                if found:
                    return
                try:
                    async with sess.get(f"https://discord.com/api/v10/channels/{cid}/messages?limit=30",
                                        headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        if resp.status != 200:
                            return
                        msgs = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001
                    return
            if not isinstance(msgs, list):
                return
            hit_source = ""
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                refs = []
                ref = m.get("message_reference")
                if isinstance(ref, dict):
                    refs.append(str(ref.get("channel_id") or ""))
                for snap in (m.get("message_snapshots") or []):
                    if isinstance(snap, dict):
                        sm = snap.get("message") or {}
                        sr = sm.get("message_reference") if isinstance(sm, dict) else None
                        if isinstance(sr, dict):
                            refs.append(str(sr.get("channel_id") or ""))
                if source_id in refs:
                    hit_source = source_id
                    break
                if any(r in target_sources for r in refs):
                    hit_source = next(r for r in refs if r in target_sources)
            if hit_source:
                found.append({**c, "matched_source": hit_source})

        # 分批并发扫描，命中即提前停止后续批次
        for i in range(0, len(chans), 10):
            if found:
                break
            await asyncio.gather(*(_scan(c) for c in chans[i:i + 10]))

        if found:
            # 精确命中当前配置源频道的优先
            found.sort(key=lambda x: 0 if x["matched_source"] == source_id else 1)
            return {"ok": True, "found": True, **found[0]}
        return {"ok": True, "found": False, "channels": chans,
                "error": "没在机器人所在频道最近 30 条消息里发现来自官方补丁频道的转发。请先在 Discord 里右键官方补丁频道 → 关注(Follow) → 选你自己服务器的频道；或者直接从下方列表选择你的接收频道。"}

    @staticmethod
    def _steamcmd_sync(steamcmd_path: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {"source": "steamcmd-build", "ok": False, "appid": ARK_UPDATE_STEAM_APP_SERVER}
        if not steamcmd_path:
            info["note"] = "未启用（可选）"
            return info
        try:
            out = subprocess.run(
                [steamcmd_path, "+login", "anonymous", "+app_info_update", "1",
                 "+app_info_print", ARK_UPDATE_STEAM_APP_SERVER, "+quit"],
                capture_output=True, text=True, timeout=180, errors="replace",
                creationflags=(0x08000000 if os.name == "nt" else 0),
            ).stdout
            m = re.search(r'"public"\s*\{[^{}]*?"buildid"\s+"(\d+)"', out, re.S)
            if not m:
                m = re.search(r'"buildid"\s+"(\d+)"', out)
            info["ok"] = bool(m)
            info["buildid"] = m.group(1) if m else None
            info["key"] = info["buildid"]
        except Exception as exc:  # noqa: BLE001
            info["note"] = "SteamCMD 调用失败: %s" % exc
        return info

    async def _collect(self, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        jobs: List[Tuple[str, Any]] = []
        if cfg.get("use_arkbaike", True):
            jobs.append(("arkbaike", self._fetch_arkbaike()))
        if cfg.get("use_dinoindex", True):
            jobs.append(("dinoindex", self._fetch_dinoindex()))
        if cfg.get("use_forum", False):
            jobs.append(("survivetheark-forum", self._fetch_forum_thread()))
        jobs.append(("discord", self._fetch_discord(cfg.get("discord_token") or "", cfg.get("discord_channel_id") or "")))
        if cfg.get("steamcmd_path"):
            jobs.append(("steamcmd-build", asyncio.to_thread(self._steamcmd_sync, cfg["steamcmd_path"])))

        async def run_one(src: str, coro: Any) -> Dict[str, Any]:
            try:
                res = await coro
                if isinstance(res, dict):
                    res.setdefault("source", src)
                    return res
                return {"source": src, "ok": False, "error": "返回格式错误"}
            except Exception as exc:  # noqa: BLE001
                return {"source": src, "ok": False, "error": str(exc)[:160]}

        return list(await asyncio.gather(*(run_one(src, coro) for src, coro in jobs)))

    # ---------------- 版本比较 / 消息 ----------------

    @staticmethod
    def _dedupe_key(r: Dict[str, Any]) -> str:
        src = str(r.get("source") or "")
        if src == "steamcmd-build":
            bid = str(r.get("buildid") or r.get("key") or "").strip()
            return f"build:{bid}" if bid else ""
        if src == "arkbaike":
            # MOD 补丁用标题键（避免 MOD 的 v66 与本体历史 v66 冲突）；本体版本与 dinoindex/Discord 互通去重
            if r.get("is_mod"):
                t = str(r.get("title_en") or r.get("title_zh") or r.get("key") or "").strip().lower()
                return f"modpatch:{t}" if t else ""
            aver = str(r.get("version") or "").strip().lower()
            if aver and aver != "v?":
                return "version:" + aver
            return f"arkbaike:{r.get('id') or r.get('key')}"
        ver = str(r.get("version") or r.get("network_version") or "").strip().lower()
        if ver:
            return "version:" + ver
        key = str(r.get("key") or "").strip()
        return f"{src}:{key}" if key else ""

    @staticmethod
    def _brief(r: Dict[str, Any]) -> str:
        src = str(r.get("source") or "")
        if src == "arkbaike":
            return str(r.get("title_zh") or r.get("title_en") or r.get("version") or r.get("key") or "")
        if src == "dinoindex":
            return " · ".join(str(x) for x in (r.get("version"), r.get("kind"), r.get("date")) if x)
        if src == "survivetheark-forum":
            return str(r.get("network_version") or r.get("first_entry") or r.get("title") or "")
        if src == "discord":
            return " ".join(str(x) for x in (r.get("version"), r.get("headline")) if x)
        if src == "steamcmd-build":
            return f"服务端构建号 {r.get('buildid') or '?'}"
        return str(r.get("version") or r.get("key") or "")

    @staticmethod
    def localize_message(text: str, cfg: Optional[Dict[str, Any]]) -> str:
        """按配置 ark_update.lang 决定发原文(en)还是中文翻译(zh，默认)。"""
        lang = "en" if str((cfg or {}).get("lang") or "zh").strip().lower() == "en" else "zh"
        return translate_ark_text(text) if lang == "zh" else text

    @staticmethod
    def localize_patch_names(text: Any) -> str:
        """只把词库里精确收录的完整英文名称替换成中文（整词边界，不猜缩写、不翻零散单词）。
        用于 arkbaike 自带中文译文中残留的英文专名（如 Dragontopia -> 龙国、Winter Wonderland -> 冬季仙境），
        词库没有的名称（如 Yuty、Jolly Stone）一律原样保留，绝不硬猜。"""
        s = str(text or "")
        if not s:
            return s
        pat, mapping = _ark_glossary()
        if pat is not None:
            def _sub_name(m: re.Match) -> str:
                word = m.group(0)
                # 保护未收录的连续英文短语：若左右紧邻其它英文单词（如 Jolly Stone 里的 Stone），不拆开硬翻
                before, after = s[:m.start()], s[m.end():]
                if re.search(r"[A-Za-z]{2,}[ \t]+$", before) or re.match(r"[ \t]+[A-Za-z]{2,}", after):
                    return word
                return mapping.get(word.lower(), word)
            s = pat.sub(_sub_name, s)
        s = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", s)
        return s

    @staticmethod
    def _canon_version(ver: Any) -> str:
        v = str(ver or "").strip().lower()
        v = re.sub(r"^v(?=\d)", "", v)
        return v

    @staticmethod
    def _merge_changes(changes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """跨源合并去重 + 剔除无明细的论坛大版本帖：
        - 官方论坛 Server 帖只有一行版本标题（且版本落后于小版本补丁），一律不进群公告；
        - 同一个本体版本号在 arkbaike / Discord / dinoindex 重复出现时只保留一份，优先 arkbaike（中文最通顺）；
          若被合并的 dinoindex 带有「官服实际构建号」，补到保留条目上。
        - MOD 补丁只在同一 MOD 标题完全相同时合并，避免和本体版本号混淆。
        """
        prio = {"arkbaike": 0, "discord": 1, "dinoindex": 2}
        out: List[Dict[str, Any]] = []
        pos: Dict[Tuple[str, str], int] = {}
        for r in changes or []:
            src = str(r.get("source") or "")
            if src == "survivetheark-forum":
                continue
            item = dict(r)
            if item.get("is_mod"):
                t = str(item.get("title_en") or item.get("title_zh") or "").lower()
                t = re.sub(r"v?\d+(?:\.\d+)*", "", t)
                t = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", t)
                gk: Optional[Tuple[str, str]] = ("mod", t) if t else None
            else:
                cv = ArkUpdateWatcher._canon_version(item.get("version"))
                gk = ("ver", cv) if cv else None
            if gk is None:
                out.append(item)
                continue
            if gk not in pos:
                pos[gk] = len(out)
                out.append(item)
                continue
            idx = pos[gk]
            cur = out[idx]
            obs = item.get("observed_server_build")
            if (prio.get(src, 3) < prio.get(str(cur.get("source") or ""), 3)):
                if obs is None and cur.get("observed_server_build"):
                    item["observed_server_build"] = cur["observed_server_build"]
                out[idx] = item
            elif obs and not cur.get("observed_server_build"):
                cur["observed_server_build"] = obs
        return out

    _BULLET_SENT_STARTS = ("修复", "增加", "减少", "提高", "降低", "调整", "优化", "现在", "允许", "使", "将", "当", "改进了", "防止")

    @staticmethod
    def _compact_bullets(raw_list: List[Any], limit: int = 5) -> List[str]:
        """精简要点：连续 ≥3 个极短条目（如药水名列表）合并成一行顿号分隔，其余保留完整句子，最多 limit 行。"""
        cleaned = [ArkUpdateWatcher._clean_patch_line(x) for x in (raw_list or [])]
        cleaned = [c for c in cleaned if c]
        merged: List[str] = []
        short_buf: List[str] = []

        def flush() -> None:
            if len(short_buf) >= 3:
                joined = "、".join(short_buf)
                if len(joined) > 52:
                    keep: List[str] = []
                    n = 0
                    for w in short_buf:
                        if sum(len(x) for x in keep) + len(w) + max(0, n - 1) > 44:
                            break
                        keep.append(w)
                        n += 1
                    joined = "、".join(keep) + f" 等 {len(short_buf)} 项"
                merged.append(joined)
            else:
                merged.extend(short_buf)
            short_buf.clear()

        for s in cleaned:
            is_short = (
                len(s) <= 12
                and not s.endswith(("。", ":", "：", ")", "）"))
                and "的" not in s
                and not any(s.startswith(w) for w in ArkUpdateWatcher._BULLET_SENT_STARTS)
            )
            if is_short:
                short_buf.append(s)
            else:
                flush()
                merged.append(s)
        flush()
        return merged[:max(1, int(limit))]

    @staticmethod
    def format_changes(changes: List[Dict[str, Any]], lang: str = "en") -> str:
        zh_mode = str(lang or "en").strip().lower() != "en"
        changes = ArkUpdateWatcher._merge_changes(changes)
        lines = ["【方舟：生存飞升 · 更新公告】检测到新版本"]
        used_arkbaike = False
        for r in changes:
            src = str(r.get("source") or "")
            if src == "arkbaike":
                used_arkbaike = True
                title = (r.get("title_zh") if zh_mode else r.get("title_en")) or r.get("title_en") or r.get("version") or "?"
                if zh_mode:
                    title = ArkUpdateWatcher.localize_patch_names(title)
                tag = (("官方 MOD 更新" if r.get("is_mod") else "官方补丁日志") if zh_mode
                       else ("Official Mod Update" if r.get("is_mod") else "Official Patch Notes"))
                line = f"◆ {tag}：{title}" if zh_mode else f"◆ {tag}: {title}"
                date = str(r.get("date") or "")[:10]
                if date:
                    line += f"（{date}）" if zh_mode else f" ({date})"
                lines.append(line)
                bl = r.get("bullets_zh" if zh_mode else "bullets_en") or []
                if zh_mode:
                    for b in ArkUpdateWatcher._compact_bullets(bl, limit=5):
                        lines.append("  · " + ArkUpdateWatcher.localize_patch_names(b)[:150])
                else:
                    for b in bl[:6]:
                        lines.append("  · " + ArkUpdateWatcher._clean_patch_line(b)[:150])
                if r.get("observed_server_build"):
                    lines.append(("  官服实际构建：" if zh_mode else "  Official server build: ") + str(r["observed_server_build"]))
                continue
            blk: List[str] = []
            if src == "discord":
                ver = r.get("version") or "?"
                head = str(r.get("headline") or "").strip()
                ts = str(r.get("timestamp") or "")[:10]
                line = f"◆ 官方 Discord：{ver}"
                if head:
                    line += f" · {head}"
                if ts:
                    line += f"（{ts}）"
                blk.append(line)
                body = [ln.strip() for ln in str(r.get("content") or "").splitlines() if ln.strip()]
                for ln in body[:5]:
                    blk.append("  " + ln[:140])
            elif src == "dinoindex":
                line = f"◆ dinoindex 补丁：{r.get('version') or '?'}"
                if r.get("kind"):
                    line += f" · {r.get('kind')}"
                if r.get("date"):
                    line += f"（{str(r.get('date'))[:10]}）"
                blk.append(line)
                bl = ArkUpdateWatcher._compact_bullets(r.get("bullets") or [], limit=4) if zh_mode else (r.get("bullets") or [])[:4]
                for b in bl:
                    blk.append("  · " + str(b)[:130])
                if r.get("observed_server_build"):
                    blk.append("  官服实际构建：" + str(r["observed_server_build"]))
            elif src == "steamcmd-build":
                blk.append("◆ SteamCMD 服务器端构建号：" + str(r.get("buildid") or "?"))
            else:
                blk.append(f"◆ {src}：{ArkUpdateWatcher._brief(r)}")
            if zh_mode:
                blk = translate_ark_text("\n".join(blk)).split("\n")
            lines.extend(blk)
        if used_arkbaike:
            lines.append("完整补丁列表：https://arkbaike.com/patches")
        lines.append("（更新服务器前请提前通知玩家并备份存档）")
        text = "\n".join(lines)
        return text[:3800]

    @staticmethod
    def _expand_arkbaike(results: List[Dict[str, Any]], per_source: int = 6) -> List[Dict[str, Any]]:
        """手动查询/测试推送时把 arkbaike 包展开成前几条候选补丁，再由 _pick_latest_highlights 挑选精简。"""
        out: List[Dict[str, Any]] = []
        for r in results:
            if r.get("source") == "arkbaike" and r.get("ok") and isinstance(r.get("items"), list) and r["items"]:
                out.extend(dict(it) for it in r["items"][:per_source] if isinstance(it, dict))
            else:
                out.append(r)
        return out

    def _pick_latest_highlights(self, results: List[Dict[str, Any]], max_items: int = 2) -> List[Dict[str, Any]]:
        """手动「更新公告」/测试推送：跨源去重后优先挑最新的 1 条官方 MOD 补丁 + 1 条最新本体补丁（最多 2 条），
        避免把一堆不同来源的重复版本和旧论坛帖一次性糊到群里。"""
        expanded = self._expand_arkbaike(results, per_source=6)
        cands = [r for r in expanded
                 if r.get("ok") and (r.get("version") or r.get("network_version") or r.get("key") or r.get("buildid"))]
        merged = [r for r in self._merge_changes(cands) if r.get("source") != "steamcmd-build"]
        if not merged:
            merged = self._merge_changes(cands)
        mod = next((r for r in merged if r.get("is_mod")), None)
        base = next((r for r in merged if not r.get("is_mod")), None)
        chosen = [r for r in (mod, base) if r is not None][:max_items]
        # 按 merged 原始时间顺序输出
        return [r for r in merged if r in chosen]

    async def _push_groups(self, cfg: Dict[str, Any], message: str) -> Dict[str, Any]:
        """更新公告单独推送：只发到 ark_update.group_ids 里填写的群（可多个，逗号分隔）。"""
        gids = _norm_group_ids(cfg.get("group_ids"))
        if not gids:
            return {"ok": False, "sent": [], "failed": [],
                    "error": "还没有设置更新公告推送群号：请在面板「订阅 ARK 官方更新公告」里填写群号（多个用逗号分隔）并保存"}
        return await self.bridge.send_groups(gids, text=message)

    async def build_latest_message(self, cfg: Optional[Dict[str, Any]] = None) -> str:
        """群指令「@机器人 方舟更新/更新日志/更新」用：获取当前各源最新版本整理成公告（正式标题，不含测试字样）。"""
        cfg = self._cfg(cfg)
        results = await self._collect(cfg)
        picked = self._pick_latest_highlights(results, max_items=2)
        if not picked:
            return ""
        lang = "en" if str(cfg.get("lang") or "zh").strip().lower() == "en" else "zh"
        return self.format_changes(picked, lang=lang).replace(
            "【方舟：生存飞升 · 更新公告】检测到新版本",
            "【方舟：生存飞升 · 更新公告】最新版本", 1)

    async def send_latest_notice(self, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """测试按钮：把当前各更新源抓到的最新重点补丁（跨源去重、1 MOD + 1 本体）整理成一条精简公告发到 QQ 群。"""
        cfg = self._cfg(cfg)
        results = await self._collect(cfg)
        picked: List[Dict[str, Any]] = self._pick_latest_highlights(results, max_items=2)
        errors = {str(r.get("source") or ""): str(r.get("error") or r.get("note") or "")
                  for r in results if not r.get("ok")}
        if not picked:
            summary = "；".join(f"{k} 失败：{v}" for k, v in errors.items() if v) or "没有可用的更新源"
            return {"ok": False, "error": "没有获取到更新公告内容：" + summary[:300],
                    "errors": errors, "results": results}
        lang = "en" if str(cfg.get("lang") or "zh").strip().lower() == "en" else "zh"
        message = self.format_changes(picked, lang=lang).replace(
            "【方舟：生存飞升 · 更新公告】检测到新版本",
            "【方舟：生存飞升 · 更新公告】最新版本（测试消息）", 1)
        res = await self._push_groups(cfg, message)
        if not res.get("ok"):
            return {"ok": False,
                    "error": "发群失败：" + (res.get("error") or "QQ 机器人未连接，或还没设置目标群号"),
                    "message": message, "errors": errors, "results": results,
                    "sent": res.get("sent") or [], "failed": res.get("failed") or []}
        summary = "；".join(f"{r.get('source')} {self._brief(r)}" for r in picked)
        self.bridge.log_event("ark", "已把最近一次更新公告发到 QQ 群（测试）" +
                              (f"：{res.get('sent')}" if res.get("sent") else "") + " " + summary)
        return {"ok": True, "message": message, "errors": errors, "results": results, "summary": summary,
                "sent": res.get("sent") or [], "failed": res.get("failed") or [], "warning": res.get("error") or ""}

    # ---------------- 单轮检测 / 循环 ----------------

    async def check_once(self, cfg: Optional[Dict[str, Any]] = None, push: Optional[bool] = None,
                         save_state: bool = True) -> Dict[str, Any]:
        cfg = self._cfg(cfg)
        self.checking = True
        self.last_error = ""
        try:
            results = await self._collect(cfg)
            # 同轮多源同时变化时，按优先级处理（arkbaike 中文最全 > discord 官方原文 > dinoindex），保证去重留下最优源
            _src_order = {"arkbaike": 0, "discord": 1, "dinoindex": 2, "survivetheark-forum": 4}
            results = sorted(results, key=lambda x: _src_order.get(str(x.get("source") or ""), 3))
            state = self._load_state()
            sources_state: Dict[str, Any] = state["sources"]
            notified: Dict[str, str] = state["notified"]
            changes: List[Dict[str, Any]] = []
            baseline: List[str] = []
            update_map: Dict[str, Any] = {}
            batch_dk: set = set()  # 同一轮里跨源也按版本去重（arkbaike 已收的补丁，dinoindex 同轮不再重复发）
            for r in results:
                if not r.get("ok"):
                    continue
                if r.get("source") == "arkbaike" and isinstance(r.get("items"), list):
                    items = [it for it in r["items"] if isinstance(it, dict) and it.get("id")]
                    if not items:
                        continue
                    cur_ids = [str(it["id"]) for it in items]
                    now_iso = dt.datetime.now().isoformat(timespec="seconds")
                    entry_state = {
                        "key": cur_ids[0], "ids": cur_ids,
                        "version": r.get("version") or "", "seen_at": now_iso,
                    }
                    prev = sources_state.get("arkbaike")
                    prev_key = (prev or {}).get("key")
                    if prev is None or prev_key is None:
                        # 首次见到 arkbaike 源只记基线（不把镜像里已有的历史补丁刷到群里）
                        baseline.append("arkbaike")
                        update_map["arkbaike"] = entry_state
                        continue
                    known_ids = set(str(x) for x in (prev.get("ids") or [prev_key]))
                    new_items = [it for it in reversed(items) if str(it["id"]) not in known_ids]
                    update_map["arkbaike"] = entry_state  # 发群失败时下面会 pop 掉，下轮按旧 ids 重试
                    for it in new_items[-6:]:
                        c = dict(it)
                        dk = self._dedupe_key(c)
                        if dk and (dk in notified or dk in batch_dk):
                            continue
                        if dk:
                            batch_dk.add(dk)
                        changes.append(c)
                    continue
                if not r.get("key"):
                    continue
                src = str(r["source"])
                key = str(r["key"])
                old = (sources_state.get(src) or {}).get("key")
                entry = {"key": key,
                         "version": r.get("version") or r.get("network_version") or r.get("buildid") or "",
                         "seen_at": dt.datetime.now().isoformat(timespec="seconds")}
                if old is None:
                    baseline.append(src)
                    update_map[src] = entry
                elif str(old) != key:
                    dk = self._dedupe_key(r)
                    if dk and (dk in notified or dk in batch_dk):
                        # 其它源已经播报过同一版本（历史或本轮前面已收集），只更新基线，不重复发群
                        update_map[src] = entry
                    else:
                        if dk:
                            batch_dk.add(dk)
                        changes.append(r)
                        update_map[src] = entry
            should_push = cfg["enabled"] if push is None else bool(push)
            pushed = False
            push_err = ""
            message = ""
            if changes:
                changes = self._merge_changes(changes)
            if changes:
                lang = "en" if str(cfg.get("lang") or "zh").strip().lower() == "en" else "zh"
                if should_push and cfg.get("notify_group", True):
                    # 超过 3 条时分批发送（每条消息最多 3 条补丁），既避免单条超长刷屏，也不漏推
                    batches = [changes[i:i + 3] for i in range(0, len(changes), 3)]
                    all_ok = True
                    last_err = ""
                    sent_msgs: List[str] = []
                    for bi, batch in enumerate(batches):
                        msg = self.format_changes(batch, lang=lang)
                        push_res = await self._push_groups(cfg, msg)
                        if not push_res.get("ok"):
                            all_ok = False
                            last_err = push_res.get("error") or "QQ 机器人未连接或没设置群号"
                            break
                        sent_msgs.append(msg)
                        if bi < len(batches) - 1:
                            await asyncio.sleep(1.2)
                    if all_ok:
                        pushed = True
                        message = "\n".join(sent_msgs)
                        for r in changes:
                            dk = self._dedupe_key(r)
                            if dk:
                                notified[dk] = time.strftime("%Y-%m-%d %H:%M:%S")
                        self.last_push_at = time.time()
                        self.last_push_text = (sent_msgs[0] if sent_msgs else "")[:200]
                        summary = "；".join(self._brief(r) for r in changes)
                        self.bridge.log_event("ark", f"检测到方舟版本更新，已发 QQ 群：{summary}")
                    else:
                        push_err = ("检测到更新但发群失败（" + str(last_err) + "），下一轮会重试")
                        self.bridge.log_event("warn", push_err)
                        for src_k in {str(r.get("source")) for r in changes}:
                            update_map.pop(src_k, None)
                else:
                    message = self.format_changes(changes, lang=lang)
                    self.bridge.log_event(
                        "ark", "检测到方舟版本变化（未开启推送或临时检测）：" +
                        "；".join(self._brief(r) for r in changes))
            if save_state:
                sources_state.update(update_map)
                if len(notified) > 300:
                    for k in list(notified.keys())[:-200]:
                        notified.pop(k, None)
                self._save_state({"sources": sources_state, "notified": notified})
            self.last_check_at = time.time()
            self.last_check_ok = True
            versions: Dict[str, str] = {}
            errors: Dict[str, str] = {}
            parts: List[str] = []
            for r in results:
                src = str(r.get("source") or "")
                if r.get("ok"):
                    versions[src] = self._brief(r)
                    parts.append(f"{src} {self._brief(r)}")
                else:
                    note = str(r.get("error") or r.get("note") or "")
                    if note:
                        errors[src] = note
                        if r.get("error"):
                            parts.append(f"{src} 失败：{note}")
            self.last_result = {"versions": versions, "errors": errors}
            self.last_summary = "；".join(parts)[:400]
            self.last_error = push_err
            if baseline:
                self.bridge.log_event("ark", f"已记录方舟当前版本基线（{len(baseline)} 个源），后续版本变化才会提醒")
            return {"ok": True, "results": results, "changes": changes, "baseline": baseline,
                    "pushed": pushed, "message": message, "summary": self.last_summary,
                    "versions": versions, "errors": errors}
        finally:
            self.checking = False

    async def _run(self) -> None:
        while True:
            try:
                cfg = self._cfg()
                if cfg["enabled"]:
                    await self.check_once(cfg)
                    timeout = float(cfg["interval_sec"])
                else:
                    timeout = 2.0
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("ARK 更新监测循环异常")
                await asyncio.sleep(5.0)

    def status(self) -> Dict[str, Any]:
        cfg = self._cfg()
        alive = bool(self._task is not None and not self._task.done())
        return {
            "enabled": bool(cfg["enabled"]),
            "running": bool(cfg["enabled"] and alive),
            "checking": self.checking,
            "interval_sec": cfg["interval_sec"],
            "last_check_at": int(self.last_check_at),
            "last_check_ok": self.last_check_ok,
            "last_summary": self.last_summary,
            "last_error": self.last_error,
            "last_result": self.last_result or {},
            "last_push_text": self.last_push_text,
            "state_file": str(self.state_path()),
        }


HANHUA_DEFAULT_LOG_URL = "https://my.feishu.cn/wiki/Uoa2wrkEVi7S5skfpZuc2To2nBd"
HANHUA_DEFAULT_FILE_URL = "https://my.feishu.cn/wiki/ZipZwbSwZipThMkiFrHcibeCn6e"


def parse_hanhua_changelog(html: str, file_url: str = "") -> Dict[str, Any]:
    """解析飞书 Wiki 更新日志页面（内嵌 clientVars 的 block_map），返回最新版本与推送文案。

    版本标题为 heading4（如 `V10.3.1  2038年12月2日`），日期存于 reminder 行内组件的 expire_time（UTC+8）；
    条目为 bullet / ordered 块，遇 divider 或下一版本标题结束（自动忽略灰色备注 text 块）。
    """
    marker = "clientVars: Object("
    idx = html.find(marker)
    if idx < 0:
        raise ValueError("飞书页面中未找到 clientVars 数据（可能需要登录或页面结构已变化）")
    start = idx + len(marker)
    obj, _ = json.JSONDecoder().raw_decode(html[start:].lstrip())
    data = obj.get("data") if isinstance(obj.get("data"), dict) and "block_map" in obj.get("data", {}) else obj
    block_map = data.get("block_map") or {}
    if not isinstance(block_map, dict) or not block_map:
        raise ValueError("飞书页面 block_map 为空")

    tz_cn = dt.timezone(dt.timedelta(hours=8))

    def _render_text(text: Dict[str, Any]) -> str:
        iat = (text or {}).get("initialAttributedTexts") or {}
        raw_text = iat.get("text") or {}
        base = raw_text.get("0", "") if isinstance(raw_text, dict) else ""
        attribs = (iat.get("attribs") or {}).get("0", "")
        apool = (text or {}).get("apool") or {}
        num_to = apool.get("numToAttrib") or {}
        pos = 0
        out: List[str] = []
        cur_attrs: Dict[str, Any] = {}
        for m in re.finditer(r"\*([0-9a-z]+)|\+([0-9a-z]+)", attribs or ""):
            if m.group(1) is not None:
                entry = num_to.get(m.group(1)) or []
                if isinstance(entry, list) and entry:
                    k, v = entry[0], entry[1]
                    if v in ("false", None, ""):
                        cur_attrs.pop(k, None)
                    else:
                        cur_attrs[k] = v
            else:
                n = int(m.group(2), 36)
                seg = base[pos:pos + n]
                pos += n
                ic = cur_attrs.get("inline-component")
                if ic:
                    try:
                        meta = json.loads(ic)
                        if meta.get("type") == "reminder":
                            exp = (meta.get("data") or {}).get("expire_time")
                            if exp:
                                d = dt.datetime.fromtimestamp(int(exp) / 1000, tz_cn)
                                seg = f"{d.year}年{d.month}月{d.day}日"
                    except Exception:  # noqa: BLE001
                        pass
                out.append(seg)
        if pos < len(base):
            out.append(base[pos:])
        return "".join(out).strip()

    root_children: List[str] = []
    for b in block_map.values():
        bd = (b or {}).get("data") or {}
        if bd.get("type") == "page" and isinstance(bd.get("children"), list):
            root_children = bd["children"]
            break
    if not root_children:
        raise ValueError("飞书页面未找到根节点 children")

    entries: List[Dict[str, Any]] = []
    i = 0
    while i < len(root_children):
        b = block_map.get(root_children[i])
        bd = (b or {}).get("data") or {}
        if bd.get("type") != "heading4":
            i += 1
            continue
        title = re.sub(r"\s+", " ", _render_text(bd.get("text") or {})).strip()
        # 标题保留版本号与日期间的双空格展示格式：从原始渲染文本中提取
        raw_title = _render_text(bd.get("text") or {}).strip()
        ver_m = re.match(r"([Vv]\d+(?:\.\d+)*)", title)
        version = ver_m.group(1) if ver_m else title.split(" ")[0]
        dm = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", raw_title)
        date_str = f"{int(dm.group(1))}年{int(dm.group(2))}月{int(dm.group(3))}日" if dm else ""
        bullets: List[str] = []
        j = i + 1
        while j < len(root_children):
            b2 = block_map.get(root_children[j])
            bd2 = (b2 or {}).get("data") or {}
            t2 = bd2.get("type")
            if t2 in ("divider", "heading1", "heading2", "heading3", "heading4"):
                break
            if t2 in ("bullet", "ordered"):
                txt = re.sub(r"\s+", " ", _render_text(bd2.get("text") or {})).strip()
                if txt:
                    bullets.append(txt)
            j += 1
        if version and bullets:
            head = f"汉化补丁文件更新日志：{version}  {date_str}" if date_str else f"汉化补丁文件更新日志：{version}"
            entries.append({
                "version": version,
                "date": date_str,
                "title": raw_title,
                "key": f"{version}|{date_str}",
                "bullets": bullets,
                "head": head,
            })
        i = max(j, i + 1)

    if not entries:
        raise ValueError("飞书更新日志中未解析到任何版本条目（heading4 + bullet）")
    latest = entries[0]
    fu = (file_url or HANHUA_DEFAULT_FILE_URL).strip()
    message = latest["head"] + "\n" + "\n".join(f"- {x}" for x in latest["bullets"])
    if fu:
        message += "\n更新文件：" + fu
    return {"ok": True, "latest": latest, "count": len(entries), "message": message}


class HanHuaUpdateWatcher:
    """定时监测民间汉化补丁飞书更新日志：首次只记基线不推送；之后版本变化时只发 hanhua_update.group_ids。"""

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self._task: Optional[asyncio.Task] = None
        self._wake = asyncio.Event()
        self.last_check_at: float = 0.0
        self.last_check_ok = False
        self.last_error = ""
        self.last_summary = ""
        self.last_push_at: float = 0.0
        self.last_push_text = ""
        self.checking = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="hanhua-update-watcher")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def wake(self) -> None:
        self._wake.set()

    def _cfg(self, override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        merged = dict(self.bridge.config.get("hanhua_update") or {})
        if isinstance(override, dict):
            merged.update(override)
        return normalize_config({"hanhua_update": merged})["hanhua_update"]

    def state_path(self) -> Path:
        return self.bridge.config_path.parent / "hanhua_update_state.json"

    def _load_state(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.state_path().read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return {"key": str(data.get("key") or ""), "version": str(data.get("version") or ""),
                        "notified": data.get("notified") if isinstance(data.get("notified"), dict) else {}}
        except Exception:  # noqa: BLE001
            pass
        return {"key": "", "version": "", "notified": {}}

    def _save_state(self, state: Dict[str, Any]) -> None:
        try:
            p = self.state_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, p)
        except OSError as exc:
            log.warning("保存汉化补丁监测状态失败 %s: %s", self.state_path(), exc)

    async def _fetch_text(self, url: str, timeout: float = 35) -> str:
        """读取飞书文档：使用独立 CookieJar 跟随飞书 302 登录态跳转（复用无 Cookie 会话容易循环重定向）。"""
        headers = {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"),
            "Accept-Language": "zh-CN,zh;q=0.9",
        }

        async def _once(ssl_arg: Any = None) -> str:
            connector = aiohttp.TCPConnector(ssl=ssl_arg) if ssl_arg is not None else None
            async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(), connector=connector) as sess:
                async with sess.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    return await resp.text(errors="replace")

        try:
            return await _once()
        except Exception as exc:  # noqa: BLE001
            text = str(exc).lower()
            if "certificate_verify_failed" not in text and "certificate verify failed" not in text:
                raise
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return await _once(ctx)

    async def _push_groups(self, cfg: Dict[str, Any], message: str) -> Dict[str, Any]:
        gids = _norm_group_ids(cfg.get("group_ids"))
        if not gids:
            return {"ok": False, "sent": [], "failed": [],
                    "error": "还没有设置汉化补丁推送群号：请在面板「民间汉化补丁更新监控」里填写群号并保存"}
        return await self.bridge.send_groups(gids, text=message)

    async def check_once(self, cfg: Optional[Dict[str, Any]] = None, push: Optional[bool] = None,
                         save_state: bool = True) -> Dict[str, Any]:
        cfg = self._cfg(cfg)
        self.checking = True
        self.last_error = ""
        try:
            html = await self._fetch_text(cfg["log_url"])
            parsed = parse_hanhua_changelog(html, cfg.get("file_url") or "")
            latest = parsed["latest"]
            state = self._load_state()
            old_key = state.get("key") or ""
            notified = state.get("notified") or {}
            message = parsed["message"]
            baseline = not old_key
            should_push = cfg["enabled"] if push is None else bool(push)
            pushed = False
            changed = bool(old_key and old_key != latest["key"])
            push_err = ""

            if baseline or not changed:
                if save_state:
                    state["key"] = latest["key"]
                    state["version"] = latest["version"]
                    self._save_state(state)
                if baseline:
                    self.bridge.log_event("hanhua", f"已记录汉化补丁当前版本基线 {latest['version']}，后续版本变化才会提醒")
            else:
                dk = latest["version"].lower()
                if dk in notified:
                    if save_state:
                        state["key"] = latest["key"]
                        state["version"] = latest["version"]
                        self._save_state(state)
                elif should_push:
                    pres = await self._push_groups(cfg, message)
                    if pres.get("ok"):
                        pushed = True
                        notified[dk] = time.strftime("%Y-%m-%d %H:%M:%S")
                        if len(notified) > 200:
                            for k in list(notified.keys())[:-100]:
                                notified.pop(k, None)
                        state["key"] = latest["key"]
                        state["version"] = latest["version"]
                        state["notified"] = notified
                        if save_state:
                            self._save_state(state)
                        self.last_push_at = time.time()
                        self.last_push_text = message[:200]
                        self.bridge.log_event("hanhua", f"检测到汉化补丁更新 {latest['version']}，已发 QQ 群：{pres.get('sent')}")
                    else:
                        push_err = "检测到汉化补丁更新但发群失败（" + (pres.get("error") or "QQ 机器人未连接或没设置群号") + "），下一轮会重试"
                        self.last_error = push_err
                        self.bridge.log_event("warn", push_err)
                else:
                    self.bridge.log_event("hanhua", f"检测到汉化补丁版本变化（未开启推送或临时检测）：{latest['version']}")

            self.last_check_at = time.time()
            self.last_check_ok = True
            self.last_summary = f"当前最新 {latest['version']} {latest['date']}（共解析 {parsed['count']} 个版本）"
            return {
                "ok": True, "version": latest["version"], "date": latest["date"],
                "key": latest["key"], "baseline": baseline, "changed": changed,
                "pushed": pushed, "message": message, "summary": self.last_summary,
                "error": push_err,
            }
        finally:
            self.checking = False

    async def build_latest_message(self, cfg: Optional[Dict[str, Any]] = None) -> str:
        """群指令「@机器人 汉化补丁/补丁/汉化」用：读取飞书最新版本日志 + 更新文件下载链接（正式文案）。"""
        cfg = self._cfg(cfg)
        html = await self._fetch_text(cfg["log_url"])
        return str(parse_hanhua_changelog(html, cfg.get("file_url") or "")["message"] or "")

    async def send_latest_notice(self, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """测试推送：把当前飞书最新版本公告按正式推送格式发到 hanhua_update.group_ids（不改基线）。"""
        cfg = self._cfg(cfg)
        html = await self._fetch_text(cfg["log_url"])
        parsed = parse_hanhua_changelog(html, cfg.get("file_url") or "")
        message = parsed["message"]
        res = await self._push_groups(cfg, message)
        if not res.get("ok"):
            return {"ok": False, "error": "发群失败：" + (res.get("error") or "QQ 机器人未连接，或还没设置目标群号"),
                    "message": message, "sent": res.get("sent") or [], "failed": res.get("failed") or []}
        latest = parsed["latest"]
        self.last_push_at = time.time()
        self.last_push_text = message[:200]
        self.bridge.log_event("hanhua", f"已发送汉化补丁测试公告 {latest['version']} 到 QQ 群：{res.get('sent')}")
        return {"ok": True, "message": message, "version": latest["version"],
                "sent": res.get("sent") or [], "failed": res.get("failed") or [], "warning": res.get("error") or ""}

    async def _run(self) -> None:
        while True:
            try:
                cfg = self._cfg()
                if cfg["enabled"]:
                    await self.check_once(cfg)
                    timeout = float(cfg["interval_sec"])
                else:
                    timeout = 2.0
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                self.last_check_ok = False
                log.warning("汉化补丁监测循环异常: %s", exc)
                await asyncio.sleep(5.0)

    def status(self) -> Dict[str, Any]:
        cfg = self._cfg()
        alive = bool(self._task is not None and not self._task.done())
        st = self._load_state()
        return {
            "enabled": bool(cfg["enabled"]),
            "running": bool(cfg["enabled"] and alive),
            "checking": self.checking,
            "interval_sec": cfg["interval_sec"],
            "current_version": st.get("version") or "",
            "last_check_at": int(self.last_check_at),
            "last_check_ok": self.last_check_ok,
            "last_summary": self.last_summary,
            "last_error": self.last_error,
            "last_push_at": int(self.last_push_at),
            "last_push_text": self.last_push_text,
            "state_file": str(self.state_path()),
        }


# ---------------------------------------------------------------------------
#  一键自更新（GitHub Releases + 国内镜像加速下载）与地图数据包按需部署
# ---------------------------------------------------------------------------
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)


def _ver_tuple(v: Any) -> Tuple[int, ...]:
    nums: List[int] = []
    for part in re.split(r"[.\-+]", str(v or "").strip().lstrip("vV"))[:4]:
        m = re.match(r"\d+", part)
        nums.append(int(m.group(0)) if m else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = ctypes.c_ulong(0)
                ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


def _restart_arg_list(argv: List[str]) -> List[str]:
    """提取重启后需要保留的命令行参数（--config / --log-level / --no-web），统一加 --no-open 避免多开浏览器。"""
    out: List[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--config", "--log-level") and i + 1 < len(argv):
            out.extend([a, argv[i + 1]])
            i += 2
            continue
        if a == "--no-web":
            out.append(a)
        i += 1
    out.append("--no-open")
    return out


def _run_apply_update_plan(plan_path: Path) -> int:
    """独立更新器进程入口（在 _update 目录运行，不启动机器人服务，只负责等旧进程退出→备份→替换→重启）。"""
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    target = Path(plan["target_exe"])
    new_exe = Path(plan["new_exe"])
    work_dir = Path(plan["work_dir"])
    version = str(plan.get("version") or "")
    sha256_expect = str(plan.get("sha256") or "").lower()
    args = list(plan.get("args") or ["--no-open"])
    old_pid = int(plan.get("old_pid") or 0)
    log_dir = work_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "update.log"
    state_file = work_dir / "_update" / "last_update.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)

    def _wlog(msg: str) -> None:
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        except OSError:
            pass

    def _state(ok: bool, msg: str) -> None:
        try:
            state_file.write_text(json.dumps({
                "ok": ok, "version": version, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "message": msg,
            }, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _relaunch(exe_path: Path) -> bool:
        try:
            flags = (DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
            subprocess.Popen([str(exe_path)] + args, cwd=str(work_dir),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
            return True
        except Exception as exc:  # noqa: BLE001
            _wlog(f"重启程序失败：{exc}")
            return False

    _wlog(f"更新器启动：准备更新到 v{version}，等待旧进程 PID={old_pid} 退出…")
    backup = target.with_name(target.name + ".bak")
    replaced = False
    launched = False
    try:
        # 1. 等旧进程退出（最多 45 秒；40 秒后仍未退出的极端情况强制结束）
        t0 = time.monotonic()
        while time.monotonic() - t0 < 45:
            if not _pid_running(old_pid):
                break
            time.sleep(0.5)
        if old_pid and _pid_running(old_pid):
            _wlog("旧进程超时未退出，执行 taskkill 强制结束")
            try:
                subprocess.run(["taskkill", "/PID", str(old_pid), "/T", "/F"], capture_output=True, timeout=10)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.0)

        # 2. 再次校验新 exe 哈希与 PE 头
        if sha256_expect and _file_sha256(new_exe) != sha256_expect:
            raise RuntimeError("新程序文件 SHA-256 校验失败")
        with open(new_exe, "rb") as f:
            if f.read(2) != b"MZ":
                raise RuntimeError("新程序文件不是有效的 Windows exe")

        # 3. 备份旧 exe 到 CrossChat.exe.bak
        if target.exists():
            for attempt in range(20):
                try:
                    shutil.copy2(target, backup)
                    break
                except OSError as exc:
                    if attempt == 19:
                        raise RuntimeError(f"备份旧程序失败：{exc}")
                    time.sleep(0.5)

        # 4. 先复制为 .new 再原子替换（对杀毒软件扫描短暂占用做重试）
        staged = target.with_name(target.name + ".new")
        shutil.copy2(new_exe, staged)
        for attempt in range(60):
            try:
                os.replace(staged, target)
                replaced = True
                break
            except OSError:
                time.sleep(0.5)
        if not replaced:
            raise RuntimeError("替换 CrossChat.exe 超时（文件仍被占用）")
        _wlog("CrossChat.exe 替换完成，正在重新启动…")
        _state(True, f"已更新到 v{version}，正在启动新版本…")
        if _relaunch(target):
            launched = True
            return 0
        raise RuntimeError("新程序启动失败")
    except Exception as exc:  # noqa: BLE001
        _wlog(f"更新失败：{exc}")
        _state(False, f"更新失败：{exc}")
        return 1
    finally:
        # 兜底：只有尚未成功拉起时才在收尾时重启目标程序，绝不让服务器挂空也不会双开
        if not launched:
            try:
                time.sleep(0.5)
                _wlog(f"更新器收尾，拉起 {target}")
                if not target.exists() and backup.exists():
                    os.replace(backup, target)
                _relaunch(target)
            except Exception as exc:  # noqa: BLE001
                _wlog(f"收尾拉起异常：{exc}")


class SelfUpdater:
    """检查 GitHub Releases 最新版本，优先国内镜像下载新 exe 并 SHA-256 校验，交给独立更新器替换重启。"""

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self.manifest: Optional[Dict[str, Any]] = None
        self._manifest_ts: float = 0.0
        self._fetch_lock = asyncio.Lock()
        self.checking: bool = False
        self.phase: str = "idle"  # idle / downloading / installing / restarting / error
        self.percent: float = 0.0
        self.downloaded: int = 0
        self.total: int = 0
        self.message: str = ""
        self.error: str = ""
        self.last_check_text: str = ""
        self._loop_task: Optional[asyncio.Task] = None
        self._apply_task: Optional[asyncio.Task] = None

    def repo(self) -> str:
        cfg = self.bridge.config.get("update") or {}
        return str(cfg.get("repo") or UPDATE_DEFAULT_REPO).strip() or UPDATE_DEFAULT_REPO

    def mirrors(self) -> List[str]:
        cfg = self.bridge.config.get("update") or {}
        m = cfg.get("mirrors")
        if not isinstance(m, list) or not m:
            m = UPDATE_DEFAULT_MIRRORS
        return [str(x).strip() for x in m if str(x).strip()]

    def is_newer(self) -> bool:
        if not self.manifest or not self.manifest.get("version"):
            return False
        return _ver_tuple(self.manifest["version"]) > _ver_tuple(VERSION)

    def status(self) -> Dict[str, Any]:
        return {
            "current": VERSION,
            "available": self.is_newer(),
            "latest_version": str((self.manifest or {}).get("version") or ""),
            "checking": self.checking,
            "phase": self.phase,
            "percent": self.percent,
            "downloaded": self.downloaded,
            "total": self.total,
            "message": self.message,
            "error": self.error,
            "frozen": FROZEN,
            "last_check": self.last_check_text,
        }

    def start(self) -> None:
        self._loop_task = asyncio.create_task(self._loop(), name="self-updater-check")

    async def close(self) -> None:
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._loop_task = None
        # 注意：不要在这里取消 _apply_task 之外的新动作；真正退出时 _apply_task 若还在下载会被进程退出自然回收

    async def _loop(self) -> None:
        try:
            await asyncio.sleep(10.0)  # 启动后先让面板和机器人连上，再后台查更新
            while True:
                cfg = self.bridge.config.get("update") or {}
                if cfg.get("auto_check", True) and self.phase not in ("downloading", "installing", "restarting"):
                    try:
                        await self.check_now()
                    except Exception as exc:  # noqa: BLE001
                        log.debug("后台检查更新失败（不影响使用）：%s", exc)
                try:
                    interval = int(cfg.get("check_interval_sec") or 180)
                except (TypeError, ValueError):
                    interval = 180
                await asyncio.sleep(max(60, min(3600, interval)))
        except asyncio.CancelledError:
            raise

    def _normalize_manifest(self, data: Dict[str, Any]) -> Dict[str, Any]:
        m = dict(data or {})
        m["version"] = str(m.get("version") or "").strip().lstrip("vV")
        if not m["version"]:
            raise RuntimeError("版本清单缺少版本号")
        m["tag"] = str(m.get("tag") or f"v{m['version']}")
        m["notes"] = str(m.get("notes") or "")
        m["published_at"] = str(m.get("published_at") or "")
        m["exe"] = m.get("exe") if isinstance(m.get("exe"), dict) else {}
        m["mapdata"] = m.get("mapdata") if isinstance(m.get("mapdata"), dict) else {}
        return m

    def _manifest_from_release_api(self, rel: Dict[str, Any]) -> Dict[str, Any]:
        tag = str(rel.get("tag_name") or "")
        ver = tag.lstrip("vV")
        exe: Dict[str, Any] = {}
        mapdata: Dict[str, Any] = {}
        for a in rel.get("assets") or []:
            if not isinstance(a, dict):
                continue
            name = str(a.get("name") or "")
            item = {
                "name": name,
                "size": int(a.get("size") or 0),
                "url": str(a.get("browser_download_url") or ""),
                "asset_id": a.get("id"),
                "sha256": str(a.get("digest") or "").lower().replace("sha256:", "").strip(),
            }
            if name.lower().endswith(".exe") and name.startswith("CrossChat-") and "-mapdata" not in name.lower():
                exe = item
            elif name.lower().endswith(".zip") and "mapdata" in name.lower():
                mapdata = item
        return self._normalize_manifest({
            "version": ver,
            "tag": tag or f"v{ver}",
            "notes": str(rel.get("body") or ""),
            "published_at": str(rel.get("published_at") or ""),
            "exe": exe,
            "mapdata": mapdata,
        })

    async def fetch_manifest(self, force: bool = False) -> Dict[str, Any]:
        if not force and self.manifest and (time.monotonic() - self._manifest_ts) < 60.0:
            return self.manifest
        async with self._fetch_lock:
            if not force and self.manifest and (time.monotonic() - self._manifest_ts) < 60.0:
                return self.manifest
            session = self.bridge.session
            if session is None:
                raise RuntimeError("网络会话尚未就绪")
            repo = self.repo()
            bust = int(time.time())
            rel_page = f"https://github.com/{repo}/releases/latest/download/version.json?t={bust}"
            hrefs: List[Tuple[str, str]] = []
            for m in self.mirrors():
                hrefs.append((f"镜像 {urllib.parse.urlsplit(m).netloc or m}", m.rstrip("/") + "/" + rel_page))
            api_rel = f"https://api.github.com/repos/{repo}/releases/latest"
            hrefs.append(("GitHub API", api_rel))
            hrefs.append(("GitHub 直链", rel_page))

            errs: List[str] = []
            timeout = aiohttp.ClientTimeout(total=16, sock_connect=6, sock_read=12)
            headers = {"User-Agent": "CrossChat-Updater", "Accept": "application/json"}
            for label, url in hrefs:
                try:
                    async with session.get(url, timeout=timeout, headers=headers) as resp:
                        if resp.status != 200:
                            raise RuntimeError(f"HTTP {resp.status}")
                        data = await resp.json(content_type=None)
                        if not isinstance(data, dict):
                            raise RuntimeError("返回不是 JSON 对象")
                        if url == api_rel:
                            # 优先读取随包上传的 version.json（含精确 sha256 / asset_id），读不到则由 release 字段组装
                            vj_asset = next((a for a in (data.get("assets") or [])
                                             if isinstance(a, dict) and a.get("name") == "version.json"), None)
                            if vj_asset and vj_asset.get("url"):
                                try:
                                    h2 = {"User-Agent": "CrossChat-Updater", "Accept": "application/octet-stream"}
                                    async with session.get(vj_asset["url"], headers=h2,
                                                           timeout=aiohttp.ClientTimeout(total=12)) as r2:
                                        if r2.status == 200:
                                            d2 = await r2.json(content_type=None)
                                            if isinstance(d2, dict) and d2.get("version"):
                                                self.manifest = self._normalize_manifest(d2)
                                                self._manifest_ts = time.monotonic()
                                                self.last_check_text = time.strftime("%H:%M:%S")
                                                self.checking = False
                                                return self.manifest
                                except Exception:  # noqa: BLE001
                                    pass
                            manifest = self._manifest_from_release_api(data)
                        else:
                            manifest = self._normalize_manifest(data)
                    self.manifest = manifest
                    self._manifest_ts = time.monotonic()
                    self.last_check_text = time.strftime("%H:%M:%S")
                    return manifest
                except Exception as exc:  # noqa: BLE001
                    errs.append(f"{label}: {exc}")
            raise RuntimeError("获取更新信息失败（" + "；".join(errs[-3:]) + "）")

    async def check_now(self) -> Dict[str, Any]:
        self.checking = True
        try:
            m = await self.fetch_manifest(force=True)
            return m
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            raise
        finally:
            self.checking = False
            self.last_check_text = time.strftime("%H:%M:%S")

    async def get_info(self, refresh: bool = False) -> Dict[str, Any]:
        err = ""
        stale = (time.monotonic() - self._manifest_ts) > 60.0
        if refresh or (self.manifest is None and self.phase not in ("downloading", "installing", "restarting")) or (stale and self.manifest is not None and refresh):
            try:
                await self.check_now()
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
        elif self.manifest is None and stale:
            try:
                await self.check_now()
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
        st = self.status()
        m = self.manifest or {}
        exe_info = m.get("exe") or {}
        last_result = None
        try:
            rf = BASE_DIR / "_update" / "last_update.json"
            if rf.is_file():
                data = json.loads(rf.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    last_result = data
        except Exception:  # noqa: BLE001
            pass
        st.update({
            "ok": True,
            "notes": str(m.get("notes") or ""),
            "published_at": str(m.get("published_at") or ""),
            "size": int(exe_info.get("size") or 0),
            "asset_name": str(exe_info.get("name") or ""),
            "repo": self.repo(),
            "last_result": last_result,
        })
        if err and not st.get("notes"):
            st["check_error"] = err
        return st

    async def download_asset(self, info: Dict[str, Any], dest: Path, label: str,
                             progress_cb: Any = None, max_seconds: int = 900) -> Path:
        url = str(info.get("url") or "").strip()
        asset_id = info.get("asset_id")
        expected_sha = str(info.get("sha256") or "").strip().lower()
        expected_size = int(info.get("size") or 0)
        if not expected_sha or len(expected_sha) != 64:
            raise RuntimeError(f"{label}清单缺少有效的 SHA-256 校验值，已取消下载以保证安全")
        if not url and not asset_id:
            raise RuntimeError(f"{label}清单缺少下载地址")

        hrefs: List[Tuple[str, str]] = []
        if url:
            for m in self.mirrors():
                hrefs.append((f"镜像 {urllib.parse.urlsplit(m).netloc or m}", m.rstrip("/") + "/" + url))
        if asset_id:
            hrefs.append(("GitHub API 资产直连",
                          f"https://api.github.com/repos/{self.repo()}/releases/assets/{asset_id}"))
        if url:
            hrefs.append(("GitHub 原地址直连", url))

        session = self.bridge.session
        if session is None:
            raise RuntimeError("网络会话尚未就绪")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        errs: List[str] = []
        for src_label, href in hrefs:
            try:
                timeout = aiohttp.ClientTimeout(total=None, sock_connect=12, sock_read=40)
                headers = {"User-Agent": "CrossChat-Updater"}
                if "api.github.com" in href.lower():
                    headers["Accept"] = "application/octet-stream"
                done = 0
                h = hashlib.sha256()
                last_t = time.monotonic()
                last_b = 0
                start_t = last_t
                total = expected_size
                async with session.get(href, timeout=timeout, headers=headers) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    try:
                        total = int(resp.headers.get("Content-Length") or expected_size or 0)
                    except ValueError:
                        total = expected_size
                    if total and expected_size and abs(total - expected_size) > 1024:
                        raise RuntimeError(f"文件大小异常（{total} != {expected_size}），疑似镜像缓存了旧文件")
                    with open(tmp, "wb") as f:
                        async for chunk in resp.content.iter_chunked(65536):
                            if not chunk:
                                continue
                            if time.monotonic() - start_t > max_seconds:
                                raise RuntimeError("该线路下载超时，换下一个源")
                            f.write(chunk)
                            h.update(chunk)
                            done += len(chunk)
                            now = time.monotonic()
                            if progress_cb and now - last_t >= 0.25:
                                last_t, last_b = now, done
                                progress_cb(done, total)
                if expected_size and done != expected_size:
                    raise RuntimeError(f"下载字节数不符（{done} != {expected_size}）")
                digest = h.hexdigest()
                if digest.lower() != expected_sha:
                    raise RuntimeError("SHA-256 校验不一致（文件损坏或被替换），换下一个源")
                with open(tmp, "rb") as f:
                    head = f.read(2)
                if dest.suffix.lower() == ".exe" and head != b"MZ":
                    raise RuntimeError("下载到的不是有效的 exe 程序")
                os.replace(tmp, dest)
                if progress_cb:
                    progress_cb(done, total or done)
                self.bridge.log_event("event", f"{label}下载完成（来源：{src_label}，{_fmt_mb(done)} MB，SHA-256 校验通过）")
                return dest
            except Exception as exc:  # noqa: BLE001
                errs.append(f"{src_label}: {exc}")
                log.warning("%s 下载源 %s 失败：%s", label, src_label, exc)
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
        raise RuntimeError(f"{label}下载失败：" + "；".join(errs[-3:]))

    def start_apply(self) -> Dict[str, Any]:
        if not FROZEN:
            raise ValueError("当前是源码运行模式，不能自动替换 exe（请在打包后的 CrossChat.exe 上使用）")
        if self._apply_task is not None and not self._apply_task.done():
            raise ValueError("更新任务已在进行中，请勿重复点击")
        if self.phase == "restarting":
            raise ValueError("程序正在重启更新中")
        self.error = ""
        self._apply_task = asyncio.create_task(self._apply_task_run(), name="self-update-apply")
        return self.status()

    async def _apply_task_run(self) -> None:
        try:
            if self.manifest is None or not self.manifest.get("version"):
                self.message = "正在获取最新版本信息…"
                await self.fetch_manifest(force=True)
            m = self.manifest or {}
            if not self.is_newer():
                raise RuntimeError(f"当前已是最新版本（v{VERSION}），无需更新")
            info = m.get("exe") or {}
            ver = str(m["version"])
            dest_dir = BASE_DIR / "_update"
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_exe = dest_dir / f"CrossChat-{ver}.exe"

            def _prog(done: int, total: int) -> None:
                self.downloaded = done
                self.total = total
                self.percent = round(min(100.0, done * 100.0 / max(1, total)), 1)
                self.message = f"正在下载新版本 v{ver}：{_fmt_mb(done)} / {_fmt_mb(total)} MB"

            # 若之前已经下载并校验过该版本 exe，直接复用（仍核对 SHA-256）
            expected_sha = str(info.get("sha256") or "").lower()
            if not (dest_exe.is_file() and expected_sha and _file_sha256(dest_exe) == expected_sha):
                self.phase = "downloading"
                self.percent = 0.0
                await self.download_asset(info, dest_exe, f"新版本 v{ver}", progress_cb=_prog, max_seconds=900)
            else:
                self.percent = 100.0
                self.message = f"已存在校验通过的新版本 v{ver} 安装包，直接安装"

            self.phase = "installing"
            self.message = "下载完成且校验通过，正在启动更新器并关闭旧程序…"
            target_exe = Path(sys.executable).resolve()
            plan = {
                "old_pid": os.getpid(),
                "target_exe": str(target_exe),
                "new_exe": str(dest_exe.resolve()),
                "work_dir": str(target_exe.parent),
                "args": _restart_arg_list(sys.argv[1:]),
                "version": ver,
                "sha256": expected_sha,
            }
            plan_path = dest_dir / "update_plan.json"
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
            flags = (DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW) if os.name == "nt" else 0
            subprocess.Popen(
                [str(dest_exe.resolve()), "--apply-update-plan", str(plan_path.resolve())],
                cwd=str(dest_dir), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags, close_fds=True,
            )
            self.phase = "restarting"
            self.percent = 100.0
            self.message = f"正在关闭旧版本并自动安装 v{ver}，面板稍后自动刷新…"
            self.bridge.log_event("event", f"开始一键更新到 CrossChat v{ver}：旧程序将退出并由更新器自动替换重启（QQ 保持后台在线）")

            def _request_stop() -> None:
                ev = getattr(self.bridge, "stop_event", None)
                if ev is not None:
                    ev.set()
                else:
                    os._exit(0)

            loop = asyncio.get_running_loop()
            loop.call_later(1.5, _request_stop)
            # 兜底硬退出：若优雅关闭因外部原因卡住超过 40 秒，强制结束旧进程让更新器接手（配置已提前落盘，安全）
            loop.call_later(40.0, lambda: os._exit(0))
        except Exception as exc:  # noqa: BLE001
            log.exception("一键更新失败")
            self.phase = "error"
            self.error = str(exc)
            self.message = f"更新失败：{exc}"
            self.bridge.log_event("error", f"一键更新失败：{exc}")


class MapDataManager:
    """资源分布地图数据包（约 10MB zip）按需一键下载部署：装到 exe 旁 mapdata/，后续更新本体 exe 不受影响。"""

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self.phase: str = "idle"  # idle / downloading / installing / done / error
        self.percent: float = 0.0
        self.downloaded: int = 0
        self.total: int = 0
        self.message: str = ""
        self.error: str = ""
        self._task: Optional[asyncio.Task] = None

    def install_dir(self) -> Path:
        return BASE_DIR / "mapdata"

    def resolve_data_dir(self) -> Path:
        ext = self.install_dir()
        if (ext / "maps.json").is_file():
            return ext
        bundled = RESOURCE_DIR / "mapdata"
        if (bundled / "maps.json").is_file():
            return bundled
        return ext

    def installed(self) -> bool:
        am = self.bridge.ark_maps
        if am is not None and am.available:
            return True
        return (self.resolve_data_dir() / "maps.json").is_file()

    def installed_version(self) -> str:
        d = self.resolve_data_dir()
        vf = d / ".pack_version"
        if vf.is_file():
            try:
                return vf.read_text(encoding="utf-8").strip()
            except OSError:
                pass
        if (d / "maps.json").is_file():
            return "内置/本地"
        return ""

    def find_local_zip(self) -> Optional[Path]:
        cands: List[Path] = []
        for fixed in (BASE_DIR / "CrossChat-mapdata.zip", BASE_DIR / "mapdata.zip"):
            if fixed.is_file():
                cands.append(fixed)
        for folder in (BASE_DIR, BASE_DIR / "downloads"):
            if folder.is_dir():
                cands.extend(sorted(folder.glob("CrossChat-mapdata-*.zip"),
                                    key=lambda p: p.stat().st_mtime, reverse=True))
        for p in cands:
            try:
                if zipfile.is_zipfile(p):
                    with zipfile.ZipFile(p) as z:
                        if any(n.replace("\\", "/").endswith("maps.json") for n in z.namelist()):
                            return p
            except Exception:  # noqa: BLE001
                continue
        return None

    def status(self) -> Dict[str, Any]:
        m = self.bridge.updater.manifest or {} if self.bridge.updater else {}
        md_info = m.get("mapdata") or {} if isinstance(m, dict) else {}
        latest_pack_ver = str(md_info.get("pack_version") or m.get("version") or "") if md_info else ""
        cur_ver = self.installed_version()
        local_z = self.find_local_zip()
        update_avail = bool(
            self.installed() and latest_pack_ver and cur_ver and cur_ver != "内置/本地"
            and _ver_tuple(latest_pack_ver) > _ver_tuple(cur_ver)
        )
        return {
            "installed": self.installed(),
            "available": bool(self.bridge.ark_maps and self.bridge.ark_maps.available),
            "version": cur_ver,
            "latest_pack_version": latest_pack_ver,
            "pack_update_available": update_avail,
            "pack_size": int(md_info.get("size") or 0),
            "dir": str(self.install_dir()),
            "phase": self.phase,
            "percent": self.percent,
            "downloaded": self.downloaded,
            "total": self.total,
            "message": self.message,
            "error": self.error,
            "local_zip": local_z.name if local_z else "",
        }

    def start_deploy(self) -> Dict[str, Any]:
        if self._task is not None and not self._task.done():
            raise ValueError("地图数据包正在部署中，请稍候")
        self.error = ""
        self.message = ""
        self._task = asyncio.create_task(self._deploy_task(), name="mapdata-deploy")
        return self.status()

    async def _deploy_task(self) -> None:
        tmp_extract: Optional[Path] = None
        staging: Optional[Path] = None
        backup_dir: Optional[Path] = None
        try:
            local_z = self.find_local_zip()
            pack_ver = "local"
            if local_z is not None:
                zip_path = local_z
                self.message = f"检测到本地数据包 {local_z.name}，直接离线安装（不联网）…"
                self.phase = "installing"
                self.percent = 100.0
            else:
                self.phase = "downloading"
                self.percent = 0.0
                self.message = "正在获取地图数据包下载信息（优先国内镜像源）…"
                manifest = await self.bridge.updater.fetch_manifest()
                info = (manifest or {}).get("mapdata") or {}
                if not info.get("sha256") or not info.get("name"):
                    raise RuntimeError("最新发布版本里暂未找到地图数据包，请稍后再试")
                pack_ver = str(info.get("pack_version") or manifest.get("version") or "")
                zip_path = BASE_DIR / "downloads" / str(info["name"])
                # 已有缓存且 SHA-256 正确的直接复用
                if not (zip_path.is_file() and _file_sha256(zip_path) == str(info["sha256"]).lower()):
                    def _prog(done: int, total: int) -> None:
                        self.downloaded = done
                        self.total = total
                        self.percent = round(min(100.0, done * 100.0 / max(1, total)), 1)
                        self.message = f"正在下载地图数据包：{_fmt_mb(done)} / {_fmt_mb(total)} MB"

                    await self.bridge.updater.download_asset(
                        info, zip_path, "地图数据包", progress_cb=_prog, max_seconds=900)
                else:
                    self.percent = 100.0
                    self.message = "本地已有校验通过的地图数据包缓存，直接安装…"

            self.phase = "installing"
            self.percent = 100.0
            self.message = "正在解压地图数据并热加载（无需重启机器人）…"
            loop = asyncio.get_running_loop()

            def _extract() -> Tuple[Path, Path, Optional[Path]]:
                tmp_dir = BASE_DIR / f"_mapdata_extract_{os.getpid()}_{int(time.time())}"
                if tmp_dir.exists():
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                tmp_dir.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(zip_path) as z:
                    if z.testzip() is not None:
                        raise RuntimeError("数据包 zip 已损坏")
                NapCatManager._extract_zip(zip_path, tmp_dir)
                matches = list(tmp_dir.rglob("maps.json"))
                if not matches:
                    raise RuntimeError("数据包内缺少 maps.json，不是有效的地图数据包")
                src_dir = matches[0].parent
                try:
                    idx = json.loads((src_dir / "maps.json").read_text(encoding="utf-8"))
                    if not isinstance(idx, dict) or not idx.get("maps"):
                        raise RuntimeError("maps.json 内容为空")
                except json.JSONDecodeError as exc:
                    raise RuntimeError(f"maps.json 解析失败：{exc}")
                if not (src_dir / "base").is_dir():
                    raise RuntimeError("数据包缺少底图目录 base/")
                (src_dir / ".pack_version").write_text(str(pack_ver or "local"), encoding="utf-8")

                dest_dir = self.install_dir()
                stg = BASE_DIR / "mapdata_staging_new"
                if stg.exists():
                    shutil.rmtree(stg, ignore_errors=True)
                shutil.copytree(src_dir, stg)
                shutil.rmtree(tmp_dir, ignore_errors=True)

                bak: Optional[Path] = None
                if dest_dir.exists():
                    bak = BASE_DIR / f"mapdata_backup_{int(time.time())}"
                    dest_dir.rename(bak)
                try:
                    stg.rename(dest_dir)
                except Exception:
                    if bak and bak.exists() and not dest_dir.exists():
                        bak.rename(dest_dir)
                    raise
                return dest_dir, stg, bak

            dest_dir, staging, backup_dir = await loop.run_in_executor(None, _extract)
            # 热加载到正在运行的 ArkMaps 实例（保留缓存目录，已生成的缓存图也尽量复用）
            if self.bridge.ark_maps is None:
                self.bridge.ark_maps = ArkMaps(dest_dir, BASE_DIR / "map_cache", self.bridge.dinosaur_names,
                                               logger=lambda msg: log.warning("[资源分布] %s", msg),
                                               alias_file=BASE_DIR / DEFAULT_ALIAS_FILENAME)
            else:
                self.bridge.ark_maps.reload_data(dest_dir)
            if not self.bridge.ark_maps.available:
                raise RuntimeError("数据包加载失败：" + (self.bridge.ark_maps.unavailable_reason or "未知原因"))

            # 成功后备份目录清理掉
            if backup_dir and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            # 自动开启资源分布功能开关并落盘（用户只需再填/确认群号即可用）
            self.bridge.config.setdefault("features", {})["resource_map"] = True
            save_config(self.bridge.config_path, self.bridge.config)
            self.phase = "done"
            self.percent = 100.0
            self.message = "地图数据包部署完成，资源分布查询已自动开启"
            self.bridge.log_event("map", f"地图数据包部署完成（数据版本 {pack_ver}），已热加载并自动开启资源分布功能，无需重启")
        except Exception as exc:  # noqa: BLE001
            log.exception("地图数据包部署失败")
            self.phase = "error"
            self.error = str(exc)
            self.message = f"地图数据包部署失败：{exc}"
            self.bridge.log_event("warn", self.message)
        finally:
            # 清理可能残留的解压临时目录
            try:
                for d in BASE_DIR.glob(f"_mapdata_extract_{os.getpid()}_*"):
                    shutil.rmtree(d, ignore_errors=True)
                stg_left = BASE_DIR / "mapdata_staging_new"
                if stg_left.exists():
                    shutil.rmtree(stg_left, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass


class Bridge:
    def __init__(self, config_path: Path, config: Dict[str, Any]):
        self.config_path = config_path
        self.config = config
        self.session: Optional[aiohttp.ClientSession] = None
        self.clients: Dict[asyncio.StreamWriter, PluginClient] = {}
        self.online: Dict[str, set] = {}
        self.events: deque = deque(maxlen=300)
        self.onebot = OneBotManager(self)
        self.napcat = NapCatManager(self)
        self.snowluma = SnowLumaManager(self)
        self.updater = SelfUpdater(self)
        self.mapdata = MapDataManager(self)
        self.dinosaur_names = DinosaurNames()
        try:
            self.ark_maps = ArkMaps(self.mapdata.resolve_data_dir(), BASE_DIR / "map_cache", self.dinosaur_names,
                                    logger=lambda msg: log.warning("[资源分布] %s", msg),
                                    alias_file=BASE_DIR / DEFAULT_ALIAS_FILENAME)
        except Exception as exc:  # noqa: BLE001
            log.exception("初始化资源分布模块失败")
            self.ark_maps = None
            self._ark_maps_error = str(exc)
        self.players = PlayerStore(config_path.parent / "player_bindings.json")
        self.tasks = TasksScheduler(self)
        self.sleep_blocker = SleepBlocker(
            lambda: bool((self.config.get("runtime") or {}).get("prevent_sleep", False))
        )
        self.wake_task = WakeTaskManager(self)
        self.plugin_deployer = PluginDeployer(self)
        self.auto_start = AutoStartMonitor(self)
        self.ark_update = ArkUpdateWatcher(self)
        self.hanhua_update = HanHuaUpdateWatcher(self)
        # eos -> {"map": 地图标识, "since": 本次上线时间戳}（在线状态）
        self.eos_sessions: Dict[str, Dict[str, Any]] = {}
        self.hub_server: Optional[asyncio.AbstractServer] = None
        self.tailers: List[LogTailer] = []
        self.started_at = time.time()
        self._dedupe: Dict[Any, float] = {}
        # 驯服防刷屏：(部落键, 物种键) -> 上次播报的 monotonic 时间（从第一次播报计时，抑制期间不顺延）
        self._tame_tribe_dedupe: Dict[Any, float] = {}
        # 驯服攒批缓冲：全服共享一个队列，元素为已格式化好的单行文本
        self._tame_batch_items: List[str] = []
        self._tame_batch_started: float = 0.0
        self._tame_batch_task: Optional[asyncio.Task] = None
        # 开服提醒状态：日志里 "has successfully started!" 的服务器名 / 上次提醒时间（防重复）
        self._server_names: Dict[str, str] = {}
        self._startup_announced: Dict[str, float] = {}

    # ---------------- lifecycle ----------------

    async def start(self) -> None:
        await self.start_hub()
        self.session = aiohttp.ClientSession()
        self.onebot.start()
        self.tasks.start()
        self.sleep_blocker.start()
        try:
            await asyncio.to_thread(self.wake_task.sync)
        except Exception:  # noqa: BLE001
            log.exception("同步 Windows 唤醒任务失败")
        self.auto_start.start()
        self.ark_update.start()
        self.hanhua_update.start()
        self.napcat.start_watch()
        self.snowluma.start_watch()
        self.start_tailers()
        self._tame_batch_task = asyncio.create_task(self._tame_batch_loop(), name="tame-batch-flush")
        self.updater.start()

    async def close(self) -> None:
        try:
            await asyncio.to_thread(self.wake_task.remove)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sleep_blocker.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.ark_update.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.hanhua_update.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.auto_start.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.tasks.stop()
        except Exception:  # noqa: BLE001
            pass
        await self.stop_tailers()
        await self.updater.close()
        if self._tame_batch_task is not None:
            self._tame_batch_task.cancel()
            try:
                await self._tame_batch_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._tame_batch_task = None
        try:
            # 退出前把还没凑满批的驯服记录发出去，避免丢失
            await self._flush_tame_batch(force=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.napcat.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.snowluma.close()
        except Exception:  # noqa: BLE001
            pass
        await self.onebot.stop()
        try:
            self.players.save(force=True)
        except Exception:  # noqa: BLE001
            pass
        await self.stop_hub()
        for writer in list(self.clients):
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
        self.clients.clear()
        if self.session is not None:
            await self.session.close()
            self.session = None

    async def start_hub(self) -> None:
        hub = self.config["hub"]
        host = str(hub.get("host") or "127.0.0.1")
        port = int(hub.get("port") or 10101)
        try:
            self.hub_server = await asyncio.start_server(self.handle_plugin, host, port)
        except OSError as exc:
            winerr = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
            if winerr in (10048, 10013, 10049, 48, 98, 13, 99):
                raise SystemExit(
                    f"插件接入端口 {host}:{port} 已被占用，CrossChat 无法启动。\n\n"
                    "常见原因：\n"
                    "1) 电脑上已经开着一个 CrossChat（或另一个文件夹里的副本）——同一台电脑只能开一个；\n"
                    f"2) 别的程序占用了 {port} 端口。\n\n"
                    "处理办法：\n"
                    "· 已经开着 CrossChat：直接再双击同一个 CrossChat.exe 就能打开管理面板；\n"
                    "  如果开的是别处的副本，先关掉旧的（面板右上角「退出程序」）再开这个；\n"
                    f"· 端口被别的软件占用：用记事本打开 CrossChat.exe 旁边的 config.json，把 hub.port 从 {port} 改成 10102 等其它数字，重新打开 CrossChat.exe，"
                    "并把各游戏插件 config.json 里的 HubPort 也改成同一个端口。"
                ) from exc
            raise
        self.log_event("hub", f"插件接入端口已监听: {host}:{port}")

    async def stop_hub(self) -> None:
        if self.hub_server is not None:
            self.hub_server.close()
            # 先断开所有已连接的插件：否则 wait_closed() 会一直等这些长连接结束，导致退出时卡住
            for writer in list(self.clients):
                try:
                    writer.close()
                except Exception:  # noqa: BLE001
                    pass
            try:
                await asyncio.wait_for(self.hub_server.wait_closed(), timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
            self.hub_server = None
        for writer in list(self.clients):
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    def start_tailers(self) -> None:
        root = str(self.config.get("servers_root") or "")
        for entry in self.config["maps"]:
            if not entry.get("enabled", True):
                continue
            log_path = resolve_map_log(entry, root)
            if not log_path:
                continue
            tailer_entry = dict(entry)
            tailer_entry["log"] = log_path
            tailer = LogTailer(self, tailer_entry)
            tailer.start()
            self.tailers.append(tailer)

    async def stop_tailers(self) -> None:
        for tailer in self.tailers:
            await tailer.stop()
        self.tailers = []

    # ---------------- helpers ----------------

    def display_map(self, name: str) -> str:
        aliases = self.config.get("map_aliases") or {}
        if isinstance(aliases, dict) and aliases.get(name):
            return str(aliases[name])
        for entry in self.config.get("maps", []):
            if entry.get("name") == name and entry.get("alias"):
                return str(entry["alias"])
        # 没配显示名时，用开服器 profile 名（如 JB / WE）代替 ServerN，方便辨认
        root = str(self.config.get("servers_root") or "").strip()
        if root:
            try:
                entry = next((e for e in self.config.get("maps", []) if e.get("name") == name), None)
                inst_dir = _instance_dir_from_log(resolve_map_log(entry or {"name": name, "log": ""}, root))
                if not inst_dir:
                    cand = Path(root) / str(name or "")
                    if cand.is_dir():
                        inst_dir = str(cand)
                pf = asm_profile_lookup(root).get(_norm_path_key(inst_dir)) if inst_dir else None
                if pf and pf.get("name"):
                    return str(pf["name"])
            except Exception:  # noqa: BLE001
                pass
        return name

    def render(self, key: str, **data: Any) -> str:
        templates = self.config.get("templates") or {}
        template = templates.get(key) or DEFAULT_CONFIG["templates"].get(key, "")
        return render_template(template, **data)

    def log_event(self, kind: str, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.events.append({"time": stamp, "kind": kind, "text": text})
        level = logging.WARNING if kind in ("warn", "error") else logging.INFO
        log.log(level, "[%s] %s", kind, text)

    # ---------------- 聊天颜色格式化 ----------------

    def _paint(self, color_key: str, value: Any) -> str:
        text = str(value if value is not None else "")
        if not text:
            return ""
        colors = self.config.get("chat_colors") or {}
        if not colors.get("enabled", True):
            return text
        raw = colors.get(color_key) or DEFAULT_CHAT_COLORS.get(color_key, "255,255,255,1")
        rich = rgba_to_rich(raw, DEFAULT_CHAT_COLORS.get(color_key, "255,255,255,1"))
        return f'<RichColor Color="{rich}">{text}</>'

    def format_message(self, text: str) -> str:
        return self._paint("message", text)

    def format_cross_chat(self, display: str, player: str, tribe: str, text: str,
                          eos: str = "") -> Tuple[str, str]:
        """跨地图聊天：返回 (发言人, 正文)。
        ARK 聊天栏只解析「消息正文」里的 <RichColor> 富文本，发言人（SenderName）会按纯文本原样显示、
        把 <RichColor ...> 标签直接露出来；因此发言人只传纯文本玩家名，彩色地图/部落/消息全部放到正文。"""
        colors = self.config.get("chat_colors") or {}
        enabled = bool(colors.get("enabled", True))
        name = str(player or "").strip() or "未知玩家"
        if enabled:
            map_v = self._paint("map", f"[{display}]")
            tribe_v = self._paint("tribe", f"[{tribe}]") if tribe else ""
            player_v = self._paint("player", name)
            msg_v = self._paint("message", text)
        else:
            map_v = f"[{display}]"
            tribe_v = f"[{tribe}]" if tribe else ""
            player_v = name
            msg_v = text
        templates = self.config.get("templates") or {}
        tpl = templates.get("cross_map_message") or DEFAULT_CONFIG["templates"]["cross_map_message"]
        body = render_template(tpl, map=map_v, tribe=tribe_v, player=player_v, message=msg_v, eos=eos)
        return name, body

    def format_qq_chat(self, name: str, text: str) -> Tuple[str, str]:
        """QQ 群消息进入游戏：返回 (发言人, 正文)；发言人固定纯文本「QQ群」，群昵称与内容上色后放进正文。"""
        colors = self.config.get("chat_colors") or {}
        enabled = bool(colors.get("enabled", True))
        name_txt = str(name or "").strip() or "群友"
        if enabled:
            name_v = self._paint("player", name_txt)
            msg_v = self._paint("message", text)
        else:
            name_v, msg_v = name_txt, text
        templates = self.config.get("templates") or {}
        tpl = templates.get("qq_to_game_message") or DEFAULT_CONFIG["templates"]["qq_to_game_message"]
        body = render_template(tpl, name=name_v, message=msg_v)
        return "QQ群", body

    # ---------------- 玩家档案 / 在线状态 ----------------

    def _update_profile_from_plugin(self, eos: str, map_name: str, player: str, profile: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        eos_s = str(eos or "").strip()
        if not eos_s:
            return None
        profile = profile or {}
        p = self.players.update_profile(
            eos_s, save=False, name=player, map=map_name,
            level=profile.get("level"), tribe=profile.get("tribe"),
            player_id=profile.get("player_id"), tribe_id=profile.get("tribe_id"),
        )
        if not p.get("last_online"):
            p["last_online"] = int(time.time())
        sess = self.eos_sessions.get(eos_s)
        if sess is None:
            self.eos_sessions[eos_s] = {"map": map_name, "since": time.time()}
        else:
            sess["map"] = map_name
        self.online.setdefault(map_name, set()).add(player)
        self.players.touch()
        return p

    def _record_join(self, eos: str, map_name: str, player: str) -> None:
        eos_s = str(eos or "").strip()
        if not eos_s:
            return
        now = time.time()
        p = self.players.update_profile(eos_s, save=False, name=player, map=map_name)
        p["last_online"] = int(now)
        sess = self.eos_sessions.get(eos_s)
        if sess is None:
            self.eos_sessions[eos_s] = {"map": map_name, "since": now}
        else:
            sess["map"] = map_name
        self.players.save(force=True)

    def _record_leave(self, eos: str, map_name: str, player: str = "") -> None:
        eos_s = str(eos or "").strip()
        if not eos_s:
            return
        sess = self.eos_sessions.pop(eos_s, None)
        now = time.time()
        p = self.players.ensure_profile(eos_s)
        if sess is not None:
            self.players.add_online_seconds(eos_s, max(0.0, now - float(sess.get("since") or now)))
        p["last_online"] = int(now)
        if player and not p.get("name"):
            p["name"] = player
        self.players.save(force=True)

    def _player_card(self, qq: Any, sender_name: str = "") -> Optional[str]:
        pair = self.players.by_qq(qq)
        if not pair:
            return None
        rec, p = pair
        eos = str(rec.get("eos") or p.get("eos") or "")
        sess = self.eos_sessions.get(eos)
        online = sess is not None
        map_name = str((sess or {}).get("map") or p.get("map") or "")
        display = self.display_map(map_name) if map_name else "未知"
        online_seconds = float(p.get("online_seconds") or 0.0)
        if online and sess:
            try:
                online_seconds += max(0.0, time.time() - float(sess.get("since") or time.time()))
            except (TypeError, ValueError):
                pass
        minutes = int(online_seconds // 60)
        level = p.get("level") or 0
        tribe = str(p.get("tribe") or "").strip() or "无"
        player_id = str(p.get("player_id") or "").strip() or "未知"
        tribe_id = p.get("tribe_id") or 0
        last_online = p.get("last_online") or p.get("last_seen")
        method = str(rec.get("method") or "游戏内绑定")
        feat = self.config.get("features") or {}
        lines = [
            f"[角色名字] {p.get('name') or '未知'}",
            f"[角色等级] {level if level else '未知'}",
            f"[部落名称] {tribe}",
            f"[所在地图] [{display}] ({'在线' if online else '离线'})",
            f"[角色ID] {player_id}",
        ]
        # 以下附加字段本地始终保存，默认不在群里显示；管理员可在面板「我的信息卡片显示内容」里逐个打开
        if feat.get("my_info_show_tribe_id"):
            lines.append(f"[部落ID] {tribe_id if tribe_id else '无'}")
        if feat.get("my_info_show_steam_id"):
            lines.append(f"[SteamID] {eos or '未知'}")
        lines.append(f"[累计在线] {minutes}分钟")
        lines.append(f"[最后上线] {PlayerStore.fmt_time(last_online)}")
        if feat.get("my_info_show_bind_method"):
            lines.append(f"[绑定方式] {method}")
        if feat.get("my_info_show_bind_time"):
            lines.append(f"[绑定时间] {PlayerStore.fmt_time(rec.get('bound_at'))}")
        if feat.get("my_info_show_location"):
            lines.append("[归属地] —")
        return "\n".join(lines)


    async def _send_to_plugin(self, client: PluginClient, payload: Dict[str, Any]) -> bool:
        try:
            data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            client.writer.write(data)
            await client.writer.drain()
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("向地图 %s 发送消息失败: %s", client.map_name, exc)
            return False

    async def _reply_to_client(self, client: PluginClient, eos: str, text: str, sender: str = "系统") -> None:
        await self._send_to_plugin(client, {
            "type": "chat", "sender": sender, "text": text, "target_eos": str(eos or ""),
        })

    async def _handle_bdqq(self, client: PluginClient, player: str, text: str, eos: str,
                           profile: Optional[Dict[str, Any]] = None) -> bool:
        parsed = parse_bind_command(text)
        if parsed is None:
            return False
        arg = parsed
        eos_s = str(eos or "").strip()
        if arg in ("解绑", "解除", "解除绑定"):
            if not eos_s:
                await self._reply_to_client(client, eos_s, "解绑失败：没有识别到你的角色ID，请稍后再试")
                return True
            removed = self.players.unbind_eos(eos_s)
            reply = "已解除当前角色的 QQ 绑定。" if removed else "当前角色还没有绑定 QQ。"
            await self._reply_to_client(client, eos_s, reply)
            if removed:
                self.log_event("bind", f"角色 {player} 已解除 QQ 绑定")
            return True
        if not re.match(r"^[1-9]\d{4,11}$", arg):
            await self._reply_to_client(
                client, eos_s,
                "绑定格式：发 bdqq+你的QQ号 即可（如 /bdqq 123456789、bdqq123456789、绑定123456789，带不带 / 和空格都行）\n"
                "如需解绑请发送：/bdqq 解绑",
            )
            return True
        if not eos_s:
            await self._reply_to_client(client, eos_s, "绑定失败：没有识别到你的角色ID，请稍后再试")
            return True
        self._update_profile_from_plugin(eos_s, client.map_name, player, profile)
        self.players.bind(arg, eos_s, "游戏内绑定")
        self.log_event("bind", f"角色「{player}」已绑定 QQ {arg}（地图 {self.display_map(client.map_name)}）")
        await self._reply_to_client(
            client, eos_s,
            f"绑定成功！角色「{player}」已绑定 QQ {arg}。\n"
            "在群里发送「我的信息」查看角色信息；发送「下线」可把自己踢下线。",
        )
        return True

    async def send_group(self, text: str, at_qq: Any = None) -> bool:
        if not text:
            return False
        ok = await self.onebot.send_group(text, at_qq=at_qq)
        if not ok:
            self.log_event("warn", f"未发送到 QQ（机器人未连接或未设置群号）: {text}")
        return ok

    async def send_groups(self, group_ids: Any, text: str = "", image: Optional[bytes] = None,
                          at_qq: Any = None) -> Dict[str, Any]:
        """把消息/图片发到指定的一组群（更新公告、资源分布图等单独群号功能用）。"""
        res = await self.onebot.send_to_groups(group_ids, text=text, at_qq=at_qq, image=image)
        if not res.get("ok"):
            self.log_event("warn", f"未发送到 QQ 群 {group_ids}：{res.get('error') or '发送失败'}")
        return res

    async def broadcast_to_plugins(self, payload: Dict[str, Any], exclude: Optional[PluginClient] = None,
                                   only_maps: Optional[Any] = None) -> int:
        allowed = None
        if only_maps is not None:
            allowed = {str(x) for x in only_maps}
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        sent = 0
        for writer in list(self.clients):
            client = self.clients.get(writer)
            if client is None:
                continue
            if exclude is not None and client is exclude:
                continue
            if allowed is not None and client.map_name not in allowed:
                continue
            try:
                writer.write(data)
                await writer.drain()
                sent += 1
            except Exception:  # noqa: BLE001
                client = self.clients.pop(writer, None)
                if client is not None:
                    self.log_event("warn", f"向地图 {self.display_map(client.map_name)} 发送失败，已移除连接")
                try:
                    writer.close()
                except Exception:  # noqa: BLE001
                    pass
        return sent

    # ---------------- 定时任务：清野 / 存档（RCON） ----------------

    def task_target_maps(self) -> Optional[List[str]]:
        """返回任务作用的地图名列表；None 表示所有地图。"""
        tk = self.config.get("tasks") or {}
        target = str(tk.get("target") or "all").strip()
        if not target or target == "all":
            return None
        return [target]

    def _find_map_entry(self, map_name: str) -> Dict[str, Any]:
        for entry in self.config.get("maps") or []:
            if entry.get("name") == map_name:
                return entry
        return {"name": map_name, "rcon_host": "", "rcon_port": 0, "rcon_password": ""}

    def _save_backup_sources(self, entry: Dict[str, Any]) -> Tuple[Optional[Path], List[Path], int]:
        """返回 (实例目录或 None, 要备份的当前主存档（只 1 个）, 被跳过的游戏历史备份快照数)。

        只复制该实例 ShooterGame\\Saved\\SavedArks 里的**当前主存档**（如 Aberration_WP.ark）1 份，
        不会复制 ARK 自己定时轮转出来的历史备份（*_DD.MM.YYYY_HH.MM.SS.ark / *_YYYYMMDD-HHMMSS.ark）；
        同目录若有多张图的主存档，取刚被 SaveWorld 写入（修改时间最新）的那个。这样每次 SaveWorld 只多出 1 份这个时间点的存档。
        """
        name = str(entry.get("name") or "")
        root = str(self.config.get("servers_root") or "")
        inst_dir = _instance_dir_from_log(resolve_map_log(entry, root))
        if not inst_dir and root:
            cand = Path(root) / name
            if cand.is_dir():
                inst_dir = str(cand)
        if not inst_dir:
            return None, [], 0
        saved = Path(inst_dir) / "ShooterGame" / "Saved" / "SavedArks"
        top: List[Path] = []
        if saved.is_dir():
            try:
                top = [p for p in saved.rglob("*.ark") if p.is_file()]
            except OSError:
                top = []
        live = [p for p in top if not RE_ARK_WORLD_SNAPSHOT.match(p.stem)]
        skipped = max(0, len(top) - len(live))
        if not live:
            return Path(inst_dir), [], skipped
        # 优先 *_WP.ark（ASA 当前主存档的命名）；同目录若有多张图的主存档，取刚被 SaveWorld 写入的最新那个
        wp = [p for p in live if p.stem.upper().endswith("_WP")]
        pool = wp or live

        def _mtime(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0

        pool.sort(key=_mtime, reverse=True)
        return Path(inst_dir), [pool[0]], skipped

    async def backup_save_files(self, entry: Dict[str, Any], display: str = "") -> Dict[str, Any]:
        """按 save_backup 配置把该地图当前的 .ark 主存档（1 份）复制到 <dir>\\CrossChatAutoSaves\\<地图>\\...
        若开启自动删除：只清理本程序在该目录里创建的过期自动备份（CrossChat_*_YYYYMMDD-HHMMSS.ark）。"""
        sb = self.config.get("save_backup") or {}
        name = str(entry.get("name") or "")
        res: Dict[str, Any] = {"enabled": bool(sb.get("enabled")), "ok": True, "copied": [],
                               "removed": [], "skipped": 0, "dest_dir": "", "message": ""}
        if not res["enabled"]:
            res["message"] = "未启用存档备份"
            return res
        dest_base = str(sb.get("dir") or "").strip()
        if not dest_base:
            res["ok"] = False
            res["message"] = "已启用存档备份，但还没选择备份文件夹（save_backup.dir）"
            return res
        if not os.path.isabs(dest_base):
            res["ok"] = False
            res["message"] = "备份目录要填完整绝对路径（如 D:\\CrossChatBackups）"
            return res
        inst_dir, srcs, skipped = self._save_backup_sources(entry)
        res["skipped"] = skipped
        if inst_dir is None:
            res["ok"] = False
            res["message"] = "找不到该地图的实例目录（请检查该图日志路径或「服务器实例根目录」）"
            return res
        if not srcs:
            res["ok"] = False
            if skipped > 0:
                res["message"] = (f"SavedArks 里只找到 {skipped} 个游戏历史备份快照，没有找到当前主存档（*.ark）："
                                  f"{inst_dir}\\ShooterGame\\Saved\\SavedArks")
            else:
                res["message"] = f"没找到存档文件：{inst_dir}\\ShooterGame\\Saved\\SavedArks\\*.ark"
            return res
        backup_root = Path(dest_base) / SAVE_BACKUP_SUBDIR
        map_dir = backup_root / _safe_filename_part(name)
        try:
            map_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            res["ok"] = False
            res["message"] = f"无法创建备份目录：{exc}"
            return res
        stamp = time.strftime("%Y%m%d-%H%M%S")
        errors: List[str] = []
        for src in srcs:
            stem = _safe_filename_part(src.stem)
            dest = map_dir / f"CrossChat_{stem}_{stamp}.ark"
            n = 2
            while dest.exists():
                dest = map_dir / f"CrossChat_{stem}_{n}_{stamp}.ark"
                n += 1
            try:
                await asyncio.to_thread(shutil.copy2, str(src), str(dest))
                res["copied"].append(str(dest))
            except OSError as exc:
                errors.append(f"{src.name}: {exc}")
                log.warning("[存档备份] [%s] 复制 %s 失败：%s", display or name, src, exc)
        res["dest_dir"] = str(map_dir)
        parts: List[str] = []
        if res["copied"]:
            skip_txt = f"（已跳过游戏自带的 {skipped} 个历史备份快照）" if skipped > 0 else ""
            parts.append(f"已备份 {len(res['copied'])} 个当前存档文件{skip_txt} → {map_dir}")
        if sb.get("auto_delete_enabled"):
            keep_days = float(sb.get("keep_days") or 7)
            removed = await asyncio.to_thread(cleanup_old_save_backups, backup_root, keep_days)
            res["removed"] = removed
            if removed:
                parts.append(f"自动删除 {len(removed)} 个超过 {int(keep_days)} 天的本程序旧备份")
        if errors:
            res["ok"] = False
            parts.append("失败：" + "；".join(errors))
        if not parts:
            parts.append("没有需要备份的存档文件")
        res["message"] = "；".join(parts)
        return res

    async def run_task_action(self, kind: str, scheduled: bool = False) -> Dict[str, Any]:
        """对目标地图执行一次清理野生龙（wipe）或存档（save）。"""
        cmd = "DestroyWildDinos" if kind == "wipe" else "SaveWorld"
        label = "清理野生龙" if kind == "wipe" else "服务器存档"
        result: Dict[str, Any] = {
            "kind": kind, "label": label, "ok": False, "time": int(time.time()),
            "time_text": time.strftime("%Y-%m-%d %H:%M:%S"), "scheduled": bool(scheduled),
            "results": [], "summary": "",
        }
        servers_root = str(self.config.get("servers_root") or "")
        target = self.task_target_maps()
        maps = [m for m in (self.config.get("maps") or []) if isinstance(m, dict) and m.get("name")]
        if target is not None:
            picked = [m for m in maps if m.get("name") in target]
            if not picked and target:
                picked = [self._find_map_entry(target[0])]
        else:
            picked = maps or [{"name": n} for n in sorted({c.map_name for c in self.clients.values()})]
        if not picked:
            result["summary"] = "没有可执行的地图（请先在「地图与日志」里添加地图）"
            self.tasks.last_result = result
            self.log_event("warn", f"定时{label}未执行：{result['summary']}")
            return result

        for entry in picked:
            name = str(entry.get("name") or "")
            display = self.display_map(name)
            item: Dict[str, Any] = {"map": name, "display": display, "ok": False, "message": "", "reply": ""}
            summary = resolve_map_rcon(entry, servers_root)
            if not summary.get("ready"):
                item["message"] = str(summary.get("message") or "未配置 RCON")
            else:
                try:
                    reply = await rcon_command(
                        str(summary.get("host") or "127.0.0.1"), int(summary.get("port") or 0),
                        str(summary.get("password") or ""), cmd, timeout=5.0,
                    )
                    item["ok"] = True
                    item["reply"] = reply
                    item["message"] = f"已通过 RCON 执行 {cmd}" + (f"（返回：{reply}）" if reply else "")
                except Exception as exc:  # noqa: BLE001
                    item["message"] = str(exc)
            if item["ok"] and kind == "save":
                sb = self.config.get("save_backup") or {}
                if sb.get("enabled"):
                    wait_s = float(sb.get("wait_seconds") or 0)
                    if wait_s > 0:
                        await asyncio.sleep(wait_s)
                    backup = await self.backup_save_files(entry, display)
                    item["backup"] = backup
                    if backup.get("ok"):
                        self.log_event("task", f"存档备份[{display}]：{backup.get('message') or ''}")
                    else:
                        self.log_event("warn", f"存档备份[{display}] 失败：{backup.get('message') or ''}")
                    if backup.get("removed"):
                        self.log_event(
                            "warn",
                            f"存档自动清理[{display}]：已删除 {len(backup['removed'])} 个超过 "
                            f"{int(sb.get('keep_days') or 7)} 天的本程序自动备份（仅限 CrossChatAutoSaves 目录）",
                        )
            result["results"].append(item)
            level = "task" if item["ok"] else "warn"
            self.log_event(level, f"{label}[{display}] {'成功' if item['ok'] else '失败'}：{item['message']}")

        ok_items = [r for r in result["results"] if r["ok"]]
        bad_items = [r for r in result["results"] if not r["ok"]]
        result["ok"] = bool(ok_items) and not bad_items
        if ok_items and bad_items:
            result["ok"] = True  # 部分成功也算已执行过，失败项在明细里可见
        head = f"{label}完成：成功 {len(ok_items)} 张，失败 {len(bad_items)} 张"
        result["summary"] = head
        self.tasks.last_result = result
        self.tasks.last_results[kind] = result
        if kind == "wipe":
            await self._notify_wipe_result(result)
        return result

    async def _notify_wipe_result(self, result: Dict[str, Any]) -> None:
        """清理野生龙执行完成后按结果发 QQ 群提醒（由 tasks.notify_qq 控制，默认开）。

        规则：目标地图全部成功且多于 1 张 → 「所有服务器清理野生龙成功」；
        单张地图成功 → 「{地图显示名}清理野生龙成功」；部分/全部失败 → 说明成功与失败的地图。
        一次清理调用内会等所有目标地图的 RCON 结果都回来再合并成一条消息，不会每张图各发一条。
        """
        tk = self.config.get("tasks") or {}
        if not tk.get("notify_qq", True):
            return
        items = result.get("results") or []
        if not items:
            return
        ok_items = [r for r in items if r.get("ok")]
        bad_items = [r for r in items if not r.get("ok")]

        def _disp(r: Dict[str, Any]) -> str:
            return str(r.get("display") or r.get("map") or "未知地图")

        ok_maps = "、".join(_disp(r) for r in ok_items)
        bad_maps = "、".join(_disp(r) for r in bad_items)
        if not bad_items:
            if len(ok_items) == 1:
                text = self.render("wipe_done_one", map=ok_maps, map_name=str(ok_items[0].get("map") or ""),
                                   count=1, maps=ok_maps)
            else:
                text = self.render("wipe_done_all", map=ok_maps, count=len(ok_items), maps=ok_maps)
        elif ok_items:
            text = self.render("wipe_done_partial", ok=len(ok_items), failed=len(bad_items),
                               total=len(items), failed_maps=bad_maps, maps=ok_maps)
        else:
            text = self.render("wipe_done_failed", ok=0, failed=len(bad_items), total=len(items),
                               failed_maps=bad_maps, maps="")
        text = str(text or "").strip()
        if not text:
            return
        sent = await self.send_group(text)
        if sent:
            self.log_event("task", f"已发送清理野生龙 QQ 提醒：{text}")

    # ---------------- 插件侧 ----------------

    async def handle_plugin(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        client: Optional[PluginClient] = None
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=10)
            if not line:
                return
            try:
                hello = json.loads(line.decode("utf-8", "replace").strip())
            except ValueError:
                return
            if not isinstance(hello, dict) or hello.get("type") != "hello":
                return

            token = str(self.config["hub"].get("token") or "")
            if token and str(hello.get("token") or "") != token:
                self.log_event("warn", f"拒绝插件连接（Token 不匹配）: {peer[0]}")
                return

            map_name = str(hello.get("map") or "未命名地图").strip() or "未命名地图"
            client = PluginClient(map_name, hello.get("port"), writer, peer)
            self.clients[writer] = client
            self.online.setdefault(map_name, set())
            self.log_event("plugin", f"地图插件已连接: {self.display_map(map_name)}  (来自 {peer[0]}:{peer[1]})")

            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line.decode("utf-8", "replace").strip())
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                mtype = msg.get("type")
                if mtype == "chat":
                    player = str(msg.get("player") or "未知玩家").strip() or "未知玩家"
                    text = str(msg.get("text") or "").strip()
                    if text:
                        profile = {k: msg.get(k) for k in ("tribe", "level", "player_id", "tribe_id") if msg.get(k) is not None}
                        await self.on_game_chat(client, player, text, str(msg.get("eos") or ""), profile)
                elif mtype in ("profile", "profiles"):
                    # 插件主动同步的单条/批量角色档案：只更新本地角色档案并节流落盘，不当作聊天转发
                    items = msg.get("players") if mtype == "profiles" else [msg]
                    if isinstance(items, list):
                        for item in items:
                            if not isinstance(item, dict):
                                continue
                            peos = str(item.get("eos") or "").strip()
                            if not peos:
                                continue
                            pname = str(item.get("player") or "").strip()
                            self.players.update_profile(
                                peos, save=False,
                                name=pname or None, map=client.map_name,
                                level=item.get("level"), tribe=item.get("tribe"),
                                player_id=item.get("player_id"), tribe_id=item.get("tribe_id"),
                            )
                elif mtype == "ping":
                    continue
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("插件连接处理异常")
        finally:
            if client is not None and self.clients.pop(writer, None) is not None:
                self.log_event("plugin", f"地图插件已断开: {self.display_map(client.map_name)}")
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    async def on_game_chat(self, client: PluginClient, player: str, text: str, eos: str,
                           profile: Optional[Dict[str, Any]] = None) -> None:
        display = self.display_map(client.map_name)
        # 先更新角色档案与在线状态（包括指令消息）
        self._update_profile_from_plugin(eos, client.map_name, player, profile)
        if parse_bind_command(text) is not None:
            await self._handle_bdqq(client, player, text, eos, profile)
            return
        self.log_event("game", f"[{display}] {player}: {text}")
        features = self.config["features"]

        if features.get("game_chat_to_qq", True):
            await self.send_group(self.render("game_chat_to_qq", map=display, player=player, message=text, eos=eos))

        if features.get("cross_map_chat", True):
            tribe = str((profile or {}).get("tribe") or "").strip()
            sender, msg_text = self.format_cross_chat(display, player, tribe, text, eos)
            await self.broadcast_to_plugins({"type": "chat", "sender": sender, "text": msg_text}, exclude=client)

    # ---------------- QQ 侧 ----------------

    def render_status(self) -> str:
        lines = ["【跨服状态】"]
        connected: Dict[str, int] = {}
        for c in self.clients.values():
            connected[c.map_name] = connected.get(c.map_name, 0) + 1
        if not connected:
            lines.append("游戏地图：暂无插件连接")
        for name, count in connected.items():
            online = len(self.online.get(name, ()))
            lines.append(f"· {self.display_map(name)}：插件已连接，约 {online} 人在线")
        total = len(self.onebot.clients)
        active = sum(1 for c in self.onebot.clients if c.active)
        lines.append(f"QQ 机器人：已连接 {active}/{total}")
        for c in self.onebot.clients:
            gid = int(c.binding.get("group_id") or 0)
            if c.active:
                who = f" QQ {c.detected_qq}" if c.detected_qq else ""
                lines.append(f"· 机器人「{c.binding.get('name') or c.bid}」已连接{who} → 群 {gid or '未设置'}")
            elif c.mismatch:
                lines.append(f"· 机器人「{c.binding.get('name') or c.bid}」登录 QQ 与绑定不一致（已暂停）")
        if not self.config["onebot"].get("bindings"):
            lines.append("QQ 群号：未设置")
        return "\n".join(lines)

    def render_help(self) -> str:
        lines = [
            "【更好的聊天互通】",
            "· 直接在群里发言会被转发到所有游戏地图的公屏",
            "· 游戏公屏发言会同步到其它地图并转发到此群",
            "· 我的信息 查看自己绑定的游戏角色信息",
            "· 下线 把自己在游戏里的角色踢下线",
        ]
        if self.config.get("features", {}).get("resource_map", False):
            lines += [
                "· /分布 地图 资源或龙名 查看资源或龙的分布图",
            ]
        if self.config.get("features", {}).get("server_players", True):
            admin_only = bool(self.config.get("features", {}).get("server_players_admin_only", False))
            lines.append("· @机器人 发送 人数 / 在线人数 查看各服务器在线人数" + ("（仅群主/管理员可用）" if admin_only else ""))
        lines += [
            "· /帮助 显示本说明",
            "游戏里在公屏发送 bdqq+你的QQ号 可绑定角色",
            "/bdqq 解绑 可解除绑定",
        ]
        return "\n".join(lines)

    async def _handle_qq_update_query(self, client: Optional[OneBotClient], group_id: int, is_ark: bool) -> None:
        """群内 @机器人 询问「方舟更新/更新日志/更新」或「汉化补丁/补丁/汉化」：把当前最新公告发回该群（带 60 秒缓存防刷）。"""
        kind = "ark" if is_ark else "hanhua"
        cache = getattr(self, "_qq_notice_cache", None)
        if not isinstance(cache, dict):
            cache = self._qq_notice_cache = {}
        now = time.monotonic()
        cached_ts, cached_msg = cache.get(kind, (0.0, ""))
        message = cached_msg if (cached_msg and now - cached_ts < 60.0) else ""
        if not message:
            try:
                if is_ark:
                    message = await self.ark_update.build_latest_message()
                else:
                    message = await self.hanhua_update.build_latest_message()
            except Exception as exc:  # noqa: BLE001
                log.warning("%s 群指令获取最新公告失败: %s", kind, exc)
                message = ""
            if message:
                cache[kind] = (time.monotonic(), message)
        if not message:
            tip = ("暂时没获取到最新方舟更新公告，请稍后再试（也可到面板「官方更新公告」点「立即检测更新」）。" if is_ark
                   else "暂时没获取到最新汉化补丁日志，请稍后再试（也可到面板点「立即检测汉化补丁」）。")
            await self._send_to_specific_group(client, group_id, tip)
            return
        await self._send_to_specific_group(client, group_id, message)
        self.log_event("ark" if is_ark else "hanhua",
                       f"已按群友指令把最新{'方舟更新公告' if is_ark else '汉化补丁日志'}发到群 {group_id}")

    def render_server_players(self, counts: Dict[str, int]) -> str:
        """总人数 + 各有人地图人数（没人的地图不列出）。"""
        clean = {name: max(0, int(cnt)) for name, cnt in (counts or {}).items()}
        total = sum(clean.values())
        lines = ["【服务器在线人数】", f"全服总人数：{total} 人"]
        rows = [(self.display_map(name), cnt) for name, cnt in clean.items() if cnt > 0]
        if rows:
            lines.append("")
            for label, cnt in rows:
                lines.append(f"· {label}：{cnt} 人")
        else:
            lines.append("当前所有服务器都没有人在线")
        return "\n".join(lines)

    async def _query_server_players_counts(self) -> Dict[str, int]:
        """并行查询所有已启用地图的在线人数：优先 RCON ListPlayers 实时数据，失败/未配 RCON 时用本地在线名单兜底。
        8 秒内结果缓存 + 并发锁，防止群里连续查询把 RCON 打满。
        """
        now = time.monotonic()
        cache = getattr(self, "_players_query_cache", None)
        if cache and now - cache[0] < 8.0:
            return dict(cache[1])
        lock = getattr(self, "_players_query_lock", None)
        if lock is None:
            lock = self._players_query_lock = asyncio.Lock()
        async with lock:
            cache = getattr(self, "_players_query_cache", None)
            if cache and time.monotonic() - cache[0] < 8.0:
                return dict(cache[1])
            servers_root = str(self.config.get("servers_root") or "")
            entries: List[Dict[str, Any]] = []
            seen = set()
            for e in self.config.get("maps", []):
                name = str(e.get("name") or "").strip()
                if not name or name in seen or not e.get("enabled", True):
                    continue
                seen.add(name)
                entries.append(e)
            extra_names: List[str] = []
            for c in self.clients.values():
                if c.map_name and c.map_name not in seen and c.map_name not in extra_names:
                    extra_names.append(c.map_name)

            async def count_one(entry: Dict[str, Any]) -> Tuple[str, int]:
                name = str(entry["name"])
                fallback = len(self.online.get(name, ()))
                try:
                    summary = resolve_map_rcon(entry, servers_root)
                except Exception:  # noqa: BLE001
                    return name, fallback
                if not summary.get("ready"):
                    return name, fallback
                try:
                    body = await rcon_command(
                        summary["host"], int(summary["port"]), summary["password"], "ListPlayers", timeout=4.0)
                    return name, parse_listplayers_count(body)
                except Exception as exc:  # noqa: BLE001
                    log.debug("查询地图 %s 在线人数 RCON 失败，改用本地名单兜底: %s", name, exc)
                    return name, fallback

            results = await asyncio.gather(*(count_one(e) for e in entries))
            counts = dict(results)
            for name in extra_names:
                counts[name] = len(self.online.get(name, ()))
            self._players_query_cache = (time.monotonic(), counts)
            return dict(counts)

    async def _send_to_specific_group(self, client: Optional[OneBotClient], group_id: int, text: str) -> bool:
        if client is not None:
            return await client.send_to_group(group_id, text)
        res = await self.onebot.send_to_groups([group_id], text=text)
        return bool(res.get("ok"))

    async def _handle_qq_my_info(self, client: OneBotClient, user_id: Any, name: str) -> None:
        # 直接读本地已保存的角色档案（插件绑定/发言/后台定时同步维护），不做实时查询、不等待插件回包
        card = self._player_card(user_id, name)
        if card is None:
            text = ("\n你还没有绑定游戏角色。\n"
                    "请进入游戏，在公屏发送：/bdqq 你的QQ号\n"
                    "例如：/bdqq 123456789")
        else:
            text = "\n" + card
        await client.send_group(text, at_qq=user_id)

    async def _handle_qq_kick(self, client: OneBotClient, user_id: Any, name: str) -> None:
        pair = self.players.by_qq(user_id)
        if not pair:
            await client.send_group("\n你还没有绑定游戏角色，无法下线。\n请进入游戏在公屏发送：/bdqq 你的QQ号", at_qq=user_id)
            return
        rec, p = pair
        eos = str(rec.get("eos") or p.get("eos") or "")
        sess = self.eos_sessions.get(eos)
        char_name = str(p.get("name") or "未知角色")
        if sess is None:
            await client.send_group(f"\n你当前不在线（角色：{char_name}）", at_qq=user_id)
            return
        map_name = str(sess.get("map") or p.get("map") or "")
        entry = next((m for m in self.config.get("maps", []) if m.get("name") == map_name),
                     {"name": map_name, "rcon_host": "", "rcon_port": 0, "rcon_password": ""})
        summary = resolve_map_rcon(entry, str(self.config.get("servers_root") or ""))
        if not summary.get("ready"):
            msg = summary.get("message") or "未配置 RCON"
            self.log_event("warn", f"群内下线失败（{self.display_map(map_name)}）: {msg}")
            await client.send_group(f"\n下线失败：{msg}", at_qq=user_id)
            return
        try:
            await rcon_command(summary["host"], int(summary["port"]), summary["password"], f"KickPlayer {eos}", timeout=4.0)
        except Exception as exc:  # noqa: BLE001
            self.log_event("warn", f"群内下线失败（{self.display_map(map_name)} 踢出 {char_name}）: {exc}")
            await client.send_group(f"\n下线失败：{exc}", at_qq=user_id)
            return
        self._record_leave(eos, map_name, char_name)
        self.online.setdefault(map_name, set()).discard(char_name)
        self.log_event("kick", f"群内下线成功：{char_name}（QQ {user_id}，地图 {self.display_map(map_name)}）")
        await client.send_group("\n下线成功", at_qq=user_id)

    async def _ark_map_respond(self, text: str, force_plain: bool = False) -> Optional[Dict[str, Any]]:
        """在工作线程里跑资源图解析/渲染（Pillow 出图不阻塞事件循环）。"""
        if self.ark_maps is None:
            return None
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                None, lambda: self.ark_maps.respond(text, force_plain=force_plain))
        except Exception as exc:  # noqa: BLE001
            log.exception("资源分布指令处理失败")
            return {"type": "text", "text": f"资源分布图生成失败：{exc}"}

    async def _send_ark_map_result(self, client: Optional[OneBotClient], group_id: int,
                                   res: Dict[str, Any], user_name: str = "") -> bool:
        """把 /分布（资源或龙名）的解析结果（文字或文字+图片）发回来源群，并记入面板的发送记录。"""
        if res.get("type") == "text":
            if client is not None:
                await client.send_to_group(group_id, res.get("text") or "")
            else:
                await self.onebot.send_to_groups([group_id], text=res.get("text") or "")
            return True
        meta = res.get("meta") or {}
        caption = res.get("caption") or ""
        try:
            data = Path(str(res.get("file") or "")).read_bytes()
        except Exception as exc:  # noqa: BLE001
            msg = f"读取生成的图片失败：{exc}"
            if client is not None:
                await client.send_to_group(group_id, msg)
            else:
                await self.onebot.send_to_groups([group_id], text=msg)
            self.ark_maps.record_send(meta, [group_id], False, via="group", note=user_name, error=msg)
            return False
        if client is not None:
            ok = await client.send_to_group(group_id, caption, image=data)
        else:
            r = await self.onebot.send_to_groups([group_id], text=caption, image=data)
            ok = bool(r.get("ok"))
        self.ark_maps.record_send(meta, [group_id], ok, via="group", note=user_name,
                                  error="" if ok else "发送失败")
        self.log_event("map", f"{user_name} 查询 {meta.get('title') or ''} → 群 {group_id}"
                              f"（{'已发送' if ok else '发送失败'}）")
        return ok

    async def on_qq_group_message(self, event: Dict[str, Any], client: Optional[OneBotClient] = None) -> None:
        cfg = self.config
        if client is not None:
            group_id = int(client.binding.get("group_id") or 0)
            if client.mismatch:
                return
        else:
            group_id = int(cfg["onebot"].get("group_id") or 0)
        try:
            incoming_group = int(event.get("group_id") or 0)
        except (TypeError, ValueError):
            return
        if incoming_group <= 0:
            return
        if event.get("user_id") and event.get("user_id") == event.get("self_id"):
            return

        rm_cfg = cfg.get("resource_map") or {}
        rm_enabled = bool(cfg["features"].get("resource_map", False)) and self.ark_maps is not None
        rm_groups = _norm_group_ids(rm_cfg.get("group_ids"))
        is_bound_group = group_id > 0 and incoming_group == group_id
        is_rm_group = rm_enabled and incoming_group in rm_groups
        if not is_bound_group and not is_rm_group:
            return

        sender = event.get("sender") or {}
        user_id = event.get("user_id") or ""
        name = str(sender.get("card") or sender.get("nickname") or user_id or "群友").strip()
        text = OneBotClient.extract_text(event.get("message")).strip()
        self_id = event.get("self_id") or (client.detected_qq if client is not None else 0)
        at_me = OneBotClient.message_mentions(event.get("message"), self_id)

        async def reply(body: str, at: Any = None) -> None:
            if client is not None:
                await client.send_to_group(incoming_group, body, at_qq=at)
            else:
                await self.send_group(body)

        command = text.lower()
        bare_word = re.sub(r"^[/／!！\s]+", "", text).strip().rstrip("。！!~～，,.").strip().lower()
        # 只包含标点/空白/感叹号（例如 @机器人 后面只带一个 ！）
        only_punct = bool(text) and not re.sub(r"[/／!！\s。.,，、~～]+", "", text)

        # 只 @ 机器人不说话（或只带感叹号等标点）→ 显示主帮助说明，不再弹「方舟助手」长菜单
        if at_me and (not text or only_punct):
            if is_bound_group or is_rm_group:
                await reply(self.render_help())
            return

        # 帮助（群里直接发 帮助 / /帮助 / ！帮助，或 @机器人 帮助）：统一返回主帮助说明
        if bare_word in ("帮助", "help"):
            if is_bound_group or (at_me and is_rm_group):
                await reply(self.render_help())
            return

        # 只发一个感叹号 / 斜杠（未 @ 机器人）：静默忽略，不触发菜单也不转发进游戏
        if not at_me and bool(re.fullmatch(r"[/／!！]+", text)):
            return

        # @机器人 询问官方更新 / 汉化补丁更新：对应订阅功能开启时才发当前最新公告，未开启则完全无视
        ark_keywords = ("方舟更新", "更新日志", "更新", "更新公告", "方舟更新公告", "官方更新", "官方更新公告")
        hanhua_keywords = ("汉化补丁", "补丁", "汉化", "汉化更新", "补丁更新")
        if at_me and (bare_word in ark_keywords or bare_word in hanhua_keywords):
            is_ark = bare_word in ark_keywords
            if not (is_bound_group or is_rm_group):
                return
            sub_cfg = (cfg.get("ark_update") if is_ark else cfg.get("hanhua_update")) or {}
            if not bool(sub_cfg.get("enabled")):
                return
            await self._handle_qq_update_query(client, incoming_group, is_ark=is_ark)
            return

        # @机器人 查询服务器在线人数：功能开关开启时在绑定群或资源分布群生效；可选仅群主/管理员可用
        pop_word = bare_word.rstrip("？?").strip()
        if at_me and pop_word in SERVER_PLAYERS_KEYWORDS:
            if not cfg["features"].get("server_players", True):
                return
            if cfg["features"].get("server_players_admin_only", False):
                role = str((sender or {}).get("role") or "").strip().lower()
                if role not in ("owner", "admin"):
                    await reply("查询服务器人数仅限群主或群管理员使用")
                    return
            counts = await self._query_server_players_counts()
            await reply(self.render_server_players(counts))
            self.log_event("players", f"{name} 查询服务器人数（共 {sum(counts.values())} 人在线）→ 群 {incoming_group}")
            return

        # 机器人自身的群指令不交给资源分布查询解析（否则「@机器人 下线」会被当成资源名回复「没有认出来」）
        bot_self_cmds = (
            "下线", "/下线", "!下线",
            "我的信息", "/我的信息", "!我的信息", "信息", "/信息",
            "/状态", "!状态", "/跨服状态", "跨服状态",
        )

        # 资源分布 / 龙刷新密度图：只在「资源分布」里填写的群号生效；@机器人 可直接带地图/资源/龙名查询，也可召唤指令菜单
        if is_rm_group:
            if not text:
                if at_me:
                    await reply(self.ark_maps.menu_text())
                return
            if command not in bot_self_cmds:
                res = await self._ark_map_respond(text, force_plain=at_me)
                if res is not None:
                    await self._send_ark_map_result(client, incoming_group, res, name)
                    return
            if not is_bound_group:
                return
        elif not text:
            return
        if not is_bound_group:
            return

        if command in ("/状态", "!状态", "/跨服状态", "跨服状态"):
            await reply(self.render_status())
            return
        if command in ("/帮助", "!帮助", "帮助"):
            await reply(self.render_help())
            return
        if command in ("我的信息", "/我的信息", "!我的信息", "信息", "/信息"):
            if client is not None:
                await self._handle_qq_my_info(client, user_id, name)
            else:
                card = self._player_card(user_id, name)
                await self.send_group(card or "你还没有绑定游戏角色。\n请进入游戏，在公屏发送：/bdqq 你的QQ号", at_qq=user_id)
            return
        if command in ("下线", "/下线", "!下线"):
            if client is not None:
                await self._handle_qq_kick(client, user_id, name)
            else:
                await self.send_group("下线失败：没有可用的机器人连接，请稍后重试")
            return

        for prefix in cfg["features"].get("ignore_prefixes") or []:
            if prefix and text.startswith(str(prefix)):
                return

        self.log_event("qq", f"{name}: {text}")

        if cfg["features"].get("qq_to_game", True):
            if not self.clients:
                return
            sender_line, msg_text = self.format_qq_chat(name, text)
            sent = await self.broadcast_to_plugins({"type": "chat", "sender": sender_line, "text": msg_text})
            if sent == 0:
                self.log_event("warn", "没有已连接的地图插件，QQ 消息未能进入游戏")

    # ---------------- 日志事件 ----------------

    async def on_log_line(self, map_name: str, line: str) -> None:
        # 开服提醒：先记下 "Server: \"xxx\" has successfully started!" 里的服务器名，
        # 等出现 "Server has completed startup and is now advertising for join" 时再发群。
        m_started = RE_SERVER_STARTED_LINE.search(line)
        if m_started:
            self._server_names[map_name] = m_started.group("name").strip() or map_name
        if RE_SERVER_ADVERTISING_LINE.search(line):
            await self._announce_server_started(map_name, line)
        for ev in parse_log_line(line):
            kind = ev["kind"]
            # 去重：同一条事件在日志里可能出现多次（部落日志 + 汇总行 / 日志重读）
            key = (
                map_name,
                kind,
                ev.get("player") or ev.get("dino") or "",
                ev.get("killer") or ev.get("dino") or "",
                ev.get("level") or "",
            )
            now = time.monotonic()
            window = float(self.config["features"].get("dedupe_seconds") or 0)
            last = self._dedupe.get(key)
            if last is not None and now - last < window:
                continue
            self._dedupe[key] = now
            if len(self._dedupe) > 4000:
                cutoff = now - max(window, 60) * 2
                self._dedupe = {k: v for k, v in self._dedupe.items() if v >= cutoff}

            # 在线名单与角色档案维护（即使关闭上下线通知也维护）
            if kind == "join":
                player = str(ev.get("player") or "")
                self.online.setdefault(map_name, set()).add(player)
                self._record_join(str(ev.get("eos") or ""), map_name, player)
            elif kind == "leave":
                player = str(ev.get("player") or "")
                self.online.setdefault(map_name, set()).discard(player)
                self._record_leave(str(ev.get("eos") or ""), map_name, player)

            # 驯服防刷屏：同部落设定分钟内驯服同种生物只播报第一次
            if kind == "tame" and self._tame_spam_throttled(ev, line, now):
                log.debug("[事件] 同部落同种生物驯服防刷屏已拦截：%s / %s", ev.get("tribe"), ev.get("dino"))
                continue

            await self.on_game_event(map_name, ev)

    def _tame_spam_throttled(self, ev: Dict[str, Any], line: str = "", now: Optional[float] = None) -> bool:
        """返回 True 表示该次驯服通知应被防刷屏规则拦截；第一次播报的时间点不被后续拦截顺延。"""
        features = self.config.get("features") or {}
        if not features.get("tame_tribe_dedupe", False):
            return False
        try:
            minutes = int(features.get("tame_tribe_dedupe_minutes") or 30)
        except (TypeError, ValueError):
            minutes = 30
        window_sec = max(1, min(10080, minutes)) * 60.0
        tribe_key = str(ev.get("tribe_id") or ev.get("tribe") or "").strip().casefold()
        if not tribe_key:
            tribe_key = "player:" + str(ev.get("player") or "").strip().casefold()
        species = tame_species_name(ev.get("dino"), line)
        if not species:
            return False
        now = time.monotonic() if now is None else now
        store = getattr(self, "_tame_tribe_dedupe", None)
        if store is None:
            store = {}
            self._tame_tribe_dedupe = store
        key = (tribe_key, species)
        last = store.get(key)
        if last is not None and now - last < window_sec:
            return True
        store[key] = now
        if len(store) > 2000:
            cutoff = now - max(window_sec * 2, 3600.0)
            self._tame_tribe_dedupe = {k: v for k, v in store.items() if v >= cutoff}
        return False

    async def _announce_server_started(self, map_name: str, line: str) -> None:
        """服务器日志出现“启动完成、开始对外广播加入”时，发一条 QQ 群开服提醒。"""
        features = self.config["features"]
        if not features.get("server_started", True):
            return
        age = log_line_age_seconds(line)
        max_age = float(features.get("server_started_max_age_sec") or 900)
        if age is not None and (age > max_age or age < -120):
            # 旧日志（例如 tail_from_end=false 时补读历史日志）不重复提醒
            log.info("[开服提醒] 跳过旧日志里的开服记录（约 %.0f 秒前）: %s", max(0.0, age), map_name)
            return
        now = time.monotonic()
        last = self._startup_announced.get(map_name)
        if last is not None and now - last < 60.0:
            return
        self._startup_announced[map_name] = now
        display = self.display_map(map_name)
        server_name = self._server_names.get(map_name) or display
        text = self.render("server_started", map=display, server=server_name, server_name=server_name)
        self.log_event("event", text)
        log.info("[开服提醒] %s（地图 %s / 服务器 %s）", text, map_name, server_name)
        await self.send_group(text)

    async def _tame_batch_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(3.0)
                await self._flush_tame_batch(force=False)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("驯服攒批定时检查异常")

    async def _enqueue_tame_batch(self, map_name: str, ev: Dict[str, Any]) -> None:
        display = self.display_map(map_name)
        data = {k: v for k, v in ev.items() if k != "kind"}
        player_txt = str(data.get("player") or "").strip()
        tribe_txt = str(data.get("tribe") or "").strip()
        # 攒批里每条都带上部落名，方便区分是谁驯的（与「XX部落的YY」格式一致）
        if tribe_txt and player_txt:
            data["player"] = f"{tribe_txt}部落的{player_txt}"
        lang = str(self.config["features"].get("dinosaur_language") or "zh")
        for field in DINO_NAME_FIELDS.get("tame", ()):
            value = data.get(field)
            if isinstance(value, str) and value:
                data[field] = self.dinosaur_names.display(value, lang)
        body = self.render("tame", map=display, **data)
        # 现实时间（本地时钟 HH:MM，记录该只恐龙被驯服的那一刻），不用日志里的游戏/UTC 时间
        stamp = time.strftime("%H:%M", time.localtime())
        line = f"[{stamp}] {body}"

        items = self._tame_batch_items
        if not items:
            self._tame_batch_started = time.monotonic()
        items.append(line)
        await self._drain_tame_batches()

    async def _drain_tame_batches(self) -> None:
        items = self._tame_batch_items
        features = self.config.get("features") or {}
        try:
            count = max(1, min(1000, int(features.get("tame_batch_count") or 5)))
        except (TypeError, ValueError):
            count = 5
        while len(items) >= count:
            batch = items[:count]
            del items[:count]
            if items:
                self._tame_batch_started = time.monotonic()
            await self._send_tame_batch(batch)

    async def _flush_tame_batch(self, force: bool = False) -> None:
        items = self._tame_batch_items
        if not items:
            return
        features = self.config.get("features") or {}
        enabled = bool(features.get("tame_batch", False))
        try:
            max_min = max(0, min(1440, int(features.get("tame_batch_max_minutes", 10))))
        except (TypeError, ValueError):
            max_min = 10
        timeout_due = max_min > 0 and (time.monotonic() - self._tame_batch_started) >= max_min * 60.0
        if force or not enabled or timeout_due:
            batch = list(items)
            items.clear()
            await self._send_tame_batch(batch)

    async def _send_tame_batch(self, lines: List[str]) -> None:
        if not lines:
            return
        text = f"【驯服播报】全服新驯服 {len(lines)} 只恐龙\n" + "\n".join(lines)
        self.log_event("event", text)
        await self.send_group(text)

    async def on_game_event(self, map_name: str, ev: Dict[str, Any]) -> None:
        kind = ev["kind"]
        feature_key = FEATURE_OF_KIND.get(kind)
        if feature_key and not self.config["features"].get(feature_key, True):
            return
        if kind == "tame" and self.config["features"].get("tame_batch", False):
            await self._enqueue_tame_batch(map_name, ev)
            return
        # 自己人杀自己龙（同部落玩家击杀己方恐龙）：单独开关，默认不播报
        if kind == "dino_killed":
            owner_raw = str(ev.get("owner") or "").strip()
            killer_tribe = str(ev.get("killer_tribe") or "").strip()
            same_tribe_player = bool(ev.get("killer_is_player")) and bool(killer_tribe) and killer_tribe == owner_raw
            if same_tribe_player and not self.config["features"].get("dino_killed_by_tribe", False):
                log.debug("[事件] 跳过同部落玩家击杀己方恐龙（dino_killed_by_tribe=false）：%s", ev)
                return
        display = self.display_map(map_name)
        data = {k: v for k, v in ev.items() if k != "kind"}
        # 驯服通知可选带部落名（features.tame_show_tribe）：显示成「<部落名>部落的玩家」
        if kind == "tame" and self.config["features"].get("tame_show_tribe", False):
            tribe_txt = str(data.get("tribe") or "").strip()
            player_txt = str(data.get("player") or "").strip()
            if tribe_txt and player_txt:
                data["player"] = f"{tribe_txt}部落的{player_txt}"
        # 玩家被击杀通知可选带部落名（features.player_death_show_tribe）：显示成「<部落名>部落的玩家」
        if kind == "player_death" and self.config["features"].get("player_death_show_tribe", False):
            tribe_txt = str(data.get("tribe") or "").strip()
            player_txt = str(data.get("player") or "").strip()
            if tribe_txt and player_txt:
                tribe_prefix = tribe_txt if tribe_txt.endswith("部落") else tribe_txt + "部落"
                data["player"] = f"{tribe_prefix}的{player_txt}"
        # 自己恐龙被击杀：owner 是部落名，显示成「<部落名>部落」（如 无敌测试部落的巨蟹）
        if kind == "dino_killed":
            owner_txt = str(data.get("owner") or "").strip()
            data["owner"] = (owner_txt + "部落") if (owner_txt and not owner_txt.endswith("部落")) else owner_txt
        lang = str(self.config["features"].get("dinosaur_language") or "zh")
        for field in DINO_NAME_FIELDS.get(kind, ()):
            value = data.get(field)
            if isinstance(value, str) and value:
                data[field] = self.dinosaur_names.display(value, lang)
        text = self.render(kind, map=display, **data)
        self.log_event("event", text)
        await self.send_group(text)

    # ---------------- 配置热更新 ----------------

    async def apply_config(self, new_cfg: Dict[str, Any]) -> None:
        incoming = copy.deepcopy(new_cfg) if isinstance(new_cfg, dict) else {}
        # 把当前已连接但尚未写入配置的地图自动补进去，避免重启后丢失
        maps = incoming.get("maps")
        if not isinstance(maps, list):
            maps = []
        known = {str(m.get("name")) for m in maps if isinstance(m, dict) and m.get("name")}
        for client in self.clients.values():
            if client.map_name and client.map_name not in known:
                maps.append({"name": client.map_name, "alias": "", "log": "", "enabled": True})
                known.add(client.map_name)
        incoming["maps"] = maps

        normalized = normalize_config(incoming)
        old = self.config

        # SnowLuma 模式下，本机 SnowLuma 的 WS Token 以 SnowLuma 自己的配置文件为准，防止页面旧表单值覆盖自动同步的新 Token
        if str((normalized.get("napcat") or {}).get("mode") or "") == "snowluma":
            try:
                sl_root = self.snowluma.find_root()
                if sl_root is not None:
                    sl_eps = read_snowluma_ws_endpoints(sl_root)
                    for b in (normalized["onebot"].get("bindings") or []):
                        if not isinstance(b, dict):
                            continue
                        try:
                            b_port = urllib.parse.urlsplit(str(b.get("ws_url") or "")).port
                        except ValueError:
                            continue
                        for ep in sl_eps:
                            if int(ep.get("port") or 0) == int(b_port or 0) and ep.get("access_token"):
                                b["access_token"] = ep["access_token"]
                    if normalized["onebot"].get("bindings"):
                        b0 = normalized["onebot"]["bindings"][0]
                        normalized["onebot"]["ws_url"] = b0.get("ws_url", "")
                        normalized["onebot"]["access_token"] = b0.get("access_token", "")
            except Exception:  # noqa: BLE001
                log.exception("SnowLuma 模式同步 Token 失败")

        hub_changed = (str(old["hub"].get("host")), int(old["hub"].get("port"))) != (
            str(normalized["hub"].get("host")), int(normalized["hub"].get("port"))
        )
        onebot_changed = json.dumps(old["onebot"].get("bindings") or [], sort_keys=True, ensure_ascii=False) != \
            json.dumps(normalized["onebot"].get("bindings") or [], sort_keys=True, ensure_ascii=False)

        old_root = str(old.get("servers_root") or "")
        new_root = str(normalized.get("servers_root") or "")
        old_tail_cfg = (
            old["features"].get("tail_from_end"), old_root,
            [(m["name"], resolve_map_log(m, old_root), m["enabled"]) for m in old["maps"]],
        )
        new_tail_cfg = (
            normalized["features"].get("tail_from_end"), new_root,
            [(m["name"], resolve_map_log(m, new_root), m["enabled"]) for m in normalized["maps"]],
        )

        self.config = normalized
        save_config(self.config_path, normalized)
        try:
            # 关闭驯服攒批或调小只数时立即按新规则结算一次
            await self._flush_tame_batch(force=not normalized["features"].get("tame_batch", False))
            if normalized["features"].get("tame_batch", False) and self._tame_batch_items:
                await self._drain_tame_batches()
        except Exception:  # noqa: BLE001
            log.exception("更新驯服攒批设置时结算缓冲失败")
        try:
            self.auto_start.wake()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sleep_blocker.poke()
        except Exception:  # noqa: BLE001
            pass
        try:
            await asyncio.to_thread(self.wake_task.sync)
        except Exception:  # noqa: BLE001
            log.exception("同步 Windows 唤醒任务失败")
        try:
            self.ark_update.wake()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.hanhua_update.wake()
        except Exception:  # noqa: BLE001
            pass
        old_nc_mode = str((old.get("napcat") or {}).get("mode") or "builtin")
        new_nc_mode = str((normalized.get("napcat") or {}).get("mode") or "builtin")
        # 自动重登参数（快速登录账号 / 密码 MD5）有变化时同步到 NapCat 的 .env 与 webui.json
        try:
            old_qp = str((old.get("napcat") or {}).get("quick_password_md5") or "")
            new_qp = str((normalized.get("napcat") or {}).get("quick_password_md5") or "")
            old_qq = str((old.get("napcat") or {}).get("quick_login_qq") or "")
            new_qq = str((normalized.get("napcat") or {}).get("quick_login_qq") or "")
            if (old_qp != new_qp or old_qq != new_qq or new_qp) and new_nc_mode == "builtin":
                if self.napcat.sync_auto_login_config():
                    if old_qp != new_qp:
                        running_now = self.napcat._proc_alive() or bool(
                            self.napcat._read_pid() and self.napcat._pid_alive(self.napcat._read_pid() or 0))
                        if running_now and self.napcat._want_running():
                            self.log_event("napcat", "已更新密码回退登录配置（NAPCAT_QUICK_PASSWORD_MD5），正在自动重启 NapCat 使其生效")
                            self.napcat.start_launch()
                        else:
                            self.log_event("napcat", "已更新密码回退登录配置（NAPCAT_QUICK_PASSWORD_MD5），下次启动 NapCat 生效")
        except Exception:  # noqa: BLE001
            pass

        # 接入方式：「使用已有框架 / SnowLuma」时不允许自带 NapCat 在后台残留运行（含孤儿进程），避免互顶 QQ / 占用 3001
        if new_nc_mode in ("existing", "snowluma"):
            try:
                _ok, msg = self.napcat.stop()
                if old_nc_mode != new_nc_mode or "已停止" in msg:
                    self.log_event("napcat", f"未使用自带 NapCat 接入方式，自带 NapCat 已关闭：{msg}")
            except Exception:  # noqa: BLE001
                log.exception("切换接入方式时停止自带 NapCat 失败")
        if old_nc_mode == "snowluma" and new_nc_mode != "snowluma":
            try:
                self.snowluma.stop()
            except Exception:  # noqa: BLE001
                log.exception("切换出 SnowLuma 模式时停止 SnowLuma 失败")
        try:
            self.plugin_deployer._cache = None
        except Exception:  # noqa: BLE001
            pass
        try:
            # 定时任务配置变了立刻重算下次执行时间，面板保存后马上就能看到
            tk_new = normalized.get("tasks") or {}
            if TasksScheduler._sig_of(tk_new) != self.tasks._sig:
                self.tasks._reset(tk_new)
        except Exception:  # noqa: BLE001
            log.exception("重设定时任务失败")

        if hub_changed:
            await self.stop_hub()
            await self.start_hub()
        if onebot_changed:
            await self.onebot.restart()
        if old_tail_cfg != new_tail_cfg:
            await self.stop_tailers()
            self.start_tailers()

        self.log_event("config", "配置已保存并生效")

    def public_config(self) -> Dict[str, Any]:
        return copy.deepcopy(self.config)

    def build_state(self) -> Dict[str, Any]:
        connected_maps: Dict[str, Dict[str, Any]] = {}
        for c in self.clients.values():
            info = connected_maps.setdefault(c.map_name, {"count": 0, "ports": []})
            info["count"] += 1
            if c.server_port:
                info["ports"].append(c.server_port)

        servers_root = str(self.config.get("servers_root") or "")
        try:
            asm_profiles = asm_profile_lookup(servers_root)
        except Exception:  # noqa: BLE001
            asm_profiles = {}

        def profile_of(name: str, log_path: str) -> Dict[str, str]:
            inst_dir = _instance_dir_from_log(log_path)
            if not inst_dir and servers_root:
                cand = Path(servers_root) / str(name or "")
                if cand.is_dir():
                    inst_dir = str(cand)
            if not inst_dir:
                return {}
            return asm_profiles.get(_norm_path_key(inst_dir)) or {}

        maps_view = []
        seen = set()
        for entry in self.config["maps"]:
            name = entry["name"]
            seen.add(name)
            try:
                rcon = rcon_public(resolve_map_rcon(entry, servers_root))
            except Exception as exc:  # noqa: BLE001
                rcon = {"ready": False, "source": "", "port": 0, "host": "127.0.0.1",
                        "message": f"读取 RCON 配置失败: {exc}", "ini": ""}
            map_log = resolve_map_log(entry, servers_root)
            pf = profile_of(name, map_log)
            maps_view.append({
                "name": name,
                "alias": entry.get("alias") or "",
                "display": self.display_map(name),
                "asm_name": pf.get("name") or "",
                "asm_folder": pf.get("folder") or "",
                "asm_id": pf.get("id") or "",
                "log": map_log,
                "enabled": bool(entry.get("enabled", True)),
                "plugin_online": name in connected_maps,
                "plugin_connections": connected_maps.get(name, {}).get("count", 0),
                "online_count": len(self.online.get(name, ())),
                "rcon": rcon,
            })
        for name, info in connected_maps.items():
            if name not in seen:
                pf = profile_of(name, "")
                maps_view.append({
                    "name": name,
                    "alias": "",
                    "display": self.display_map(name),
                    "asm_name": pf.get("name") or "",
                    "asm_folder": pf.get("folder") or "",
                    "asm_id": pf.get("id") or "",
                    "log": "",
                    "enabled": True,
                    "plugin_online": True,
                    "plugin_connections": info["count"],
                    "online_count": len(self.online.get(name, ())),
                    "rcon": {"ready": False, "source": "", "port": 0, "host": "127.0.0.1",
                             "message": "该地图是插件自动发现的，还没添加到配置，可在「地图与日志」里点刷新添加",
                             "ini": ""},
                })

        try:
            plugin = self.plugin_deployer.status()
        except Exception as exc:  # noqa: BLE001
            log.warning("读取插件部署状态失败: %s", exc)
            plugin = {"dll_found": False, "dll_path": "", "dll_size": 0, "root": "", "root_exists": False,
                      "instances": [], "upload_dir": str(BASE_DIR), "error": str(exc)}
        try:
            tasks = self.tasks.status()
        except Exception as exc:  # noqa: BLE001
            tasks = {"next_run": None, "next_run_text": "", "seconds_left": 0,
                     "last_result": None, "error": str(exc)}
        try:
            auto_start = self.auto_start.status()
        except Exception as exc:  # noqa: BLE001
            auto_start = {"enabled": False, "running": False, "last_error": str(exc)}
        try:
            ark_update = self.ark_update.status()
        except Exception as exc:  # noqa: BLE001
            ark_update = {"enabled": False, "running": False, "last_error": str(exc)}

        return {
            "version": VERSION,
            "uptime": int(time.time() - self.started_at),
            "onebot": {
                "connected": self.onebot.connected,
                "connected_any": self.onebot.connected_any,
                "ws_url": self.config["onebot"].get("ws_url", ""),
                "group_id": int(self.config["onebot"].get("group_id") or 0),
                "bot_qq": int(self.config["onebot"].get("bot_qq") or 0),
                "bindings_count": len(self.config["onebot"].get("bindings") or []),
            },
            "onebot_bindings": self.onebot.status_list(),
            "hub": {
                "listening": self.hub_server is not None,
                "host": self.config["hub"].get("host", ""),
                "port": int(self.config["hub"].get("port") or 0),
                "clients": len(self.clients),
            },
            "servers_root": servers_root,
            "password_set": bool(str(self.config["web"].get("password") or "")),
            "napcat": self._napcat_state_safe(),
            "snowluma": self.snowluma.status(),
            "update": self.updater.status(),
            "mapdata": self.mapdata.status(),
            "dinosaur_names": {
                "count": len(self.dinosaur_names),
                "language": self.config["features"].get("dinosaur_language", "zh"),
            },
            "maps": maps_view,
            "tasks": tasks,
            "runtime": {
                "prevent_sleep": bool((self.config.get("runtime") or {}).get("prevent_sleep", False)),
                "sleep_blocked": bool(getattr(self.sleep_blocker, "active", False)),
                "wake_task": self.wake_task.status(),
                "platform": os.name,
            },
            "auto_start": auto_start,
            "ark_update": ark_update,
            "hanhua_update": self.hanhua_update.status(),
            "resource_map": self._resource_map_state(),
            "plugin": plugin,
            "logs": {
                "file": str(LOG_FILE),
                "exists": LOG_FILE.is_file(),
                "size": LOG_FILE.stat().st_size if LOG_FILE.is_file() else 0,
            },
            "players": {
                "profiles": len(self.players.profiles),
                "bindings": len(self.players.bindings),
                "online": len(self.eos_sessions),
            },
            "config": self.public_config(),
            "events": list(self.events)[-100:],
            "started_at": int(self.started_at),
        }

    def _napcat_state_safe(self) -> Dict[str, Any]:
        try:
            return self.napcat.status()
        except Exception as exc:  # noqa: BLE001
            log.exception("读取 NapCat 状态失败")
            return {"phase": "idle", "message": "", "error": str(exc), "installed": False,
                    "qq_installed": False, "qq_path": "",
                    "running": False, "connected": False, "busy": False, "sources": [], "qrcode": "",
                    "install_dir": "", "selected_source": "auto", "log": [], "webui_url": "",
                    "version": "", "source": "", "asset": "", "detail": ""}

    # ---------------- Web 管理面板 ----------------

    def _authorized(self, request: web.Request) -> bool:
        pwd = str(self.config["web"].get("password") or "")
        if not pwd:
            return True
        return request.headers.get("X-Password", "") == pwd

    def _resource_map_state(self) -> Dict[str, Any]:
        cfg = self.config
        base = {
            "enabled": bool(cfg["features"].get("resource_map", False)),
            "group_ids": list((cfg.get("resource_map") or {}).get("group_ids") or []),
        }
        if self.ark_maps is None:
            base.update({"available": False, "error": getattr(self, "_ark_maps_error", "资源分布模块未初始化"),
                         "maps": 0, "cache": 0, "logs": []})
            return base
        try:
            base.update({
                "available": self.ark_maps.available,
                "error": self.ark_maps.unavailable_reason,
                "maps": len(self.ark_maps.maps),
                "cache": len(self.ark_maps.cache_list()),
                "logs": list(self.ark_maps.logs)[:5],
            })
        except Exception as exc:  # noqa: BLE001
            base.update({"available": False, "error": str(exc), "maps": 0, "cache": 0, "logs": []})
        return base

    def _ark_maps_guard(self) -> Optional[web.Response]:
        if self.ark_maps is None:
            return web.json_response(
                {"ok": False, "error": getattr(self, "_ark_maps_error", "资源分布模块未初始化")}, status=500)
        if not self.ark_maps.available:
            return web.json_response(
                {"ok": False, "error": self.ark_maps.unavailable_reason or "资源分布数据不可用"}, status=503)
        return None

    async def _handle_maps_state(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.ark_maps is None:
            return web.json_response({
                "ok": True, "available": False, "enabled": bool(self.config["features"].get("resource_map", False)),
                "group_ids": list((self.config.get("resource_map") or {}).get("group_ids") or []),
                "maps": [], "cache": [], "logs": [], "error": getattr(self, "_ark_maps_error", "资源分布模块未初始化"),
                "deploy": self.mapdata.status(),
                "onebot_connected": bool(self.onebot.connected),
                "active_qq": next((int(c.detected_qq or 0) for c in self.onebot.clients if c.active), 0),
            })
        info = self.ark_maps.web_info()
        info["ok"] = True
        info["deploy"] = self.mapdata.status()
        info.update({
            "enabled": bool(self.config["features"].get("resource_map", False)),
            "group_ids": list((self.config.get("resource_map") or {}).get("group_ids") or []),
            "onebot_connected": bool(self.onebot.connected),
            "active_qq": next((int(c.detected_qq or 0) for c in self.onebot.clients if c.active), 0),
        })
        return web.json_response(info)

    def _alias_file_path(self) -> Path:
        if self.ark_maps is not None:
            return Path(self.ark_maps.alias_file)
        return BASE_DIR / DEFAULT_ALIAS_FILENAME

    def _alias_status_fallback(self, path: Path, content: str) -> Dict[str, Any]:
        return {
            "total": 0, "species": 0, "resource": 0, "map": 0,
            "species_entries": 0, "resource_entries": 0, "map_entries": 0, "warnings": [],
            "loaded_at": "", "error": "", "path": str(path), "exists": path.is_file(), "content": content,
        }

    async def _handle_maps_aliases_get(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.ark_maps is not None:
            info = await asyncio.get_running_loop().run_in_executor(
                None, lambda: self.ark_maps.alias_status(include_content=True))
        else:
            p = self._alias_file_path()
            content = DEFAULT_ALIAS_TEMPLATE
            try:
                if p.is_file():
                    content = p.read_text(encoding="utf-8-sig")
            except Exception:
                pass
            info = self._alias_status_fallback(p, content)
        info["ok"] = True
        return web.json_response(info)

    async def _handle_maps_aliases_save(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        content = str(body.get("content") if body.get("content") is not None else "")
        if len(content) > 512 * 1024:
            return web.json_response({"ok": False, "error": "内容过大（上限 512KB）"}, status=400)
        try:
            if self.ark_maps is not None:
                info = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: self.ark_maps.save_alias_text(content))
            else:
                p = self._alias_file_path()
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8-sig")
                info = self._alias_status_fallback(p, content)
        except Exception as exc:  # noqa: BLE001
            log.warning("保存 nicknames.txt 失败: %s", exc)
            return web.json_response({"ok": False, "error": str(exc)})
        info["ok"] = True
        self.log_event("map", f"保存自定义称呼对照表：生效 {info.get('total', 0)} 条")
        return web.json_response(info)

    async def _handle_maps_aliases_reload(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.ark_maps is not None:
            loop = asyncio.get_running_loop()
            def _do_reload():
                self.ark_maps.ensure_alias_file()
                self.ark_maps.reload_aliases()
                return self.ark_maps.alias_status(include_content=True)
            info = await loop.run_in_executor(None, _do_reload)
        else:
            p = self._alias_file_path()
            content = p.read_text(encoding="utf-8-sig") if p.is_file() else DEFAULT_ALIAS_TEMPLATE
            info = self._alias_status_fallback(p, content)
        info["ok"] = True
        return web.json_response(info)

    async def _handle_maps_aliases_open(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)

        def _open_notepad():
            if self.ark_maps is not None:
                p = self.ark_maps.ensure_alias_file()
            else:
                p = self._alias_file_path()
                p.parent.mkdir(parents=True, exist_ok=True)
                if not p.is_file():
                    p.write_text(DEFAULT_ALIAS_TEMPLATE, encoding="utf-8-sig")
            if os.name == "nt":
                subprocess.Popen(["notepad.exe", str(p)])
            else:
                os.startfile(str(p))  # type: ignore[attr-defined]
            return str(p)

        try:
            path = await asyncio.get_running_loop().run_in_executor(None, _open_notepad)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)})
        return web.json_response({"ok": True, "path": path})

    async def _handle_maps_aliases_reset(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            if self.ark_maps is not None:
                info = await asyncio.get_running_loop().run_in_executor(
                    None, self.ark_maps.reset_aliases)
            else:
                p = self._alias_file_path()
                p.write_text(DEFAULT_ALIAS_TEMPLATE, encoding="utf-8-sig")
                info = self._alias_status_fallback(p, DEFAULT_ALIAS_TEMPLATE)
                info["content"] = DEFAULT_ALIAS_TEMPLATE
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)})
        info["ok"] = True
        self.log_event("map", "恢复默认全量称呼对照表")
        return web.json_response(info)

    async def _render_map_meta(self, kind: str, map_id: str, res: str = "", target: str = "") -> Dict[str, Any]:
        loop = asyncio.get_running_loop()
        if kind == "spawn":
            return await loop.run_in_executor(None, lambda: self.ark_maps.render_spawn(map_id, target))
        return await loop.run_in_executor(None, lambda: self.ark_maps.render_resource(map_id, res))

    @staticmethod
    def _meta_json(meta: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in meta.items() if not str(k).startswith("_")}

    async def _handle_maps_render(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        guard = self._ark_maps_guard()
        if guard is not None:
            return guard
        kind = str(request.query.get("kind") or "res").strip().lower()
        map_id = str(request.query.get("map_id") or "").strip()
        res = str(request.query.get("res") or "").strip()
        target = str(request.query.get("target") or "").strip()
        if not map_id or (kind == "spawn" and not target) or (kind != "spawn" and not res):
            return web.json_response({"ok": False, "error": "参数不完整"}, status=400)
        try:
            meta = await self._render_map_meta("spawn" if kind == "spawn" else "res", map_id, res, target)
        except Exception as exc:  # noqa: BLE001
            log.warning("生成资源分布图失败 kind=%s map=%s res=%s target=%s: %s", kind, map_id, res, target, exc)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        pub = self._meta_json(meta)
        return web.json_response({
            "ok": True, "meta": pub, "caption": meta.get("caption") or "",
            "image_url": f"/api/maps/image/{meta['id']}?v={int(float(meta.get('created_ts') or 0))}",
        })

    async def _handle_maps_image(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.ark_maps is None:
            return web.json_response({"error": "资源分布模块未初始化"}, status=404)
        cache_id = str(request.match_info.get("cache_id") or "")
        path = self.ark_maps.cache_path(cache_id)
        if path is None:
            return web.json_response({"error": "图片不存在或已过期，请重新生成"}, status=404)
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def _handle_maps_send(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        guard = self._ark_maps_guard()
        if guard is not None:
            return guard
        body = await self._read_json_body(request)
        cfg = self.config
        if not cfg["features"].get("resource_map", False):
            return web.json_response({"ok": False, "error": "请先勾选「资源分布 / 刷龙图查询」并点击保存"}, status=400)
        allowed = _norm_group_ids((cfg.get("resource_map") or {}).get("group_ids"))
        if not allowed:
            return web.json_response(
                {"ok": False, "error": "还没有设置资源分布图推送群号：请先在上方填写群号（多个用逗号分隔）并保存"}, status=400)
        want = _norm_group_ids(body.get("groups"))
        groups = [g for g in (want or allowed) if g in allowed]
        if not groups:
            return web.json_response({"ok": False, "error": "只能发送到「资源分布」里设置好的群号"}, status=400)
        try:
            cache_id = str(body.get("cache_id") or "").strip()
            if cache_id:
                meta = self.ark_maps.get_meta(cache_id)
                if not meta or not (self.ark_maps.cache_dir / str(meta.get("file") or "")).is_file():
                    return web.json_response({"ok": False, "error": "图片缓存不存在，请重新生成"}, status=400)
            else:
                kind = str(body.get("kind") or "res").strip().lower()
                map_id = str(body.get("map_id") or "").strip()
                meta = await self._render_map_meta(
                    "spawn" if kind == "spawn" else "res", map_id,
                    str(body.get("res") or "").strip(), str(body.get("target") or "").strip())
            data = (self.ark_maps.cache_dir / str(meta["file"])).read_bytes()
        except Exception as exc:  # noqa: BLE001
            log.warning("面板发送资源分布图失败: %s", exc)
            return web.json_response({"ok": False, "error": f"生成图片失败：{exc}"}, status=400)
        caption = str(meta.get("caption") or "")
        note = str(body.get("note") or "").strip()
        if note:
            caption = caption + "\n" + note
        res = await self.onebot.send_to_groups(groups, text=caption, image=data)
        ok = bool(res.get("ok"))
        sent = [int(g) for g in (res.get("sent") or [])]
        self.ark_maps.record_send(meta, sent, ok, via="panel", note=note, error=str(res.get("error") or ""))
        self.log_event("map", f"面板发送 {meta.get('title')} → 群 {sent}（{'成功' if ok else '失败'}）")
        return web.json_response({
            "ok": ok, "meta": self._meta_json(meta), "caption": caption,
            "image_url": f"/api/maps/image/{meta['id']}?v={int(float(meta.get('created_ts') or 0))}",
            "sent": sent, "failed": res.get("failed") or [], "error": res.get("error") or "",
        })

    def make_web_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/api/state", self._handle_state)
        app.router.add_post("/api/config", self._handle_save_config)
        app.router.add_post("/api/test", self._handle_test)
        app.router.add_post("/api/napcat/install", self._handle_napcat_install)
        app.router.add_post("/api/napcat/launch", self._handle_napcat_launch)
        app.router.add_post("/api/napcat/stop", self._handle_napcat_stop)
        app.router.add_post("/api/napcat/check", self._handle_napcat_check)
        app.router.add_post("/api/snowluma/deploy", self._handle_snowluma_deploy)
        app.router.add_post("/api/snowluma/launch", self._handle_snowluma_launch)
        app.router.add_post("/api/snowluma/stop", self._handle_snowluma_stop)
        app.router.add_post("/api/snowluma/attach", self._handle_snowluma_attach)
        app.router.add_post("/api/snowluma/qq", self._handle_snowluma_qq)
        app.router.add_get("/api/logs", self._handle_logs)
        app.router.add_get("/api/logs/download", self._handle_logs_download)
        app.router.add_post("/api/tasks/run", self._handle_task_run)
        app.router.add_post("/api/pick_folder", self._handle_pick_folder)
        app.router.add_post("/api/auto_start/check", self._handle_auto_start_check)
        app.router.add_post("/api/ark_update/check", self._handle_ark_update_check)
        app.router.add_post("/api/ark_update/test_notify", self._handle_ark_update_test_notify)
        app.router.add_post("/api/ark_update/discord_channels", self._handle_ark_update_discord_channels)
        app.router.add_post("/api/hanhua_update/check", self._handle_hanhua_update_check)
        app.router.add_post("/api/hanhua_update/test_notify", self._handle_hanhua_update_test_notify)
        app.router.add_get("/api/maps/state", self._handle_maps_state)
        app.router.add_get("/api/maps/aliases", self._handle_maps_aliases_get)
        app.router.add_post("/api/maps/aliases/save", self._handle_maps_aliases_save)
        app.router.add_post("/api/maps/aliases/reload", self._handle_maps_aliases_reload)
        app.router.add_post("/api/maps/aliases/open", self._handle_maps_aliases_open)
        app.router.add_post("/api/maps/aliases/reset", self._handle_maps_aliases_reset)
        app.router.add_get("/api/maps/render", self._handle_maps_render)
        app.router.add_get("/api/maps/image/{cache_id}", self._handle_maps_image)
        app.router.add_post("/api/maps/send", self._handle_maps_send)
        app.router.add_post("/api/onebot/scan", self._handle_onebot_scan)
        app.router.add_post("/api/plugin/deploy", self._handle_plugin_deploy)
        app.router.add_post("/api/plugin/discover", self._handle_plugin_discover)
        app.router.add_post("/api/plugin/upload", self._handle_plugin_upload)
        app.router.add_post("/api/plugin/use_builtin", self._handle_plugin_use_builtin)
        app.router.add_post("/api/plugin/refresh", self._handle_plugin_refresh)
        app.router.add_get("/api/update/info", self._handle_update_info)
        app.router.add_post("/api/update/check", self._handle_update_info)
        app.router.add_post("/api/update/apply", self._handle_update_apply)
        app.router.add_post("/api/mapdata/deploy", self._handle_mapdata_deploy)
        app.router.add_post("/api/shutdown", self._handle_shutdown)
        return app

    async def _handle_update_info(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        refresh = request.method == "POST" or request.query.get("refresh") == "1"
        try:
            return web.json_response(await self.updater.get_info(refresh=refresh))
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def _handle_update_apply(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            st = self.updater.start_apply()
            return web.json_response({"ok": True, "status": st})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            log.exception("启动一键更新失败")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def _handle_mapdata_deploy(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            st = self.mapdata.start_deploy()
            return web.json_response({"ok": True, "status": st})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            log.exception("启动地图数据包部署失败")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def _handle_index(self, request: web.Request) -> web.StreamResponse:
        index = WEB_DIR / "index.html"
        if not index.exists():
            return web.Response(text="web/index.html 不存在", status=500)
        return web.FileResponse(index, headers={"Cache-Control": "no-cache"})

    async def _handle_state(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response(self.build_state())

    async def _handle_save_config(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "invalid json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid config"}, status=400)
        try:
            await self.apply_config(body)
        except Exception as exc:  # noqa: BLE001
            log.exception("保存配置失败")
            return web.json_response({"error": str(exc)}, status=500)
        return web.json_response({"ok": True, "state": self.build_state()})

    async def _handle_test(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        text = str((body or {}).get("text") or "【CrossChat】测试消息，收到说明 QQ 机器人连接正常")
        ok = await self.onebot.send_group(text)
        return web.json_response({"ok": ok})

    async def _read_json_body(self, request: web.Request) -> Dict[str, Any]:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return {}
        return body if isinstance(body, dict) else {}

    def _napcat_builtin_guard(self) -> Optional[web.Response]:
        mode = str((self.config.get("napcat") or {}).get("mode") or "builtin")
        if mode == "builtin":
            return None
        return web.json_response({
            "ok": False,
            "error": ("当前「QQ 接入方式」是「使用服务器上已登录的 QQ 机器人框架」，不需要安装/启动自带 NapCat。"
                      "请在「接入 QQ 群」里填好已有框架的 OneBot WebSocket 地址/Token/群号；"
                      "或者把接入方式改回「用自带 NapCat 一键部署 + 扫码登录」。"),
        }, status=400)

    async def _handle_napcat_install(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        guard = self._napcat_builtin_guard()
        if guard is not None:
            return guard
        body = await self._read_json_body(request)
        force = bool(body.get("force"))
        if not self.napcat.start_install(force=force):
            return web.json_response({"ok": False, "error": "正在安装中，请稍候"}, status=409)
        return web.json_response({"ok": True, "state": self.build_state()})

    async def _handle_napcat_launch(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        guard = self._napcat_builtin_guard()
        if guard is not None:
            return guard
        if not self.napcat.has_install():
            return web.json_response({"ok": False, "error": "还没有安装 QQ 机器人程序，请先点「下载 QQ 机器人」"}, status=400)
        if self.napcat.find_qq() is None:
            return web.json_response({"ok": False, "error": "还没有检测到电脑版 QQ。请先自己下载并安装 QQ（官网 im.qq.com，一路点下一步即可），装好后稍等几秒再点「我已装好 QQ，继续」"}, status=400)
        if not self.napcat.start_launch():
            return web.json_response({"ok": False, "error": "正在启动中…"}, status=409)
        return web.json_response({"ok": True, "state": self.build_state()})

    async def _handle_napcat_stop(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ok, message = self.napcat.stop()
        if not ok:
            return web.json_response({"ok": False, "error": message}, status=409)
        return web.json_response({"ok": True, "message": message, "state": self.build_state()})

    async def _handle_napcat_check(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        guard = self._napcat_builtin_guard()
        if guard is not None:
            return guard
        try:
            await self.napcat.refresh_sources()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=502)
        return web.json_response({"ok": True, "state": self.build_state()})

    async def _handle_snowluma_deploy(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        force = bool(body.get("force"))
        accept_eula = bool(body.get("accept_eula"))
        try:
            started = self.snowluma.start_deploy(force=force, accept_eula=accept_eula)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        if not started:
            return web.json_response({"ok": False, "error": "正在安装中，请稍候"}, status=409)
        return web.json_response({"ok": True, "state": self.build_state()})

    async def _handle_snowluma_launch(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ok, msg = self.snowluma.start_launch()
        if not ok:
            return web.json_response({"ok": False, "error": msg}, status=400)
        return web.json_response({"ok": True, "message": msg, "state": self.build_state()})

    async def _handle_snowluma_stop(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ok, msg = self.snowluma.stop()
        return web.json_response({"ok": ok, "message": msg, "error": "" if ok else msg, "state": self.build_state()},
                                 status=200 if ok else 409)

    async def _handle_snowluma_attach(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ok, msg = await self.snowluma.attach_now()
        return web.json_response({"ok": ok, "message": msg, "state": self.build_state()})

    async def _handle_snowluma_qq(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ok, msg = self.snowluma.open_qq()
        return web.json_response({"ok": ok, "message": msg, "error": "" if ok else msg},
                                 status=200 if ok else 400)

    # ---------------- 运行日志接口 ----------------

    @staticmethod
    def _read_log_tail(max_lines: int = 400, max_bytes: int = 512 * 1024) -> str:
        if not LOG_FILE.is_file():
            return ""
        try:
            size = LOG_FILE.stat().st_size
            with open(LOG_FILE, "rb") as f:
                if size > max_bytes:
                    f.seek(size - max_bytes)
                    raw = f.read(max_bytes)
                else:
                    raw = f.read()
            text = raw.decode("utf-8", "replace")
            if size > max_bytes:
                # 丢掉被截断的第一行
                text = text.split("\n", 1)[1] if "\n" in text else text
            lines = text.splitlines()
            if max_lines > 0 and len(lines) > max_lines:
                lines = lines[-max_lines:]
            return "\n".join(lines)
        except OSError as exc:
            return f"读取日志失败: {exc}"

    async def _handle_logs(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            lines = int(request.query.get("lines") or 400)
        except ValueError:
            lines = 400
        lines = max(10, min(lines, 3000))
        text = self._read_log_tail(lines)
        size = LOG_FILE.stat().st_size if LOG_FILE.is_file() else 0
        return web.json_response({
            "ok": True, "text": text, "path": str(LOG_FILE), "exists": LOG_FILE.is_file(),
            "size": size, "lines": len(text.splitlines()) if text else 0,
        })

    async def _handle_logs_download(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if not LOG_FILE.is_file():
            return web.json_response({"ok": False, "error": f"日志文件不存在：{LOG_FILE}"}, status=404)
        # 同时把当前内存缓冲区的日志刷盘，确保下载的是最新内容
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:  # noqa: BLE001
                pass
        name = f"crosschat-log-{time.strftime('%Y%m%d-%H%M%S')}.log"
        return web.FileResponse(LOG_FILE, headers={
            "Content-Type": "text/plain; charset=utf-8",
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        })

    # ---------------- 定时任务接口 ----------------

    async def _handle_pick_folder(self, request: web.Request) -> web.StreamResponse:
        """弹出系统「选择文件夹」对话框（在运行本程序的电脑上），返回用户选中的绝对路径。
        请求体可带 {"initial": 已有路径, "title": 对话框标题}。用户取消返回 {"ok": false, "cancelled": true}。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        initial = str(body.get("initial") or "").strip()
        title = str(body.get("title") or "选择文件夹").strip() or "选择文件夹"
        if getattr(self, "_pick_folder_busy", False):
            return web.json_response({"ok": False, "error": "已经打开了一个「选择文件夹」对话框，请先在上面选择或取消",
                                      "busy": True}, status=409)
        self._pick_folder_busy = True
        try:
            path = await asyncio.to_thread(pick_folder_dialog, initial, title)
        except Exception as exc:  # noqa: BLE001
            log.warning("弹出「选择文件夹」对话框失败: %s", exc)
            return web.json_response({"ok": False, "error": str(exc)})
        finally:
            self._pick_folder_busy = False
        if not path:
            return web.json_response({"ok": False, "cancelled": True})
        return web.json_response({"ok": True, "path": path})

    async def _handle_task_run(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        kind = str(body.get("kind") or "wipe").strip().lower()
        if kind not in ("wipe", "save"):
            return web.json_response({"ok": False, "error": "kind 只能是 wipe（清理野生龙）或 save（存档）"}, status=400)
        result = await self.run_task_action(kind, scheduled=False)
        return web.json_response({"ok": bool(result.get("ok")), "result": result, "state": self.build_state()})

    # ---------------- 自动开服监控接口 ----------------

    async def _handle_auto_start_check(self, request: web.Request) -> web.StreamResponse:
        """立即执行一轮自动开服检测（面板「立即检测一次」按钮）。
        请求体可带 {"auto_start": {...}}（面板当前填写但还没保存的临时设置），
        这样填完网址/密码就能先测试连通性，不必先保存；带临时设置时只检测、不自动开服、不发停服提醒。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        draft = body.get("auto_start")
        cfg = self.config.get("auto_start") or {}
        dry_run = False
        if isinstance(draft, dict) and draft:
            merged = copy.deepcopy(self.config)
            aas = dict(cfg)
            for k in ("enabled", "mode", "base_url", "key", "interval_sec", "start_cooldown_sec",
                      "request_timeout_sec", "only_names", "notify_group"):
                if k in draft:
                    aas[k] = draft[k]
            merged["auto_start"] = aas
            cfg = normalize_config(merged)["auto_start"]
            dry_run = True
        mode = str(cfg.get("mode") or "local")
        if mode == "panel" and not str(cfg.get("base_url") or "").strip():
            return web.json_response({"ok": False, "error": "还没有填写网页面板地址（小灰灰 web 管理网页的网址）",
                                      "state": self.build_state()}, status=400)
        result = await self.auto_start.check_once(cfg=cfg, dry_run=dry_run)
        return web.json_response({
            "ok": bool(result.get("ok")), "error": result.get("error") or "",
            "dry_run": dry_run, "result": result, "state": self.build_state(),
        })

    # ---------------- ARK 官方更新公告接口 ----------------

    async def _handle_ark_update_check(self, request: web.Request) -> web.StreamResponse:
        """立即检测一次 ARK 官方更新公告。请求体带 ark_update（面板未保存草稿）时只检测、不推送、不记基线。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        draft = body.get("ark_update")
        try:
            if isinstance(draft, dict) and draft:
                merged = dict(self.config.get("ark_update") or {})
                for k in ("enabled", "interval_sec", "use_arkbaike", "use_dinoindex", "use_forum", "discord_token",
                          "discord_channel_id", "steamcmd_path", "notify_group", "lang"):
                    if k in draft:
                        merged[k] = draft[k]
                norm = normalize_config({**self.config, "ark_update": merged})["ark_update"]
                result = await self.ark_update.check_once(cfg=norm, push=False, save_state=False)
                return web.json_response({"ok": True, "dry_run": True, "result": result,
                                          "state": self.build_state()})
            result = await self.ark_update.check_once(push=None, save_state=True)
            return web.json_response({"ok": bool(result.get("ok")), "result": result,
                                      "state": self.build_state()})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc), "state": self.build_state()}, status=502)

    def _ark_merge_draft(self, draft: Any) -> Dict[str, Any]:
        merged = dict(self.config.get("ark_update") or {})
        if isinstance(draft, dict) and draft:
            for k in ("enabled", "interval_sec", "use_arkbaike", "use_dinoindex", "use_forum", "discord_token",
                      "discord_channel_id", "steamcmd_path", "notify_group", "lang"):
                if k in draft:
                    merged[k] = draft[k]
        return normalize_config({**self.config, "ark_update": merged})["ark_update"]

    async def _handle_ark_update_test_notify(self, request: web.Request) -> web.StreamResponse:
        """测试：把各更新源当前最新版本整理成公告，直接发到 QQ 群（请求体可带未保存草稿 ark_update）。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        draft = body.get("ark_update")
        try:
            cfg = self._ark_merge_draft(draft) if isinstance(draft, dict) and draft else None
            result = await self.ark_update.send_latest_notice(cfg=cfg)
            return web.json_response({**result, "state": self.build_state()})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc), "state": self.build_state()}, status=502)

    async def _handle_ark_update_discord_channels(self, request: web.Request) -> web.StreamResponse:
        """用 Discord Bot Token 自动识别 Follow 官方补丁频道的接收频道，或列出可选频道。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        draft = body.get("ark_update") if isinstance(body.get("ark_update"), dict) else None
        cfg = self._ark_merge_draft(draft)
        token = str(body.get("token") or cfg.get("discord_token") or "").strip()
        mode = str(body.get("mode") or "auto")
        source_id = str(body.get("source_id") or "").strip()
        try:
            if mode == "list":
                res = await self.ark_update.discord_channels(token)
            else:
                res = await self.ark_update.discord_auto_channel(token, source_id)
            return web.json_response(res)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    # ---------------- 民间汉化补丁更新接口 ----------------

    def _hanhua_merge_draft(self, draft: Any) -> Dict[str, Any]:
        merged = dict(self.config.get("hanhua_update") or {})
        if isinstance(draft, dict) and draft:
            for k in ("enabled", "interval_sec", "log_url", "file_url", "group_ids"):
                if k in draft:
                    merged[k] = draft[k]
        return normalize_config({"hanhua_update": merged})["hanhua_update"]

    async def _handle_hanhua_update_check(self, request: web.Request) -> web.StreamResponse:
        """立即检测汉化补丁更新。请求体带 hanhua_update（面板未保存草稿）时只检测、不推送、不记基线。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        draft = body.get("hanhua_update")
        try:
            if isinstance(draft, dict) and draft:
                norm = self._hanhua_merge_draft(draft)
                result = await self.hanhua_update.check_once(cfg=norm, push=False, save_state=False)
                return web.json_response({"ok": True, "dry_run": True, "result": result,
                                          "state": self.build_state()})
            result = await self.hanhua_update.check_once(push=None, save_state=True)
            return web.json_response({"ok": bool(result.get("ok")), "result": result,
                                      "state": self.build_state()})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc), "state": self.build_state()}, status=502)

    async def _handle_hanhua_update_test_notify(self, request: web.Request) -> web.StreamResponse:
        """测试推送：把当前最新汉化补丁日志按正式格式发到指定群号（支持未保存草稿 hanhua_update.group_ids）。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        draft = body.get("hanhua_update")
        try:
            cfg = self._hanhua_merge_draft(draft) if isinstance(draft, dict) and draft else None
            result = await self.hanhua_update.send_latest_notice(cfg=cfg)
            return web.json_response({**result, "state": self.build_state()})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc), "state": self.build_state()}, status=502)

    # ---------------- 已有 QQ 机器人框架检测 ----------------

    async def scan_local_onebot(self) -> List[Dict[str, Any]]:
        """扫描本机常见端口上的 OneBot v11 WebSocket 服务端（已登录的 QQ 机器人框架），
        调用 get_login_info 识别其 QQ 号，供「使用已有 QQ 机器人」模式一键填入。"""
        session = self.session
        if session is None or session.closed:
            return []
        ports: List[int] = []
        token_by_port: Dict[int, str] = {}
        for b in self.config["onebot"].get("bindings") or []:
            if not isinstance(b, dict):
                continue
            try:
                sp = urllib.parse.urlsplit(str(b.get("ws_url") or ""))
            except ValueError:
                continue
            if (sp.hostname or "").lower() in ("127.0.0.1", "localhost", "::1") and sp.port:
                if sp.port not in ports:
                    ports.append(sp.port)
                tok = str(b.get("access_token") or "").strip()
                if tok:
                    token_by_port[sp.port] = tok
        for p in list(range(3000, 3011)) + list(range(5700, 5706)) + list(range(6700, 6706)):
            if p not in ports:
                ports.append(p)

        async def probe(port: int, token: str, ws_path: str = "/") -> Optional[Dict[str, Any]]:
            clean_path = ws_path if ws_path.startswith("/") else "/" + ws_path
            url = f"ws://127.0.0.1:{port}{'' if clean_path == '/' else clean_path}"
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            try:
                async with session.ws_connect(url, timeout=2.0, headers=headers) as ws:
                    await ws.send_json({"action": "get_login_info", "params": {}, "echo": "crosschat-scan"})
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        try:
                            msg = await ws.receive(timeout=max(0.1, deadline - time.monotonic()))
                        except asyncio.TimeoutError:
                            break
                        if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        try:
                            data = json.loads(msg.data)
                        except (ValueError, TypeError):
                            continue
                        if not isinstance(data, dict):
                            continue
                        if data.get("echo") != "crosschat-scan" and "status" not in data and "retcode" not in data:
                            continue
                        d = data.get("data") if isinstance(data.get("data"), dict) else {}
                        if data.get("status") == "ok" and d.get("user_id"):
                            return {"port": port, "url": url, "qq": str(d.get("user_id")),
                                    "nickname": str(d.get("nickname") or ""), "token_used": bool(token),
                                    "access_token": token if token else ""}
                        break
            except Exception:  # noqa: BLE001
                return None
            return None

        pairs: List[Tuple[int, str, str]] = []
        seen_pairs: set = set()

        def push_pair(port: int, tok: str, ws_path: str = "/") -> None:
            key = (int(port), tok, ws_path)
            if key not in seen_pairs:
                seen_pairs.add(key)
                pairs.append((int(port), tok, ws_path))

        # 先从本机 SnowLuma 配置文件直接读 ws-default 的端口和随机 Token（SnowLuma 默认 Token 非空，纯端口探测不到）
        sl_roots: List[Path] = []
        try:
            if self.snowluma.find_root() is not None:
                sl_roots.append(self.snowluma.find_root())
        except Exception:  # noqa: BLE001
            pass
        sl_roots.extend(discover_snowluma_roots())
        for rdir in sl_roots:
            for ep in read_snowluma_ws_endpoints(rdir):
                sp_port = int(ep.get("port") or 0)
                if sp_port > 0:
                    try:
                        ep_path = urllib.parse.urlsplit(str(ep.get("ws_url") or "")).path or "/"
                    except ValueError:
                        ep_path = "/"
                    push_pair(sp_port, str(ep.get("access_token") or ""), ep_path)

        for port in ports:
            tok = token_by_port.get(port, "")
            if tok:
                push_pair(port, tok)
            push_pair(port, "")
        results = await asyncio.gather(*(probe(p, t, wp) for p, t, wp in pairs))
        found: Dict[str, Dict[str, Any]] = {}
        for r in results:
            if not r:
                continue
            key = r["url"]
            if key not in found or (r.get("token_used") and not found[key].get("token_used")):
                found[key] = r
        return sorted(found.values(), key=lambda x: x["port"])

    async def _handle_onebot_scan(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            found = await self.scan_local_onebot()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc), "found": []}, status=500)
        return web.json_response({"ok": True, "found": found})

    # ---------------- 插件部署接口 ----------------

    async def _handle_plugin_deploy(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        root_in = _clean_path_text(str(body.get("root") or ""))
        # 面板输入框里的值直接带上来，不用先点底部「保存并应用」
        if root_in and root_in != str(self.config.get("servers_root") or ""):
            cfg = copy.deepcopy(self.config)
            cfg["servers_root"] = root_in
            try:
                await self.apply_config(cfg)
            except Exception as exc:  # noqa: BLE001
                log.exception("保存 servers_root 失败")
                return web.json_response({"ok": False, "error": f"保存服务器实例根目录失败：{exc}"}, status=500)
        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(None, self.plugin_deployer.deploy)
        except RuntimeError as exc:
            self.log_event("warn", f"插件部署失败：{exc}")
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            log.exception("插件部署出错")
            self.log_event("error", f"插件部署出错：{exc}")
            return web.json_response({"ok": False, "error": f"插件部署出错：{exc}"}, status=500)
        if result.get("root") and result.get("root") != str(self.config.get("servers_root") or ""):
            try:
                cfg = copy.deepcopy(self.config)
                cfg["servers_root"] = result["root"]
                await self.apply_config(cfg)
            except Exception:  # noqa: BLE001
                log.exception("同步自动找到的 servers_root 失败")
        ok_count = sum(1 for r in result.get("results") or [] if r.get("ok"))
        fail_count = sum(1 for r in result.get("results") or [] if not r.get("ok"))
        self.log_event("plugin" if result.get("ok") else "warn",
                       f"插件部署完成：成功 {ok_count} 个实例，失败 {fail_count} 个（目录 {result.get('root') or '-'}）")
        return web.json_response({"ok": bool(result.get("ok")), "result": result, "state": self.build_state()},
                                 status=200 if result.get("ok") else 400)

    async def _handle_plugin_discover(self, request: web.Request) -> web.StreamResponse:
        """自动寻找服务器实例根目录（扫描提示路径、ASM 开服器配置、地图日志路径，必要时浅扫磁盘）。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._read_json_body(request)
        hint = _clean_path_text(str(body.get("hint") or ""))
        loop = asyncio.get_running_loop()
        try:
            disc = await loop.run_in_executor(None, self.plugin_deployer.discover, hint)
        except Exception as exc:  # noqa: BLE001
            log.exception("自动寻找服务器路径出错")
            return web.json_response({"ok": False, "error": f"自动寻找路径出错：{exc}"}, status=500)
        best = str(disc.get("best") or "")
        if best:
            if best != str(self.config.get("servers_root") or ""):
                try:
                    cfg = copy.deepcopy(self.config)
                    cfg["servers_root"] = best
                    await self.apply_config(cfg)
                except Exception as exc:  # noqa: BLE001
                    log.exception("保存自动找到的 servers_root 失败")
                    return web.json_response({"ok": False, "error": f"保存实例根目录失败：{exc}"}, status=500)
            else:
                self.plugin_deployer._cache = None
            self.log_event("plugin", f"自动找到服务器实例根目录：{best}（{len(disc.get('instances') or [])} 个实例）")
            return web.json_response({
                "ok": True, "best": best, "roots": disc.get("roots") or [],
                "instances": disc.get("instances") or [], "hint": hint, "state": self.build_state(),
            })
        msg = ("没有自动找到服务器实例（需要存在 ShooterGame\\Binaries\\Win64 的文件夹，例如 D:\\asmdata\\Servers\\Server2）。"
               "请确认开服器已下载过服务端文件、本程序与服务器在同一台电脑上；也可以手动填写放各实例的文件夹。")
        self.log_event("warn", f"自动寻找服务器路径失败：{msg}")
        return web.json_response({"ok": False, "error": msg, "hint": hint, "best": "",
                                  "roots": [], "instances": [], "state": self.build_state()})

    async def _handle_plugin_upload(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            raw = await request.read()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": f"读取上传内容失败：{exc}"}, status=400)
        if len(raw) < 2048:
            return web.json_response({"ok": False, "error": "文件太小，不像是编译好的 CrossChat.dll"}, status=400)
        if len(raw) > 64 * 1024 * 1024:
            return web.json_response({"ok": False, "error": "文件超过 64MB，已拒绝"}, status=400)
        if raw[:2] != b"MZ":
            return web.json_response({
                "ok": False,
                "error": "这个文件不是 Windows 的 DLL（文件头应为 MZ）。请上传 VS2022 / GitHub Actions 编译出来的 CrossChat.dll",
            }, status=400)
        target = BASE_DIR / "CrossChat.dll"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".dll.tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, target)
        except OSError as exc:
            return web.json_response({"ok": False, "error": f"保存 DLL 失败：{exc}"}, status=500)
        self.config["plugin_deploy_use_external"] = True
        try:
            save_config(self.config_path, self.config)
        except Exception:  # noqa: BLE001
            log.exception("保存 plugin_deploy_use_external 失败")
        self.plugin_deployer._cache = None
        self.log_event("plugin", f"已上传 CrossChat.dll（{len(raw)} 字节）到 {target.name}，将优先使用上传的 DLL")
        return web.json_response({"ok": True, "path": str(target), "size": len(raw), "state": self.build_state()})

    async def _handle_plugin_use_builtin(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        self.config["plugin_deploy_use_external"] = False
        try:
            save_config(self.config_path, self.config)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": f"保存配置失败：{exc}"}, status=500)
        self.plugin_deployer._cache = None
        return web.json_response({"ok": True, "state": self.build_state(), "plugin": self.plugin_deployer.status(force=True)})

    async def _handle_plugin_refresh(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            state = self.plugin_deployer.status(force=True)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True, "plugin": state, "state": self.build_state()})

    async def _handle_shutdown(self, request: web.Request) -> web.StreamResponse:
        """面板上的「退出程序」：优雅停止中转、QQ 机器人与面板后退出进程。"""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ev = getattr(self, "stop_event", None)
        if ev is not None:
            asyncio.get_running_loop().call_later(0.35, ev.set)
        return web.json_response({"ok": True})


# ---------------------------------------------------------------------------
#  入口
# ---------------------------------------------------------------------------

def setup_logging(level: str) -> None:
    """日志同时输出到控制台（有）和 logs/crosschat.log（轮转保存，面板可查看/下载）。"""
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", datefmt="%m-%d %H:%M:%S")
    handlers: List[logging.Handler] = []
    # 无控制台窗口（windowed exe）时 sys.stderr 为 None，此时只写日志文件
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        handlers.append(sh)
    # 无论 exe 还是源码运行都写日志文件，方便把服务器上遇到的报错发回来排查
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=4 * 1024 * 1024, backupCount=4, encoding="utf-8", delay=True,
        )
        fh.setFormatter(fmt)
        handlers.append(fh)
    except OSError:
        pass
    if not handlers:
        handlers.append(logging.NullHandler())
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )
    # 未捕获的异常也写进日志（面板「运行日志」可直接看到）
    logger = logging.getLogger("crosschat")

    def _hook(exc_type: Any, exc: Any, tb: Any) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logger.error("未捕获的异常", exc_info=(exc_type, exc, tb))

    try:
        sys.excepthook = _hook
    except Exception:  # noqa: BLE001
        pass
    try:
        import threading

        def _thook(args: Any) -> None:
            if args.exc_type is SystemExit:
                return
            logger.error("线程未捕获的异常", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

        threading.excepthook = _thook  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


def _panel_url(host: str, port: int) -> str:
    shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    return f"http://{shown}:{int(port)}/"


def _open_browser_later(url: str, delay: float = 0.5) -> None:
    try:
        import threading
        import webbrowser

        def _go() -> None:
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                pass

        threading.Timer(delay, _go).start()
    except Exception:  # noqa: BLE001
        pass


def _message_box(title: str, text: str) -> None:
    """windowed exe 没有控制台，出错时弹系统对话框告知用户。"""
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


def _read_runtime() -> Dict[str, Any]:
    try:
        data = json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_runtime(url: str) -> None:
    try:
        RUNTIME_FILE.write_text(
            json.dumps({"pid": os.getpid(), "url": url, "started": int(time.time())}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def _remove_runtime() -> None:
    try:
        data = _read_runtime()
        if int(data.get("pid") or 0) in (0, os.getpid()):
            RUNTIME_FILE.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


def _probe_running_panel() -> Optional[str]:
    """若本程序已有一份在运行（runtime 文件里的面板地址能访问），返回该地址。"""
    rt = _read_runtime()
    url = str(rt.get("url") or "").strip()
    if not url.startswith("http"):
        return None
    try:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(url.rstrip("/") + "/api/state", headers={"User-Agent": "CrossChat"})
        try:
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as he:
            # 设置了访问密码时 /api/state 返回 401，也算活着
            return url if he.code == 401 else None
        if isinstance(data, dict) and "version" in data and "napcat" in data:
            return url
    except Exception:  # noqa: BLE001
        return None
    return None


async def run(args: argparse.Namespace) -> None:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    bridge = Bridge(config_path, cfg)

    if args.no_web:
        cfg["web"]["host"] = ""
    await bridge.start()

    stop = asyncio.Event()
    bridge.stop_event = stop  # 供面板「退出程序」接口触发

    def _loop_exception_handler(loop: asyncio.AbstractEventLoop, context: Dict[str, Any]) -> None:
        exc = context.get("exception")
        msg = str(context.get("message") or "")
        if isinstance(exc, asyncio.CancelledError):
            return
        if exc is not None:
            log.error("后台异步任务异常: %s (%r)", msg, exc, exc_info=(type(exc), exc, exc.__traceback__))
        else:
            log.error("后台异步任务异常: %s", msg)

    try:
        asyncio.get_running_loop().set_exception_handler(_loop_exception_handler)
    except Exception:  # noqa: BLE001
        pass

    runner: Optional[web.AppRunner] = None
    runtime_written = False
    try:
        if cfg["web"].get("host"):
            runner = web.AppRunner(bridge.make_web_app(), access_log=None)
            await runner.setup()
            host = str(cfg["web"]["host"])
            base_port = int(cfg["web"].get("port") or 8080)
            # exe 版若默认面板端口被别的程序占用，自动往后找空闲端口，避免用户看到报错不知所措
            attempts = 30 if FROZEN else 0
            bound_port: Optional[int] = None
            last_exc: Optional[OSError] = None
            for offset in range(attempts + 1):
                port = base_port + offset
                if port > 65535:
                    break
                try:
                    site = web.TCPSite(runner, host, port)
                    await site.start()
                    bound_port = port
                    break
                except OSError as exc:
                    last_exc = exc
                    if offset < attempts:
                        log.warning("面板端口 %s 无法使用（%s），自动改用下一个端口…", port, exc)
            if bound_port is None:
                if last_exc is not None:
                    raise last_exc
                raise RuntimeError("没有可用的面板端口")
            if bound_port != base_port:
                log.info("面板端口 %s 被占用，已自动改用 %s", base_port, bound_port)
            cfg["web"]["port"] = bound_port
            url = _panel_url(host, bound_port)
            log.info("Web 管理面板: %s", url)
            if FROZEN:
                _write_runtime(url)
                runtime_written = True
            if getattr(args, "open", False):
                _open_browser_later(url)
        log.info("CrossChat Bot v%s 已启动（配置: %s）", VERSION, config_path)

        def _ask_stop(*_a: Any) -> None:
            stop.set()

        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                asyncio.get_running_loop().add_signal_handler(sig, _ask_stop)
            except (NotImplementedError, RuntimeError):
                pass

        await stop.wait()
    finally:
        log.info("正在退出 CrossChat Bot ...")
        await bridge.close()
        if runner is not None:
            await runner.cleanup()
        if runtime_written:
            _remove_runtime()


def main() -> None:
    parser = argparse.ArgumentParser(description="更好的聊天互通 - ASA 跨服聊天 QQ 机器人")
    parser.add_argument("--config", default=str(BASE_DIR / "config.json"), help="配置文件路径（默认同目录 config.json）")
    parser.add_argument("--log-level", default="INFO", help="日志级别 DEBUG/INFO/WARNING")
    parser.add_argument("--no-web", action="store_true", help="不启动 Web 管理面板")
    parser.add_argument("--open", action="store_true", default=FROZEN, help="启动后自动用浏览器打开管理面板（start_bot.bat / exe 默认带上）")
    parser.add_argument("--no-open", dest="open", action="store_false", help="启动后不自动打开浏览器")
    parser.add_argument("--apply-update-plan", default="", help=argparse.SUPPRESS)
    parser.add_argument("--wake-hold", type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args()

    # 被 Windows 任务计划程序唤醒时：只保持系统清醒一小段时间让常驻实例跑完到点任务，然后退出
    if args.wake_hold > 0:
        os._exit(_run_wake_hold(args.wake_hold))

    # 一键更新独立更新器模式：只执行替换与重启后立即退出，绝不进入正常服务启动流程
    if args.apply_update_plan:
        try:
            code = _run_apply_update_plan(Path(args.apply_update_plan).resolve())
        except Exception as exc:  # noqa: BLE001
            log.error("更新器执行异常：%s", exc)
            code = 1
        os._exit(code)

    # 双击 exe 时：如果程序已经在后台运行，直接把面板再打开一次，不重复启动
    if FROZEN and not args.no_web:
        existing = _probe_running_panel()
        if existing:
            if args.open:
                _open_browser_later(existing, delay=0.1)
            return

    setup_logging(args.log_level)

    try:
        asyncio.run(run(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except SystemExit as exc:
        msg = exc.code if isinstance(exc.code, str) else ""
        if msg:
            log.error("程序退出：%s", msg)
        if FROZEN and msg:
            _message_box("CrossChat 无法启动", msg + f"\n\n日志：{BASE_DIR / 'logs' / 'crosschat.log'}")
    except Exception as exc:  # noqa: BLE001
        log.exception("程序运行出错")
        if FROZEN:
            _message_box("CrossChat 运行出错", f"{exc}\n\n日志文件：{BASE_DIR / 'logs' / 'crosschat.log'}")
        else:
            raise


if __name__ == "__main__":
    main()
