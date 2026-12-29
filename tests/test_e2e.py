#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrossChat 端到端测试（无需真实游戏 / QQ）：
  - 启动 mock OneBot v11 服务（WebSocket，接收 send_group_msg 动作、下发群消息事件）
  - 以子进程启动 bridge/bot.py（临时端口 + 临时配置 + 临时日志文件）
  - 用两个假插件连接 hub，验证：游戏→QQ、跨地图互通、QQ→游戏、日志事件解析、配置热更新
运行： python tests/test_e2e.py
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "bridge" / "bot.py"
sys.path.insert(0, str(ROOT / "bridge"))
# 测试期间不要真的去改本机 Windows 任务计划（唤醒任务由 test_wake_task_unit 用假 _run 单独验证）
os.environ["CROSSCHAT_DISABLE_WAKE_TASK"] = "1"

import bot as botmod  # noqa: E402


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
#  日志解析单元测试
# ---------------------------------------------------------------------------

def test_parse_log_line() -> None:
    P = botmod.parse_log_line

    ev = P("[2026.12.26-08.33.04:902][577]2026.12.26_08.33.04: yakumo_ran [UniqueNetId:000227021d71488295259e5526ba9366 Platform:None] joined this ARK!")
    assert ev == [{"kind": "join", "player": "yakumo_ran", "eos": "000227021d71488295259e5526ba9366"}], ev

    ev = P("[2026.12.26-09.00.27:598][928]2026.12.26_09.00.27: cawqn [UniqueNetId:00024513c3744563bddd1c456d2b4a62 Platform:None] left this ARK!")
    assert ev and ev[0]["kind"] == "leave" and ev[0]["player"] == "cawqn", ev

    # 驯服：RichColor 行不产生事件，纯文本汇总行产生一条
    rich = "[2026.12.26-08.40.51:653][608]2026.12.26_08.40.51: Tribe 2233, ID 1866348263: Day 61, 15:30:49: <RichColor Color=\"0, 1, 0, 1\">Bobette Tamed a Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino)!</>)"
    plain = "[2026.12.26-08.40.51:674][608]2026.12.26_08.40.51: Bobette of Tribe 2233 Tamed a Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino)!"
    assert P(rich) == [], P(rich)
    ev = P(plain)
    assert len(ev) == 1 and ev[0]["kind"] == "tame", ev
    assert ev[0]["player"] == "Bobette" and ev[0]["dino"] == "Juvenile X-Woolly Rhino" and ev[0]["level"] == "87", ev

    # 玩家被野生龙击杀（RichColor 部落日志 + 纯文本汇总）
    rich = "[2026.12.26-08.33.46:598][266]2026.12.26_08.33.46: Tribe 摸鱼联盟, ID 1557402072: Day 61, 14:02:09: <RichColor Color=\"1, 0, 0, 1\">Tribemember Avocado - Lvl 245 was killed by a Cerberax - Lvl 45!</>)"
    plain = "[2026.12.26-08.33.46:607][266]2026.12.26_08.33.46: Avocado - Lvl 245 (摸鱼联盟) was killed by a Cerberax - Lvl 45 ()!"
    ev_rich = P(rich)
    ev_plain = P(plain)
    assert len(ev_rich) == 1 and ev_rich[0]["kind"] == "player_death", ev_rich
    assert ev_rich[0]["player"] == "Avocado" and ev_rich[0]["killer"] == "Cerberax" and ev_rich[0]["level"] == "245", ev_rich
    assert len(ev_plain) == 1 and ev_plain[0]["kind"] == "player_death", ev_plain
    assert ev_plain[0]["player"] == "Avocado" and ev_plain[0]["tribe"] == "摸鱼联盟" and ev_plain[0]["killer_level"] == "45", ev_plain
    # 两条描述同一事件，去重键应一致
    assert ev_rich[0]["player"] == ev_plain[0]["player"] and ev_rich[0]["killer"] == ev_plain[0]["killer"]

    # 驯养恐龙被野生龙击杀：两个括号 (物种) (部落)
    ev = P("[2026.12.26-08.58.55:843][356]2026.12.26_08.58.55: Pteranodon - Lvl 284 (Pteranodon) (摸鱼联盟) was killed by a Raptor - Lvl 95 ()!")
    assert len(ev) == 1 and ev[0]["kind"] == "dino_killed", ev
    assert ev[0]["dino"] == "Pteranodon" and ev[0]["owner"] == "摸鱼联盟" and ev[0]["killer"] == "Raptor" and ev[0]["level"] == "284", ev
    assert ev[0]["killer_is_player"] is False and ev[0]["killer_tribe"] == "", ev

    # 部落恐龙被玩家击杀（带 -KillerSID / 等级-玩家ID）
    ev = P("[2026.12.26-08.41.28:806][310]2026.12.26_08.41.28: Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino) (2233) was killed by Bobette - Lvl 80-717240251 (2233)! [KillerSID: 717240251]")
    assert len(ev) == 1 and ev[0]["kind"] == "dino_killed", ev
    assert ev[0]["dino"] == "Juvenile X-Woolly Rhino" and ev[0]["owner"] == "2233" and ev[0]["killer"] == "Bobette" and ev[0]["killer_level"] == "80", ev
    assert ev[0]["killer_is_player"] is True and ev[0]["killer_tribe"] == "2233", ev

    # 真实日志：部落名是中文的驯服（RichColor 行忽略，纯文本汇总行解析出部落名）
    rich_cn = '[2026.12.26-17.05.17:902][220]2026.12.26_17.05.17: Tribe 无敌测试, ID 1363956339: Day 8509, 22:00:00: <RichColor Color="0, 1, 0, 1">Human Tamed a Karkinos - Lvl 7 (Karkinos)!</>)'
    plain_cn = "[2026.12.26-17.05.17:911][220]2026.12.26_17.05.17: Human of Tribe 无敌测试 Tamed a Karkinos - Lvl 7 (Karkinos)!"
    assert P(rich_cn) == [], P(rich_cn)
    ev = P(plain_cn)
    assert len(ev) == 1 and ev[0]["kind"] == "tame" and ev[0]["player"] == "Human", ev
    assert ev[0]["tribe"] == "无敌测试" and ev[0]["tribe_id"] == "无敌测试" and ev[0]["dino"] == "Karkinos" and ev[0]["level"] == "7", ev
    # 部落恐龙被同部落玩家击杀（自己人杀自己龙）
    ev = P("[2026.12.26-17.09.21:899][512]2026.12.26_17.09.21: Lightning Wyvern - Lvl 7 (Lightning Wyvern) (无敌测试) was killed by Human - Lvl 1-842543173 (无敌测试)! [KillerSID: 842543173]")
    assert len(ev) == 1 and ev[0]["killer"] == "Human" and ev[0]["killer_level"] == "1" and ev[0]["owner"] == "无敌测试", ev
    assert ev[0]["killer_is_player"] is True and ev[0]["killer_tribe"] == "无敌测试", ev
    # 自己骑着龙杀自己龙：击杀者带两个括号（物种 + 部落），解析不到、不产生事件（保持不提示）
    assert P("[2026.12.26-17.08.56:024][737]2026.12.26_17.08.56: Bulbdog - Lvl 7 (Bulbdog) (无敌测试) was killed by Lightning Wyvern - Lvl 7 (Lightning Wyvern) (无敌测试)! [KillerSID: 842543173]") == []

    # 冰冻
    ev = P("[2026.12.26-08.55.12:066][669]2026.12.26_08.55.12: Tribe 屠步, ID 1330333925: Day 61, 18:31:34: 屠步 froze Pyraxus - Lvl 280 (Pyraxus))")
    assert len(ev) == 1 and ev[0]["kind"] == "freeze", ev
    assert ev[0]["player"] == "屠步" and ev[0]["dino"] == "Pyraxus" and ev[0]["level"] == "280", ev

    # 无关行
    assert P("[2026.12.26-08.25.44:684][ 17]Attempted GC & Defrag: Start: 11.52 GB End: 11.46 GB 0.06 GB Free'd") == []
    assert P("[2026.12.26-08.40.51:653][608]2026.12.26_08.40.51: Tribe 2233, ID 1866348263: Day 61, 15:30:49: <RichColor Color=\"1, 0, 0, 1\">Your Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino) was killed by Bobette - Lvl 80-717240251 (2233)!</>)") == []

    # 模板渲染
    assert botmod.render_template("[[{map}]] {player}: {message}", map="龙域", player="小明", message="hi") == "[[龙域]] 小明: hi"
    assert botmod.render_template("x {unknown} y", map="m") == "x {unknown} y"

    # 绑定指令宽松识别：开头 / ! ！ 可有可无，前缀 bdqq / bd / 绑定 均可，中间空格与 :：=+ 可有可无
    pb = botmod.parse_bind_command
    for txt in ("/bdqq 123456789", "bdqq123456789", "bdqq 123456789", " /bdqq123456789 ",
                "/bd 123456789", "bd123456789", "绑定123456789", "绑定 123456789",
                "/绑定 123456789", "/绑定123456789", "！绑定+123456789", "bdqq:123456789"):
        assert pb(txt) == "123456789", txt
    for txt in ("/bdqq 解绑", "bdqq解绑", "绑定解绑", "/bd解绑"):
        assert pb(txt) == "解绑", txt
    # 参数写错 -> 返回空串（回用法），不广播；普通聊天不误判
    for txt in ("/bdqq", "/bdqq abc", "/绑定 123", "bdqq 是啥"):
        assert pb(txt) == "", txt
    for txt in ("普通聊天", "绑定是什么意思", "bd 是什么", "你好 bdqq 123456789", "123456789"):
        assert pb(txt) is None, txt
    print("[ok] parse_log_line / 模板渲染 / 绑定指令宽松识别 单元测试通过")


def test_dinosaur_names() -> None:
    names = botmod.DinosaurNames()
    assert len(names) >= 300, len(names)
    # 中文 / 英文 / 中英双语
    assert names.display("Cerberax") == "三相狱犬"
    assert names.display("Cerberax", "en") == "Cerberax"
    assert names.display("Cerberax", "both") == "三相狱犬(Cerberax)"
    assert names.display("Pyraxus", "zh") == "熔焰龙"
    assert names.display("Raptor", "zh") == "迅猛龙"
    assert names.display("Pteranodon", "zh") == "无齿翼龙"
    assert names.display("Qilin", "zh") == "麒麟"
    assert names.display("Khoron", "zh") == "晶毒双首龙"
    assert names.display("Rock Elemental", "zh") == "岩石巨人"
    # 幼年个体：日志写作 Juvenile/Baby Xxx，按物种名翻译
    assert names.display("Juvenile X-Woolly Rhino", "zh") == "X-披毛犀"
    assert names.display("Juvenile X-Woolly Rhino", "en") == "X-Woolly Rhino"
    assert names.display("Juvenile X-Woolly Rhino", "both") == "X-披毛犀(X-Woolly Rhino)"
    assert names.display("Baby Rex", "zh") == "霸王龙"
    # 其它变体前缀
    assert names.display("Aberrant Raptor", "zh") == "畸变迅猛龙"
    assert names.display("Aberrant Raptor", "both") == "畸变迅猛龙(Aberrant Raptor)"
    assert names.display("Tek Raptor", "zh") == "泰克迅猛龙"
    assert names.display("Skeletal Raptor", "zh") == "骨架迅猛龙"
    assert names.display("Cat Ghost", "zh") == "幽灵猫"
    assert names.display("Ferox (Large)", "zh") == "猿狐（大型）"
    # 活动变体（extras 人工补充）与 Alpha 前缀
    assert names.display("Gacha Claus", "zh") == "圣诞嘎查"
    assert names.display("Gacha Claus", "both") == "圣诞嘎查(Gacha Claus)"
    assert names.display("Raptor Claus", "zh") == "圣诞迅猛龙"
    assert names.display("Alpha Raptor", "zh") == "精英迅猛龙"
    assert names.display("Alpha Raptor", "en") == "Alpha Raptor"
    # v1.8.3 新收录的龙国石军团 / 星耀与龙国新 Boss 中文名（击杀播报 killer 翻译）
    assert names.display("Stone Husk", "zh") == "石壳守卫"
    assert names.display("Stone Juggernaut", "zh") == "巨石魔像"
    assert names.display("Stone Sentinel", "zh") == "石像哨兵"
    assert names.display("Natrix", "zh") == "蛇发女妖"
    assert names.display("Natrix the Devious", "zh") == "蛇发女妖"
    assert names.display("Thodes", "zh") == "独眼巨人"
    assert names.display("Thodes the Widowmaker", "zh") == "独眼巨人"
    assert names.display("Hydraskos the Unbroken", "zh") == "海德拉科斯"
    assert names.display("Abyssalus", "zh") == "北海巨妖"
    assert names.display("Shallocis", "zh") == "苍穹之上·克拉肯"
    assert names.display("Minotarchos", "zh") == "米诺塔科斯"
    assert names.display("Colossus", "zh") == "巨像"
    assert names.display("Kroaratos", "zh") == "克罗拉托斯"
    assert names.display("Skeleton Warden", "zh") == "骷髅守卫长"
    assert names.display("Skeleton Snarer", "zh") == "骷髅擒拿手"
    assert names.display("Skeleton Piercer", "zh") == "骷髅弩手"
    assert names.display("Alpha Zuffin", "zh") == "精英棘弹龙"
    # Aimer 非官方收录怪物名（可能为玩家/宠物自定义名），必须保留原文不乱翻
    assert names.display("Aimer", "zh") == "Aimer"
    assert names.display("Aimer - Lvl 101", "zh") == "Aimer - Lvl 101"
    # 精灵龙四季变体：游戏日志里写作 "Summer Drakeling / AUTUMN DRAKELING" 这类「季节 + Drakeling」，
    # 与对照表里的 "Drakeling (Summer)" 写法不同，统一按中文季节名翻译（大小写不敏感）
    assert names.display("Spring Drakeling", "zh") == "春之精灵龙"
    assert names.display("Summer Drakeling", "zh") == "夏之精灵龙"
    assert names.display("AUTUMN DRAKELING", "zh") == "秋之精灵龙"
    assert names.display("Winter Drakeling", "zh") == "冬之精灵龙"
    assert names.display("Summer Drakeling", "en") == "Summer Drakeling"
    assert names.display("Summer Drakeling", "both") == "夏之精灵龙(Summer Drakeling)"
    assert names.display("Drakeling (Summer)", "zh") == "夏之精灵龙"
    # BOSS 首领（ark.run BOSS 图鉴 21 个）及难度后缀/前缀汉化
    assert len(names.boss_cn) == 21, len(names.boss_cn)
    assert names.display("Megapithecus", "zh") == "银背金刚"
    assert names.display("Megapithecus (Alpha)", "zh") == "银背金刚(困难)"
    assert names.display("Megapithecus (Alpha)", "en") == "Megapithecus (Alpha)"
    assert names.display("Megapithecus (beta)", "zh") == "银背金刚(中等)"
    assert names.display("megapithecus (GAMMA)", "zh") == "银背金刚(简单)"
    assert names.display("Alpha Megapithecus", "zh") == "银背金刚(困难)"
    assert names.display("Beta Megapithecus", "zh") == "银背金刚(中等)"
    assert names.display("Gamma Megapithecus", "zh") == "银背金刚(简单)"
    assert names.display("Dragon (Alpha)", "zh") == "喷火龙(困难)"
    assert names.display("Broodmother Lysrix (Alpha)", "zh") == "育母蜘蛛(困难)"
    assert names.display("Moeder, Master of the Ocean (Beta)", "zh") == "海洋之主·莫德尔(中等)"
    assert names.display("Grendel (Alpha)", "zh") == "大盗龙王·格伦德尔(困难)"
    assert names.display("Nunatak (Gamma)", "zh") == "冰峰飞龙(简单)"
    assert names.display("Ice Titan", "zh") == "冰原泰坦"
    assert names.display("Rockwell", "zh") == "罗克韦尔"
    assert names.display("Shallocis the Void Above", "zh") == "上界北海巨妖"
    assert names.display("King Titan", "zh") == "君王泰坦"
    # 普通龙的 Alpha 前缀仍是「精英」，不被 BOSS 规则抢走
    assert names.display("Alpha Raptor", "zh") == "精英迅猛龙"
    # 截图同款日志行：玩家与自家龙被 Megapithecus (Alpha) 击杀，killer 字段完整解析并汉化
    evs = botmod.parse_log_line(
        "[2026.12.29-14.23.00:000][  1]LogShooterGame: 2026.12.29_14.23.00: Aimer - Lvl 258 (333方舟pve) was killed by a Megapithecus (Alpha) - Lvl 1 ()!"
    )
    assert evs and evs[0]["kind"] == "player_death" and evs[0]["killer"] == "Megapithecus (Alpha)", evs
    assert names.display(evs[0]["killer"], "zh") == "银背金刚(困难)"
    evs2 = botmod.parse_log_line(
        "[2026.12.29-14.23.10:000][  1]LogShooterGame: 2026.12.29_14.23.10: 高棘背龙 - Lvl 237 (高棘背龙) (Tribe of Aimer) was killed by a Megapithecus (Alpha) - Lvl 1 ()!"
    )
    assert evs2 and evs2[0]["kind"] == "dino_killed" and evs2[0]["killer"] == "Megapithecus (Alpha)", evs2
    assert names.display(evs2[0]["killer"], "zh") == "银背金刚(困难)"
    # 未收录的名字（玩家名 / 部落名 / 未知生物）原样返回
    assert names.display("Bobette", "zh") == "Bobette"
    assert names.display("Bobette", "both") == "Bobette"
    assert names.display("Aberrant Unknownosaur", "zh") == "Aberrant Unknownosaur"
    assert names.display("", "zh") == ""
    # 配置规范化
    assert botmod.normalize_config({"features": {"dinosaur_language": "EN"}})["features"]["dinosaur_language"] == "en"
    assert botmod.normalize_config({"features": {"dinosaur_language": "bad"}})["features"]["dinosaur_language"] == "zh"
    assert botmod.normalize_config({})["features"]["dinosaur_language"] == "zh"
    print("[ok] 生物中英文名称对照单元测试通过")


def test_napcat_helpers() -> None:
    """NapCat 一键安装用到的纯本地逻辑：选包、选源、OneBot 配置写入、解压安全、二维码识别。"""
    import shutil
    import zipfile

    tmp = Path(tempfile.mkdtemp(prefix="crosschat_napcat_unit_"))
    try:
        # 1) 资产挑选：只认 NapCat.Shell.zip（不会选要自动下载 QQ 的 OneKey 或其它包）
        pick = botmod.NapCatManager._pick_asset
        assets = [
            {"name": "napcat-docker-v4.18.42-amd64.tar", "size": 1, "url": "u1"},
            {"name": "NapCat.Shell.Windows.Node.zip", "size": 118000000, "url": "u3"},
            {"name": "NapCat.Framework.zip", "size": 35000000, "url": "u4"},
            {"name": "NapCat.Shell.Windows.OneKey.zip", "size": 950000, "url": "u5"},
        ]
        assert pick(assets) is None
        assets.append({"name": "NapCat.Shell.zip", "size": 35967555, "url": "u2"})
        got = pick(assets)
        assert got and got["name"] == "NapCat.Shell.zip" and got["kind"] == "shell" and got["prio"] == 0, got
        assert pick([{"name": "foo.tar", "size": 1, "url": "x"}]) is None

        # 2) 来源排序与指定来源
        cfg_path = tmp / "config.json"
        cfg = botmod.normalize_config({"napcat": {"install_dir": str(tmp / "np")}, "onebot": {"ws_url": "ws://127.0.0.1:3001", "access_token": "tk1"}})
        assert cfg["napcat"]["source"] == "auto" and cfg["napcat"]["mirrors"], cfg["napcat"]
        # 允许在 config.json 里填 GitHub 链接或 owner/repo，统一成 owner/repo
        assert botmod.normalize_config({"napcat": {"source": "https://github.com/Foo/Bar/"}})["napcat"]["source"] == "Foo/Bar"
        assert botmod.normalize_config({"napcat": {"source": "Foo/Bar.git"}})["napcat"]["source"] == "Foo/Bar"
        assert botmod.normalize_config({"napcat": {"source": "api.github.com/repos/Foo/Bar"}})["napcat"]["source"] == "Foo/Bar"
        assert botmod.normalize_config({"napcat": {"source": "garbage"}})["napcat"]["source"] == "auto"
        bridge = botmod.Bridge(cfg_path, cfg)
        mgr = bridge.napcat
        shell_assets = [
            {"name": "NapCat.Shell.zip", "size": 2, "url": "us"},
            {"name": "NapCat.Framework.zip", "size": 3, "url": "uf"},
        ]
        mgr.sources = [
            {"repo": "A/HasShell", "index": 0, "ok": True, "tag": "v1", "error": "", "assets": shell_assets,
             "asset": {"name": "NapCat.Shell.zip", "size": 2, "url": "ua", "kind": "shell", "prio": 0}},
            {"repo": "B/OneKeyOnly", "index": 1, "ok": False, "tag": "", "error": "没有可用的安装包（Release 可能已被清空）", "asset": None},
            {"repo": "C/Dead", "index": 2, "ok": False, "tag": "", "error": "404", "asset": None},
        ]
        cands = mgr.candidates()
        assert [c["repo"] for c in cands] == ["A/HasShell"], cands
        assert cands[0]["shell_asset"]["name"] == "NapCat.Shell.zip" and cands[0]["kind"] == "shell", cands[0]
        bridge.config["napcat"]["source"] = "A/HasShell"
        assert [c["repo"] for c in mgr.candidates()] == ["A/HasShell"]
        bridge.config["napcat"]["source"] = "C/Dead"
        assert mgr.candidates() == []
        bridge.config["napcat"]["source"] = "auto"
        views = mgr.sources_view()
        assert views[0]["repo"] == "A/HasShell" and views[2]["ok"] is False and views[2]["error"] == "404"
        # 没有任何安装时状态为 idle
        st = mgr.status()
        assert st["phase"] == "idle" and st["installed"] is False and st["connected"] is False, st

        # 3) 目录探测 + OneBot 配置自动写入
        shell = tmp / "np" / "NapCat.Test.Shell"
        shell.mkdir(parents=True)
        (shell / "napcat.bat").write_text("@echo off\r\n", encoding="utf-8")
        cfg_dir = shell / "versions" / "9.9.9-1000" / "resources" / "app" / "napcat" / "config"
        cfg_dir.mkdir(parents=True)
        # 已有账号配置：其它配置（含别的端口的别的机器人）原样保留，只追加/更新我们的 WebSocket 服务器
        existing = {
            "network": {
                "httpServers": [{"enable": True, "name": "HTTP", "host": "127.0.0.1", "port": 3000}],
                "websocketServers": [{"enable": True, "name": "OtherBot", "host": "127.0.0.1", "port": 3002, "token": "other"}],
                "websocketClients": [{"enable": True, "name": "keep", "url": "ws://x"}],
            },
            "musicSignUrl": "keep-me",
        }
        (cfg_dir / "onebot11_123456.json").write_text(json.dumps(existing), encoding="utf-8")
        assert mgr.find_shell_dir() == shell, mgr.find_shell_dir()
        ensured = mgr.ensure_onebot_config()
        assert ensured >= 2, ensured  # onebot11.json（新建模板）+ 已有 onebot11_123456.json
        tpl = json.loads((cfg_dir / "onebot11.json").read_text(encoding="utf-8"))
        ws = tpl["network"]["websocketServers"]
        assert len(ws) == 1 and ws[0]["port"] == 3001 and ws[0]["token"] == "tk1" and ws[0]["enable"] is True, ws
        assert ws[0]["messagePostFormat"] == "array" and ws[0]["host"] == "127.0.0.1" and ws[0]["name"] == "CrossChat"
        patched = json.loads((cfg_dir / "onebot11_123456.json").read_text(encoding="utf-8"))
        pws = patched["network"]["websocketServers"]
        assert len(pws) == 2 and pws[0]["name"] == "OtherBot" and pws[0]["port"] == 3002 and pws[0]["token"] == "other", pws
        assert pws[1]["name"] == "CrossChat" and pws[1]["port"] == 3001 and pws[1]["token"] == "tk1" and pws[1]["enable"] is True, pws
        assert patched["network"]["httpServers"][0]["port"] == 3000 and patched["musicSignUrl"] == "keep-me"
        assert patched["network"]["websocketClients"][0]["name"] == "keep"
        assert (cfg_dir / "onebot11_123456.json.crosschat.bak").exists()
        # 端口跟随面板 onebot.ws_url：按名字原地更新，不会越加越多
        bridge.config["onebot"]["ws_url"] = "ws://127.0.0.1:4455"
        bridge.config["onebot"]["access_token"] = "tk2"
        mgr.ensure_onebot_config()
        again = json.loads((cfg_dir / "onebot11_123456.json").read_text(encoding="utf-8"))
        aws = again["network"]["websocketServers"]
        assert len(aws) == 2 and aws[0]["name"] == "OtherBot" and aws[0]["port"] == 3002, aws
        assert aws[1]["name"] == "CrossChat" and aws[1]["port"] == 4455 and aws[1]["token"] == "tk2", aws
        # 默认模板里已存在同端口的 WebSocket 服务器时：复用它而不是再加一条
        (cfg_dir / "onebot11.json").write_text(json.dumps({
            "network": {"websocketServers": [{"enable": False, "name": "WebSocket", "host": "127.0.0.1", "port": 4455, "token": ""}]}
        }), encoding="utf-8")
        mgr.ensure_onebot_config()
        reused = json.loads((cfg_dir / "onebot11.json").read_text(encoding="utf-8"))["network"]["websocketServers"]
        assert len(reused) == 1 and reused[0]["enable"] is True and reused[0]["token"] == "tk2" and reused[0]["port"] == 4455, reused

        # 4) 电脑版 QQ 检测：支持在面板/配置里手动指定 QQ.exe 路径（程序不会下载 QQ）
        fake_qq = tmp / "Tencent" / "QQNT" / "QQ.exe"
        fake_qq.parent.mkdir(parents=True, exist_ok=True)
        fake_qq.write_bytes(b"MZ")
        bridge.config["napcat"]["qq_path"] = str(fake_qq)
        assert mgr.find_qq() == fake_qq
        bridge.config["napcat"]["qq_path"] = str(tmp / "nope" / "QQ.exe")
        assert mgr.find_qq() is None
        bridge.config["napcat"]["qq_path"] = ""
        qq_auto = mgr.find_qq()
        assert qq_auto is None or (qq_auto.name.lower() == "qq.exe" and qq_auto.is_file()), qq_auto

        # 5) 解压与 zip-slip 防护
        zpath = tmp / "ok.zip"
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("bootmain/napcat.bat", "@echo off\r\n")
            z.writestr("NapCatInstaller.exe", "x")
        out = tmp / "unzip_ok"
        botmod.NapCatManager._extract_zip(zpath, out)
        assert (out / "bootmain" / "napcat.bat").exists() and (out / "NapCatInstaller.exe").exists()
        bad = tmp / "bad.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("../evil.txt", "x")
        try:
            botmod.NapCatManager._extract_zip(bad, tmp / "unzip_bad")
        except RuntimeError as exc:
            assert "非法路径" in str(exc)
        else:
            raise AssertionError("zip-slip 未被拦截")
        assert not (tmp / "evil.txt").exists()

        # 6) 二维码识别（最近生成的 cache/*.png）
        qr = shell / "cache" / "qrcode.png"
        qr.parent.mkdir(parents=True)
        qr.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 400)
        data_url = mgr._qrcode_data_url(shell)
        assert data_url.startswith("data:image/png;base64,") and len(data_url) > 100, data_url[:40]
        assert mgr._qrcode_data_url(None) == ""

        # 7) 从 NapCat 日志中识别 WebUI 地址（含 token）
        (tmp / "np" / "logs").mkdir(parents=True)
        (tmp / "np" / "logs" / "napcat.log").write_text(
            "[info] \x1b[32m[NapCat] [WebUi] WebUi User Panel Url: http://127.0.0.1:6099/webui?token=abc123\x1b[0m\n",
            encoding="utf-8",
        )
        mgr._last_log_scan = 0.0
        mgr._scan_log()
        assert mgr._resolve_webui_url() == "http://127.0.0.1:6099/webui?token=abc123", mgr._resolve_webui_url()
        # NapCat 日志给出的是 http://[::]:6099/...，要换成浏览器能访问的 127.0.0.1
        (tmp / "np" / "logs" / "napcat.log").write_text(
            "[info] [NapCat] [WebUi] WebUi User Panel Url: http://[::]:6099/webui?token=xyz789\n"
            "[error] 当前账号(2935151775)已登录,无法重复登录\n",
            encoding="utf-8",
        )
        mgr._last_log_scan = 0.0
        mgr._webui_url = ""
        mgr._scan_log()
        assert mgr._resolve_webui_url() == "http://127.0.0.1:6099/webui?token=xyz789", mgr._resolve_webui_url()
        assert "2935151775" in mgr._login_error and mgr._login_error, mgr._login_error
        assert "无法重复登录" in mgr._login_error or "另一个" in mgr._login_error, mgr._login_error
        # 之后日志出现登录成功 -> 清掉错误
        with open(tmp / "np" / "logs" / "napcat.log", "a", encoding="utf-8") as f:
            f.write("[NapCat] Worker进程已登录成功，切换到正常重试策略\n")
        mgr._last_log_scan = 0.0
        mgr._scan_log()
        assert mgr._login_error == "" and mgr._login_ok is True, (mgr._login_error, mgr._login_ok)
        assert botmod.NapCatManager._normalize_webui_url("http://0.0.0.0:6099/webui?token=a") == "http://127.0.0.1:6099/webui?token=a"
        assert botmod.NapCatManager._normalize_webui_url("http://127.0.0.1:6099/webui?token=a") == "http://127.0.0.1:6099/webui?token=a"
        assert any("WebUi User Panel Url" in ln for ln in mgr._tail_lines(tmp / "np" / "logs" / "napcat.log", 3))
        # 状态：机器人程序已就绪但电脑上还没有 QQ → need_qq；指定好 QQ 路径后 → installed
        bridge.config["napcat"]["qq_path"] = str(tmp / "nope" / "QQ.exe")
        st = mgr.status()
        assert st["installed"] is True and st["qq_installed"] is False and st["phase"] == "need_qq", st
        assert "安装" in st["message"] and "QQ" in st["message"], st["message"]
        bridge.config["napcat"]["qq_path"] = str(fake_qq)
        st = mgr.status()
        assert st["installed"] is True and st["qq_installed"] is True and st["qq_path"] == str(fake_qq), st
        assert st["phase"] == "installed", st
        # 8) 随程序附带的离线框架包：自动识别 + 直接解压安装（不联网）
        bdir = tmp / "np_bundle"
        bframes = bdir / "frameworks"
        bframes.mkdir(parents=True)
        bzip = bframes / "NapCat.Shell.zip"
        with zipfile.ZipFile(bzip, "w", zipfile.ZIP_STORED) as z:
            z.writestr("bootmain/napcat.bat", "@echo off\r\n" + ("rem " + "x" * 60 + "\r\n") * 22000)
            z.writestr("NapCatWinBootMain.exe", "MZ")
        assert bzip.stat().st_size > 1024 * 1024, bzip.stat().st_size
        bridge.config["napcat"]["install_dir"] = str(bdir)
        assert mgr.bundled_zip() == bzip, mgr.bundled_zip()
        installed_shell = asyncio.run(mgr._install_bundled(bzip))
        assert installed_shell.is_dir() and (installed_shell / "bootmain" / "napcat.bat").exists(), installed_shell
        assert (bdir / "downloads" / "NapCat.Shell.zip").is_file()
        st = mgr.status()
        assert st["bundled"] is True and st["bundled_name"] == "NapCat.Shell.zip", st
        # 没有离线包时 bundled 为 False
        bridge.config["napcat"]["install_dir"] = str(tmp / "np_empty")
        assert mgr.bundled_zip() is None and mgr.status()["bundled"] is False
        bridge.config["napcat"]["install_dir"] = str(tmp / "np")
        # 接入方式：existing=使用已有 QQ 机器人框架（不启动自带 NapCat、不扫码）
        bridge.config["napcat"]["mode"] = "existing"
        st = mgr.status()
        assert st["phase"] == "external" and st["mode"] == "existing" and st["connected"] is False, st
        bridge.config["napcat"]["mode"] = "builtin"
        assert mgr.status()["phase"] != "external"

        # 9) 快速登录（免扫码）：记住登录过的 QQ，下次启动 NapCat 自动带 -q 参数快速登录
        assert botmod.normalize_config({"napcat": {"quick_login_qq": " 123456789 "}})["napcat"]["quick_login_qq"] == "123456789"
        assert botmod.normalize_config({"napcat": {"quick_login_qq": "abc"}})["napcat"]["quick_login_qq"] == ""
        assert botmod.normalize_config({"napcat": {"quick_login_qq": "0123456"}})["napcat"]["quick_login_qq"] == ""
        # 没有配置记录时，从 NapCat 的 onebot11_<QQ>.json 推断（现有 onebot11_123456.json）
        assert mgr._session_qq_from_files(shell) == "123456", mgr._session_qq_from_files(shell)
        assert mgr.quick_login_qq() == "" and mgr.effective_quick_login_qq(shell) == "123456"
        mgr.remember_login_qq("123456789")
        assert mgr.quick_login_qq() == "123456789"
        assert json.loads(cfg_path.read_text(encoding="utf-8"))["napcat"]["quick_login_qq"] == "123456789"
        assert mgr.status()["quick_login_qq"] == "123456789"
        # 日志里「快速登录失败」不算致命错误（NapCat 会自动回退二维码登录），要显示为可扫码状态
        (tmp / "np" / "logs" / "napcat.log").write_text(
            "[NapCat] 正在快速登录 123456789\n[error] 快速登录失败，错误码: -100\n", encoding="utf-8")
        mgr._last_log_scan = 0.0
        mgr._scan_log()
        assert mgr._quick_login_failed is True and mgr._login_error == "" and mgr._login_ok is False, (
            mgr._quick_login_failed, mgr._login_error, mgr._login_ok)
        with open(tmp / "np" / "logs" / "napcat.log", "a", encoding="utf-8") as f:
            f.write("[NapCat] Worker进程已登录成功\n")
        mgr._last_log_scan = 0.0
        mgr._scan_log()
        assert mgr._quick_login_failed is False and mgr._login_ok is True
        # 启动 NapCat 时命令行要带「-q <记住的QQ>」让 NapCat 免扫码快速登录（兼容两种启动器参数处理）
        (shell / "NapCatWinBootMain.exe").write_bytes(b"MZ")
        (shell / "NapCatWinBootHook.dll").write_bytes(b"MZ")
        bridge.config["napcat"]["qq_path"] = str(fake_qq)
        captured = {}
        class _FakeProc:
            def poll(self): return None
        def _fake_popen(cmd, **kw):
            captured["cmd"] = list(cmd)
            captured["env"] = dict(kw.get("env") or {})
            return _FakeProc()
        _orig_popen = botmod.subprocess.Popen
        botmod.subprocess.Popen = _fake_popen
        try:
            mgr._start_napcat(shell)
        finally:
            botmod.subprocess.Popen = _orig_popen
            mgr._proc = None
        assert captured["cmd"][1] == str(fake_qq) and captured["cmd"][2].endswith("NapCatWinBootHook.dll"), captured["cmd"]
        assert captured["cmd"][-2:] == ["-q", "123456789"], captured["cmd"]
        assert captured["env"].get("NAPCAT_QUICK_ACCOUNT") == "123456789", captured["env"]
        dotenv_text = (shell / "config" / ".env").read_text(encoding="utf-8")
        assert "NAPCAT_QUICK_ACCOUNT=123456789" in dotenv_text, dotenv_text

        # 9b) 密码回退 MD5：配置校验、.env 与 webui.json 同步（修复 NapCat t1(false) 重启丢 -q 参数的问题）
        assert botmod.normalize_config({"napcat": {"quick_password_md5": "ABCDEF0123456789ABCDEF0123456789"}})["napcat"]["quick_password_md5"] == "abcdef0123456789abcdef0123456789"
        import hashlib as _hl
        assert botmod.normalize_config({"napcat": {"quick_password_md5": "not-md5"}})["napcat"]["quick_password_md5"] == _hl.md5(b"not-md5").hexdigest()
        assert botmod.normalize_config({"napcat": {"quick_password_md5": "   "}})["napcat"]["quick_password_md5"] == ""
        bridge.config["napcat"]["quick_password_md5"] = "d41d8cd98f00b204e9800998ecf8427e"
        (shell / "config" / "webui.json").write_text(json.dumps({"token": "tk", "port": 6099}), encoding="utf-8")
        (shell / "config" / ".env").write_text("SOME_OTHER=1\nNAPCAT_QUICK_ACCOUNT=999\n", encoding="utf-8")
        assert mgr.sync_auto_login_config(shell) is True
        env_txt = (shell / "config" / ".env").read_text(encoding="utf-8")
        assert "SOME_OTHER=1" in env_txt and "NAPCAT_QUICK_ACCOUNT=123456789" in env_txt and "NAPCAT_QUICK_ACCOUNT=999" not in env_txt, env_txt
        assert "NAPCAT_QUICK_PASSWORD_MD5=d41d8cd98f00b204e9800998ecf8427e" in env_txt, env_txt
        assert json.loads((shell / "config" / "webui.json").read_text(encoding="utf-8"))["autoLoginAccount"] == "123456789"
        bridge.config["napcat"]["quick_password_md5"] = ""

        # 10) 退出/更新 exe 时默认保持 QQ 机器人运行（下次打开自动连回，不用重新扫码/登录）
        assert botmod.DEFAULT_CONFIG["napcat"]["keep_alive_on_exit"] is True
        assert botmod.normalize_config({})["napcat"]["keep_alive_on_exit"] is True
        assert botmod.normalize_config({"napcat": {"keep_alive_on_exit": False}})["napcat"]["keep_alive_on_exit"] is False
        class _AliveProc:
            def poll(self): return None
        alive = _AliveProc()
        mgr._proc = alive
        asyncio.run(mgr.close())
        assert mgr._proc is alive and alive.poll() is None, "退出时不应关闭 QQ 机器人"
        mgr._proc = None

        # 11) 日志里先有登录成功、之后又打印了登录二维码 => 当前其实在等扫码，不能当成已登录
        mgr._login_ok = False
        mgr._quick_login_failed = False
        mgr._login_error = ""
        mgr._scan_login_state("[NapCat] Worker进程已登录成功\n[NapCat] 二维码解码URL: https://txz.qq.com/abc\n")
        assert mgr._login_ok is False and mgr._login_error == "", (mgr._login_ok, mgr._login_error)
        assert mgr._awaiting_qr is True, "打印二维码应标记为等待扫码"
        mgr._scan_login_state("[NapCat] 二维码已保存到 .../cache/qrcode.png\n[NapCat] 已通知主进程登录成功\n")
        assert mgr._login_ok is True and mgr._awaiting_qr is False, (mgr._login_ok, mgr._awaiting_qr)
        # 快速登录失败（登录态过期/桌面QQ占号）之后 NapCat 打印二维码：应同时标记 quick_login_failed + awaiting_qr
        mgr._scan_login_state("[NapCat] 正在快速登录 2935151775\n[error] 快速登录失败，错误码: -100\n"
                              "[NapCat] 二维码解码URL: https://txz.qq.com/xyz\n")
        assert mgr._login_ok is False and mgr._quick_login_failed is True and mgr._awaiting_qr is True, (
            mgr._login_ok, mgr._quick_login_failed, mgr._awaiting_qr, mgr._login_error)
        assert mgr._login_error == ""

        # 12) 退出时保留下来的机器人：新开的 CrossChat 也能通过 pid 文件「停止 QQ 机器人」
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            mgr.pid_file().parent.mkdir(parents=True, exist_ok=True)
            mgr.pid_file().write_text(str(sleeper.pid), encoding="utf-8")
            assert mgr._read_pid() == sleeper.pid and mgr._pid_alive(sleeper.pid) is True
            mgr._proc = None
            ok, msg = mgr.stop()
            assert ok is True and "已停止" in msg, (ok, msg)
            sleeper.wait(timeout=10)
            assert not mgr.pid_file().exists(), "停止后应清理 pid 文件"
        finally:
            if sleeper.poll() is None:
                sleeper.kill()
        # 12b) 孤儿残留进程（句柄和 pid 文件都丢失）+ 端口仍被占用（如 SnowLuma）：stop 也应成功清理且不误报失败
        orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        orig_find_left = mgr._find_leftover_napcat_pids
        orig_port_open = mgr._port_open
        try:
            mgr.pid_file().unlink(missing_ok=True)
            mgr._proc = None
            mgr._login_error = "serverErrorCode:168"
            mgr._login_ok = False
            mgr._find_leftover_napcat_pids = lambda: [orphan.pid]
            mgr._port_open = lambda port, timeout=0.5: True
            ok, msg = mgr.stop()
            assert ok is True and "已停止" in msg, (ok, msg)
            orphan.wait(timeout=10)
            assert mgr.state["error"] == "" and mgr._login_error == "" and mgr._want_running() is False
            # 只剩外部框架占用端口、没有自带 NapCat 进程时，stop 同样返回成功
            ok2, msg2 = mgr.stop()
            assert ok2 is True and "SnowLuma" in msg2, (ok2, msg2)
        finally:
            mgr._find_leftover_napcat_pids = orig_find_left
            mgr._port_open = orig_port_open
            if orphan.poll() is None:
                orphan.kill()
        # 13) 挂机掉线自动恢复（watchdog）：默认开、可关；进程退出/被踢下线时自动重启并快速登录
        assert botmod.DEFAULT_CONFIG["napcat"]["auto_recover"] is True
        assert botmod.normalize_config({"napcat": {"auto_recover": False}})["napcat"]["auto_recover"] is False
        assert mgr._want_running() is False and mgr._watch_tick() == "", "未在运行时不该自动拉起"
        # 用户点过启动（有 keep_running 标记），但进程已退出 => 判定需要自动重启
        mgr._set_want_running(True)
        mgr._reset_recover_state()
        assert mgr._watch_tick() == "process_dead", mgr._watch_tick()
        # 被踢下线日志识别：登录成功后出现 [KickedOffLine] 记为掉线原因；再次登录成功会清空
        mgr._scan_login_state("[NapCat] Worker进程已登录成功\n[NapCat] [KickedOffLine] [下线通知] 你的账号在另一台设备登录\n")
        assert "被踢下线" in mgr._offline_reason and "另一台设备登录" in mgr._offline_reason, mgr._offline_reason
        mgr._scan_login_state("[NapCat] Worker进程已登录成功\n")
        assert mgr._offline_reason == "", mgr._offline_reason
        # 进程还在但 OneBot 断开，日志有被踢原因：超过 25 秒判定为 kicked，可自动恢复
        (tmp / "np" / "logs").mkdir(parents=True, exist_ok=True)
        (tmp / "np" / "logs" / "napcat.log").write_text(
            "[NapCat] Worker进程已登录成功\n[NapCat] [KickedOffLine] [下线通知] 你的账号在另一台设备登录\n", encoding="utf-8")
        class _AliveProc2:
            pid = 999999
            def poll(self): return None
        mgr._proc = _AliveProc2()
        mgr._launch_ts = time.monotonic() - 120
        mgr._awaiting_qr = False
        mgr._login_ok = True
        mgr._last_log_scan = 0.0
        base_t = time.time()
        mgr._offline_since = 0.0
        assert mgr._watch_tick(base_t) == "", mgr._watch_tick(base_t)
        assert mgr._watch_tick(base_t + 30) == "kicked", (mgr._offline_reason, mgr._offline_since)
        # 恢复动作：清理旧进程并调用 _launch_task 重新启动（快速登录参数由 _start_napcat 带 -q）
        called = {"n": 0}
        async def _fake_launch():
            called["n"] += 1
            mgr._proc = None
            mgr._awaiting_qr = False
            return True
        orig_launch = mgr._launch_task
        orig_kill_ports = mgr._kill_ws_port_occupants
        mgr._launch_task = _fake_launch
        mgr._kill_ws_port_occupants = lambda: None
        try:
            mgr._proc = None
            mgr._reset_recover_state()
            ok = asyncio.run(mgr._recover_now("kicked", base_t + 40))
            assert ok is True and called["n"] == 1 and mgr._recover_attempts == 1, (ok, called, mgr._recover_attempts)
            # 连续 4 次仍失败：暂停自动恢复，不再无限重启
            mgr._recover_attempts = 4
            mgr._recover_paused = False
            assert mgr._recover_backoff_ok(base_t + 100) is False and mgr._recover_paused is True
            # 15 分钟后允许重新尝试一轮
            assert mgr._recover_backoff_ok(base_t + 1000) is True and mgr._recover_attempts == 0
            # 回归测试：暂停状态下直接跑 _watch_tick 也必须能在 15 分钟后自动解除暂停（原先永久卡死在暂停态）
            mgr._recover_attempts = 4
            mgr._recover_paused = True
            mgr._recover_first_ts = base_t
            mgr._last_recover_ts = base_t + 200
            mgr._proc = None
            mgr.pid_file().unlink(missing_ok=True)
            mgr._set_want_running(True)
            assert mgr._watch_tick(base_t + 800) == "", "冷却未满 15 分钟应保持暂停"
            assert mgr._recover_paused is True
            assert mgr._watch_tick(base_t + 1000) == "process_dead", "冷却满 15 分钟后 _watch_tick 应自动解除暂停并恢复"
            assert mgr._recover_paused is False and mgr._recover_attempts == 0
            mgr._set_want_running(False)

            # 等待扫码不再永久放弃：每 10 分钟允许一次 qr_stuck 重试，且不增加普通 4 次熔断计数
            mgr._proc = _AliveProc2()
            mgr._launch_ts = time.monotonic() - 300
            mgr._login_ok = False
            mgr._awaiting_qr = True
            mgr._last_log_scan = time.monotonic()
            mgr._last_qr_retry_ts = base_t
            mgr._last_recover_ts = base_t
            mgr._recover_attempts = 0
            mgr._set_want_running(True)
            assert mgr._watch_tick(base_t + 300) == "", "10 分钟内不应频繁刷新二维码"
            assert mgr._watch_tick(base_t + 700) == "qr_stuck", "超过 10 分钟仍处于扫码界面应触发一次重试"
            ok_qr = asyncio.run(mgr._recover_now("qr_stuck", base_t + 710))
            assert ok_qr is True and mgr._recover_attempts == 0, (ok_qr, mgr._recover_attempts)
            mgr._set_want_running(False)
            mgr._awaiting_qr = False

            # WS 还连着但收到 bot_offline 事件 / 掉线原因：超过缓冲期后返回 kicked，不误判为正常
            class _FakeOneBot:
                connected = True
                clients = []
            orig_ob = bridge.onebot
            bridge.onebot = _FakeOneBot()
            try:
                mgr._reset_recover_state()
                mgr._last_log_scan = time.monotonic()
                mgr._launch_ts = time.monotonic() - 300
                mgr.note_bot_offline("你的账号在另一台设备登录")
                now0 = time.time()
                mgr._offline_since = now0
                assert mgr._watch_tick(now0) == ""
                assert mgr._watch_tick(now0 + 40) == "kicked"
            finally:
                bridge.onebot = orig_ob
        finally:
            mgr._launch_task = orig_launch
            mgr._kill_ws_port_occupants = orig_kill_ports
            mgr._proc = None
            mgr._set_want_running(False)
            mgr._reset_recover_state()
        print("[ok] NapCat 安装辅助逻辑单元测试通过（选包/选源/配置写入/解压安全/二维码/WebUI 识别/QQ 检测/离线框架包/已有框架模式/快速登录免扫码/退出保持在线/二维码等待判定/停止遗留机器人/掉线自动恢复）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
#  颜色 / 多机器人绑定 / 定时任务 / RCON 配置 单元测试
# ---------------------------------------------------------------------------

def test_colors_and_config() -> None:
    R = botmod.rgba_to_rich
    assert R("255,255,0,1") == "1,1,0,1"
    assert R("255,255,255,1") == "1,1,1,1"
    assert R("255,0,0,1") == "1,0,0,1"
    assert R("0,128,255,1") == "0,0.502,1,1"
    assert R("0, 0, 255, 0.5") == "0,0,1,0.5"
    assert R("0,255,0,1") == "0,1,0,1"
    assert R("255,128,0,1") == "1,0.502,0,1"
    assert R("bad", "255,0,0,1") == "1,0,0,1"
    N = botmod.normalize_rgba
    assert N("1,2,3", "9,9,9,1") == "1,2,3,1"
    assert N("255,0,0,128", "x") == "255,0,0,0.502"
    assert N([10, 20, 30], "x") == "10,20,30,1"
    assert N("oops", "1,2,3,4") == "1,2,3,4"
    assert N("300,5,10,1", "x") == "255,5,10,1"
    assert N("300,-5,10,1", "x") == "x"

    cfg = botmod.normalize_config({})
    assert cfg["chat_colors"] == {"enabled": True, "map": "255,255,0,1", "player": "255,255,255,1",
                                 "tribe": "255,0,0,1", "message": "0,128,255,1"}, cfg["chat_colors"]
    assert cfg["tasks"]["mode"] == "daily" and cfg["tasks"]["daily_times"] == ["04:00"], cfg["tasks"]
    assert cfg["tasks"]["announce_minutes"] == [10, 5, 1] and cfg["tasks"]["target"] == "all"
    assert cfg["servers_root"] == ""
    assert cfg["templates"]["cross_map_message"] == "{tribe}{map}: {message}"
    assert cfg["templates"]["qq_to_game_message"] == "{name}: {message}"
    # 非法颜色回退默认值；enabled 可关闭
    bad = botmod.normalize_config({"chat_colors": {"enabled": False, "map": "garbage", "tribe": "1,2,3,0.5"}})
    assert bad["chat_colors"]["enabled"] is False and bad["chat_colors"]["map"] == "255,255,0,1", bad["chat_colors"]
    assert bad["chat_colors"]["tribe"] == "1,2,3,0.5" and bad["chat_colors"]["player"] == "255,255,255,1"

    # 旧单机器人配置 -> 自动迁移成一条绑定，并把旧字段同步为第一条
    old = botmod.normalize_config({"onebot": {"ws_url": "ws://127.0.0.1:3001", "access_token": "tk", "group_id": 123}})
    b = old["onebot"]["bindings"][0]
    assert len(old["onebot"]["bindings"]) == 1
    assert b["ws_url"] == "ws://127.0.0.1:3001" and b["access_token"] == "tk" and b["group_id"] == 123, b
    assert b["bot_qq"] == 0 and b["enabled"] is True and b["id"] == "b1", b
    assert old["onebot"]["ws_url"] == "ws://127.0.0.1:3001" and old["onebot"]["group_id"] == 123

    # 多绑定：各自端口/QQ/群独立保留，id 去重，空 ws_url 的行忽略
    multi = botmod.normalize_config({"onebot": {"bindings": [
        {"name": "A", "ws_url": "ws://127.0.0.1:3001", "group_id": 111, "bot_qq": 0},
        {"name": "B", "ws_url": "ws://127.0.0.1:3002", "group_id": 222, "bot_qq": 10001},
        {"name": "bad", "ws_url": "   "},
        {"name": "C", "ws_url": "ws://127.0.0.1:3003", "group_id": 333, "enabled": False, "id": "b1"},
    ]}})
    bs = multi["onebot"]["bindings"]
    assert [x["id"] for x in bs] == ["b1", "b2", "b1-2"], bs
    assert [x["group_id"] for x in bs] == [111, 222, 333] and [x["bot_qq"] for x in bs] == [0, 10001, 0], bs
    assert bs[2]["enabled"] is False and bs[1]["enabled"] is True
    # 旧字段始终等于第一条绑定
    assert multi["onebot"]["ws_url"] == "ws://127.0.0.1:3001" and multi["onebot"]["group_id"] == 111

    # 定时任务规范化
    t = botmod.normalize_config({"tasks": {
        "mode": "INTERVAL", "interval_minutes": 0, "daily_times": "4:5, 04:05, 25:00, bad",
        "announce_minutes": "1, 5, 5, 9999", "wipe_enabled": 1, "target": "  ", "wipe_text": "",
    }})["tasks"]
    assert t["mode"] == "interval" and t["interval_minutes"] == 1 and t["wipe_enabled"] is True, t
    assert t["target"] == "all" and t["daily_times"] == ["04:05"] and t["announce_minutes"] == [5, 1], t
    assert "wild" not in t["wipe_text"] and "{minutes}" in t["wipe_text"], t["wipe_text"]
    assert botmod.normalize_config({"tasks": {"mode": "x", "interval_minutes": 999999}})["tasks"]["interval_minutes"] == 10080
    assert botmod.normalize_config({"tasks": {"mode": "x"}})["tasks"]["mode"] == "daily"

    # 地图 RCON 字段规范化
    mp = botmod.normalize_config({"maps": [{"name": "S2", "log": "x", "rcon_port": "27020", "rcon_password": "pw",
                                            "rcon_host": " 1.2.3.4 ", "enabled": 0}]})["maps"][0]
    assert mp == {"name": "S2", "alias": "", "log": "x", "enabled": False, "rcon_host": "1.2.3.4",
                  "rcon_port": 27020, "rcon_password": "pw"}, mp
    assert botmod.normalize_config({"maps": [{"name": "S2", "rcon_port": "bad"}]})["maps"][0]["rcon_port"] == 0
    print("[ok] 颜色 / 多机器人绑定 / 定时任务 / RCON 配置规范化单元测试通过")


def test_rcon_config() -> None:
    """resolve_map_rcon：手填优先；否则从实例的 GameUserSettings.ini 自动读取。"""
    import shutil

    tmp = Path(tempfile.mkdtemp(prefix="crosschat_rcon_unit_"))
    try:
        inst = tmp / "Servers" / "ServerX"
        (inst / "ShooterGame" / "Saved" / "Logs").mkdir(parents=True)
        log = inst / "ShooterGame" / "Saved" / "Logs" / "ShooterGame.log"
        log.write_text("", encoding="utf-8")
        entry = {"name": "ServerX", "log": str(log), "rcon_host": "", "rcon_port": 0, "rcon_password": ""}
        # 没有 ini：未就绪，给出中文原因
        s = botmod.resolve_map_rcon(entry)
        assert s["ready"] is False and "GameUserSettings.ini" in s["message"], s
        # 写 ini（带 UTF-8 BOM 也兼容）
        cfg_dir = inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer"
        cfg_dir.mkdir(parents=True)
        ini = cfg_dir / "GameUserSettings.ini"
        ini.write_bytes("\ufeff[/Script/Engine.GameSession]\nRCONEnabled=True\nRCONPort=27021\nServerAdminPassword=\"secret123\"\n".encode("utf-8"))
        s = botmod.resolve_map_rcon(entry)
        assert s["ready"] is True and s["port"] == 27021 and s["password"] == "secret123" and s["source"] == "auto", s
        assert s["host"] == "127.0.0.1" and s["ini"] == str(ini), s
        # RCONEnabled=False -> 未就绪并提示
        ini.write_text("RCONEnabled=False\nRCONPort=27021\nServerAdminPassword=pw\n", encoding="utf-8")
        s = botmod.resolve_map_rcon(entry)
        assert s["ready"] is False and "RCONEnabled=False" in s["message"], s
        # 缺密码
        ini.write_text("RCONEnabled=True\nRCONPort=27021\n", encoding="utf-8")
        s = botmod.resolve_map_rcon(entry)
        assert s["ready"] is False and "ServerAdminPassword" in s["message"], s
        # 手填优先
        manual = dict(entry, rcon_port=28000, rcon_password="mypw", rcon_host="10.0.0.5")
        s = botmod.resolve_map_rcon(manual)
        assert s["ready"] is True and s["port"] == 28000 and s["password"] == "mypw" and s["host"] == "10.0.0.5", s
        assert s["source"] == "manual"
        pub = botmod.rcon_public(s)
        assert "password" not in pub and pub["ready"] is True and pub["port"] == 28000, pub
        # 从 servers_root 下按地图名找实例
        entry2 = {"name": "ServerX", "log": ""}
        s2 = botmod.resolve_map_rcon(entry2, str(tmp / "Servers"))
        assert s2["ini"] == str(ini), s2
        print("[ok] RCON 配置解析单元测试通过（手填优先 / ini 自动读取 / 错误原因）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_tasks_scheduler_unit() -> None:
    """TasksScheduler：到点前发倒计时公告、到点执行任务、之后顺延到下一个周期。"""

    class FakeBridge:
        def __init__(self, cfg: dict):
            self.config = cfg
            self.calls: list = []
            self.events: list = []
            self.broadcasts: list = []

        def task_target_maps(self):
            return None

        async def run_task_action(self, kind: str, scheduled: bool = False):
            self.calls.append((kind, scheduled))
            return {"ok": True}

        async def broadcast_to_plugins(self, payload, exclude=None, only_maps=None):
            self.broadcasts.append((payload, only_maps))
            return 1

        def log_event(self, kind: str, text: str):
            self.events.append((kind, text))

    async def run() -> None:
        cfg = {"tasks": {
            "wipe_enabled": True, "save_enabled": False, "mode": "interval", "interval_minutes": 1,
            "daily_times": ["04:00"], "announce": True, "announce_minutes": [1],
            "wipe_text": "清野还有 {minutes} 分钟", "save_text": "存档还有 {minutes} 分钟", "target": "all",
        }}
        br = FakeBridge(cfg)
        sched = botmod.TasksScheduler(br)
        sched._sig = sched._sig_of(cfg["tasks"])
        sched._next_run = time.time() + 0.9
        sched.start()
        try:
            await asyncio.sleep(2.6)
            # 到点执行一次 wipe（scheduled=True）
            assert br.calls == [("wipe", True)], br.calls
            # 到点前 1 分钟发了公告
            texts = [str(p.get("text") or "") for p, _ in br.broadcasts]
            assert "清野还有 1 分钟" in texts, texts
            assert any("清理野生龙" in t for _, t in br.events), br.events
            # 下一次已顺延约 1 分钟后
            st = sched.status()
            assert st["next_run"] and 30 < st["next_run"] - time.time() <= 61, st
            # 关闭后不再有 next_run
            cfg["tasks"]["wipe_enabled"] = False
            await asyncio.sleep(0.8)
            assert sched.status()["next_run"] is None
        finally:
            await sched.stop()

    asyncio.run(run())
    # 每天固定时刻：下一次一定在当前时间之后且不超过 ~24 小时
    now = time.time()
    nxt = botmod.TasksScheduler._next_daily_after(now, ["04:00", "16:30"])
    assert now < nxt <= now + 86400 + 60, (now, nxt)
    assert time.strftime("%H:%M", time.localtime(nxt)) in ("04:00", "16:30")
    nxt2 = botmod.TasksScheduler._next_daily_after(now, ["25:99", "bad"])
    assert nxt2 == now + 86400.0, nxt2
    print("[ok] 定时任务调度单元测试通过（倒计时公告 / 到点执行 / 顺延 / 每日时刻）")


def test_wipe_notify_unit() -> None:
    """清理野生龙完成后的 QQ 群提醒：多图全成功 / 单图成功 / 部分失败 / 全部失败 / 关闭开关。"""

    class FakeNotifyBridge:
        def __init__(self, notify: bool = True):
            self.config = {"tasks": {"notify_qq": notify}}
            self.sent: list[str] = []
            self.events: list[tuple[str, str]] = []

        def render(self, key: str, **data):
            tpl = botmod.DEFAULT_CONFIG["templates"].get(key, "")
            return botmod.render_template(tpl, **data)

        async def send_group(self, text: str) -> bool:
            self.sent.append(text)
            return True

        def log_event(self, kind: str, text: str) -> None:
            self.events.append((kind, text))

    def item(name: str, disp: str, ok: bool = True) -> dict:
        return {"map": name, "display": disp, "ok": ok, "message": "ok" if ok else "RCON 失败", "reply": "OK" if ok else ""}

    async def run() -> None:
        # 多张地图全部成功 → 一条「所有服务器清理野生龙成功」（而不是每张图各发一条）
        br = FakeNotifyBridge()
        res = {"kind": "wipe", "results": [item("Server2", "孤岛"), item("Server3", "仙境")]}
        await botmod.Bridge._notify_wipe_result(br, res)
        assert br.sent == ["所有服务器清理野生龙成功"], br.sent
        assert any("已发送清理野生龙 QQ 提醒" in t for _, t in br.events), br.events

        # 单张地图成功 → 「{地图}清理野生龙成功」
        br = FakeNotifyBridge()
        await botmod.Bridge._notify_wipe_result(br, {"kind": "wipe", "results": [item("Server2", "孤岛")]})
        assert br.sent == ["孤岛清理野生龙成功"], br.sent

        # 部分成功 / 全部失败：把成功、失败情况说清楚
        br = FakeNotifyBridge()
        await botmod.Bridge._notify_wipe_result(
            br, {"kind": "wipe", "results": [item("Server2", "孤岛"), item("Server3", "仙境", False)]})
        assert br.sent == ["清理野生龙完成：1 张成功，1 张失败（仙境）"], br.sent

        br = FakeNotifyBridge()
        await botmod.Bridge._notify_wipe_result(
            br, {"kind": "wipe", "results": [item("Server2", "孤岛", False), item("Server3", "仙境", False)]})
        assert br.sent == ["清理野生龙失败：孤岛、仙境"], br.sent

        # 关闭提醒开关后不发群
        br = FakeNotifyBridge(notify=False)
        await botmod.Bridge._notify_wipe_result(br, {"kind": "wipe", "results": [item("Server2", "孤岛")]})
        assert br.sent == [] and br.events == [], (br.sent, br.events)

    asyncio.run(run())
    print("[ok] 清理野生龙 QQ 提醒单元测试通过（全服 / 单图 / 部分失败 / 全失败 / 开关）")


def test_tasks_missed_grace_unit() -> None:
    """错过宽限期：电脑睡眠/程序没开导致到点时没执行，唤醒后超过宽限期直接跳过不补跑（并发 QQ 提醒）；
    只晚一点点（在宽限期内）仍正常执行；另验证防睡眠配置与 Windows 防睡眠线程。"""

    class FakeBridge:
        def __init__(self, cfg: dict):
            self.config = cfg
            self.calls: list = []
            self.events: list = []
            self.sent: list = []

        def task_target_maps(self):
            return None

        async def run_task_action(self, kind: str, scheduled: bool = False):
            self.calls.append((kind, scheduled))
            return {"ok": True}

        async def broadcast_to_plugins(self, payload, exclude=None, only_maps=None):
            return 1

        def log_event(self, kind: str, text: str):
            self.events.append((kind, text))

        def render(self, key: str, **data):
            return botmod.render_template(botmod.DEFAULT_CONFIG["templates"][key], **data)

        async def send_group(self, text: str) -> bool:
            self.sent.append(text)
            return True

    def make_cfg(grace: int = 15) -> dict:
        return {"tasks": {
            "wipe_enabled": True, "save_enabled": False, "mode": "daily",
            "daily_times": ["04:00"], "announce": False, "announce_minutes": [],
            "wipe_text": "x", "save_text": "y", "target": "all",
            "notify_qq": True, "missed_grace_minutes": grace,
        }}

    async def run_skip() -> None:
        # 模拟计划 8 小时前（例如 04:00）就该执行，但电脑睡到 12:00 才唤醒 → 超过 15 分钟宽限期，跳过不补跑
        cfg = make_cfg(15)
        br = FakeBridge(cfg)
        sched = botmod.TasksScheduler(br)
        sched._sig = sched._sig_of(cfg["tasks"])
        sched._next_run = time.time() - 8 * 3600
        sched.start()
        try:
            await asyncio.sleep(1.3)
            assert br.calls == [], br.calls
            st = sched.status()
            sk = st["last_skipped"]
            assert sk is not None, st
            assert sk["late_minutes"] >= 479 and sk["grace_minutes"] == 15, sk
            assert any("已错过" in t and "跳过" in t for _, t in br.events), br.events
            assert len(br.sent) == 1 and "本次不补跑" in br.sent[0] and "清理野生龙" in br.sent[0], br.sent
            assert st["next_run"] and st["next_run"] > time.time(), st
            assert time.strftime("%H:%M", time.localtime(st["next_run"])) == "04:00", st
        finally:
            await sched.stop()

    async def run_within_grace() -> None:
        # 只晚了 5 分钟（睡眠很短）→ 在 15 分钟宽限期内，仍应立即执行一次
        cfg = make_cfg(15)
        br = FakeBridge(cfg)
        sched = botmod.TasksScheduler(br)
        sched._sig = sched._sig_of(cfg["tasks"])
        sched._next_run = time.time() - 5 * 60
        sched.start()
        try:
            await asyncio.sleep(1.3)
            assert br.calls == [("wipe", True)], br.calls
            assert sched.status()["last_skipped"] is None
            assert br.sent == [], br.sent
        finally:
            await sched.stop()

    asyncio.run(run_skip())
    asyncio.run(run_within_grace())

    # 配置默认值与归一化
    cfg = botmod.normalize_config({})
    assert cfg["tasks"]["missed_grace_minutes"] == 15, cfg["tasks"]["missed_grace_minutes"]
    assert cfg["tasks"]["wake_computer"] is True, cfg["tasks"]
    assert cfg["runtime"]["prevent_sleep"] is False, cfg["runtime"]
    assert botmod.DEFAULT_CONFIG["templates"]["task_missed"]
    cfg2 = botmod.normalize_config({"tasks": {"missed_grace_minutes": 0}, "runtime": {"prevent_sleep": False}})
    assert cfg2["tasks"]["missed_grace_minutes"] == 1, cfg2["tasks"]["missed_grace_minutes"]
    assert cfg2["runtime"]["prevent_sleep"] is False, cfg2["runtime"]

    # Windows 防睡眠线程：开启时 active=True，关闭后释放
    if os.name == "nt":
        flag = {"on": True}
        sb = botmod.SleepBlocker(lambda: flag["on"])
        sb.start()
        try:
            deadline = time.time() + 3
            while time.time() < deadline and not sb.active:
                time.sleep(0.05)
            assert sb.active is True, "SetThreadExecutionState(ES_SYSTEM_REQUIRED) 应生效"
            flag["on"] = False
            sb.poke()
            deadline = time.time() + 3
            while time.time() < deadline and sb.active:
                time.sleep(0.05)
            assert sb.active is False, sb.active
        finally:
            sb.stop()
    print("[ok] 错过宽限期跳过 / 防睡眠单元测试通过")


def test_wake_task_unit() -> None:
    """到点自动唤醒电脑：任务计划 XML 生成（每日 / 间隔 / WakeToRun）+ WakeTaskManager 同步与移除（假 schtasks）。"""
    def local_ts(y, mo, d, h, mi, s=0):
        return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))

    exe = r"C:\Apps\CrossChat\CrossChat.exe"
    xml = botmod.build_wake_task_xml(exe, "--wake-hold 120", daily_times=["04:00", "16:30"],
                                     now_ts=local_ts(2026, 12, 29, 2, 0))
    assert "<WakeToRun>true</WakeToRun>" in xml
    assert xml.count("<CalendarTrigger>") == 2 and "<DaysInterval>1</DaysInterval>" in xml, xml
    assert "2026-12-29T04:00:00" in xml and "2026-12-29T16:30:00" in xml, xml
    assert "--wake-hold 120" in xml and "CrossChat.exe" in xml
    assert "<LogonType>InteractiveToken</LogonType>" in xml and "<RunLevel>LeastPrivilege</RunLevel>" in xml

    # 已过的时刻自动顺延到明天（例如当前 12:00，04:00 已过 → StartBoundary 明天 04:00）
    xml2 = botmod.build_wake_task_xml(exe, "--wake-hold 120", daily_times=["04:00"],
                                      now_ts=local_ts(2026, 12, 29, 12, 0))
    assert "2026-12-30T04:00:00" in xml2, xml2

    # 间隔模式：重复触发
    xml3 = botmod.build_wake_task_xml(exe, "--wake-hold 120", interval_minutes=60,
                                      now_ts=local_ts(2026, 12, 29, 2, 0))
    assert "<TimeTrigger>" in xml3 and "<Interval>PT60M</Interval>" in xml3, xml3
    assert "2026-12-29T03:00:00" in xml3, xml3
    try:
        botmod.build_wake_task_xml(exe, "--wake-hold 120", daily_times=["bad"])
        raise AssertionError("无效时间应抛 ValueError")
    except ValueError:
        pass

    class FakeBridge:
        def __init__(self, cfg):
            self.config = cfg
            self.config_path = Path(td) / "config.json"

    with tempfile.TemporaryDirectory() as td:
        calls: list = []

        def fake_run(cmd, timeout: float = 25.0):
            calls.append(list(cmd))
            if cmd and cmd[0] == "powercfg":
                # 模拟中文系统：交流电源允许唤醒定时器 = 启用
                return 0, "当前交流电源设置索引: 0x00000001\n当前直流电源设置索引: 0x00000000"
            if cmd and cmd[0] == "schtasks" and "/Delete" in cmd:
                return 1, "错误: 系统找不到指定的文件。"
            return 0, "SUCCESS"

        cfg = {"tasks": {"wipe_enabled": True, "save_enabled": False, "mode": "daily",
                         "daily_times": ["04:00"], "wake_computer": True}}
        mgr = botmod.WakeTaskManager(FakeBridge(cfg))
        mgr._run = fake_run  # 实例属性覆盖静态方法，不真跑 schtasks
        prev_env = os.environ.pop("CROSSCHAT_DISABLE_WAKE_TASK", None)
        try:
            st = mgr.sync()
            assert st["registered"] is True and st["ok"] is True and st["wake_timers_ac"] == 1, st
            assert st["wake_timers_disabled"] is False
            assert any(c[0] == "schtasks" and "/Create" in c and "/XML" in c for c in calls), calls
            xml_file = Path(td) / "_wake_task.xml"
            assert xml_file.is_file()
            written = xml_file.read_bytes().decode("utf-16")
            assert "<WakeToRun>true</WakeToRun>" in written and "<CalendarTrigger>" in written, written
            assert "T04:00:00</StartBoundary>" in written and "--wake-hold 120" in written, written

            # 关闭 wake_computer → 删除任务
            calls.clear()
            cfg["tasks"]["wake_computer"] = False
            st2 = mgr.sync()
            assert st2["registered"] is False and st2["ok"] is True, st2
            assert any(c[:3] == ["schtasks", "/Delete", "/TN"] for c in calls), calls

            # 启用但撤掉定时任务 → 也删除任务
            calls.clear()
            cfg["tasks"]["wake_computer"] = True
            cfg["tasks"]["wipe_enabled"] = False
            st3 = mgr.sync()
            assert st3["registered"] is False and st3["ok"] is True, st3
            assert any(c[:3] == ["schtasks", "/Delete", "/TN"] for c in calls), calls

            # 只开了定时存档 / 间隔模式 → 用 TimeTrigger 注册
            calls.clear()
            cfg["tasks"].update({"wipe_enabled": False, "save_enabled": True,
                                 "mode": "interval", "interval_minutes": 30})
            st4 = mgr.sync()
            assert st4["registered"] is True, st4
            written = xml_file.read_bytes().decode("utf-16")
            assert "<TimeTrigger>" in written and "<Interval>PT30M</Interval>" in written, written

            # 电源计划禁用唤醒定时器 → 提示
            mgr.wake_timers_ac = 0
            assert mgr.status()["wake_timers_disabled"] is True

            # 注册失败时如实报告
            def fail_run(cmd, timeout: float = 25.0):
                if cmd and cmd[0] == "powercfg":
                    return 0, "当前交流电源设置索引: 0x00000001"
                return 1, "拒绝访问。"

            mgr._run = fail_run
            st5 = mgr.sync()
            assert st5["registered"] is False and st5["ok"] is False and "拒绝访问" in st5["message"], st5

            # 程序退出移除任务
            calls.clear()
            mgr._run = fake_run
            mgr.remove()
            assert mgr.registered is False and any(c[:3] == ["schtasks", "/Delete", "/TN"] for c in calls), calls
        finally:
            if prev_env is not None:
                os.environ["CROSSCHAT_DISABLE_WAKE_TASK"] = prev_env

    # --wake-hold 极简模式：保持短时间后正常返回 0（Windows 会调用 SetThreadExecutionState）
    t0 = time.time()
    assert botmod._run_wake_hold(1) == 0
    assert 0.8 <= time.time() - t0 < 6.0, time.time() - t0
    print("[ok] 到点自动唤醒电脑单元测试通过（任务 XML / 同步 / 移除 / --wake-hold）")


# ---------------------------------------------------------------------------
#  Mock OneBot v11
# ---------------------------------------------------------------------------

class MockOneBot:
    """模拟一台已登录的 OneBot v11 机器人（一个 QQ 号 + 一个 WebSocket 连接）。"""

    def __init__(self, qq: int = 11111, nickname: str = "测试机器人") -> None:
        self.ws: web.WebSocketResponse | None = None
        self.actions: list[dict] = []
        self.runner: web.AppRunner | None = None
        self.qq = qq
        self.nickname = nickname

    async def start(self, port: int) -> None:
        app = web.Application()
        app.router.add_get("/", self._ws_handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()

    async def stop(self) -> None:
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:  # noqa: BLE001
                pass
            self.ws = None
        if self.runner is not None:
            try:
                await self.runner.cleanup()
            except Exception:  # noqa: BLE001
                pass
            self.runner = None

    async def _ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.ws = ws
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    self.actions.append(data)
                    action = data.get("action")
                    echo = data.get("echo")
                    if action == "get_login_info":
                        # 模拟 NapCat / OneBot 的“查询当前登录 QQ 号”
                        await ws.send_json({
                            "status": "ok", "retcode": 0, "echo": echo,
                            "data": {"user_id": self.qq, "nickname": self.nickname},
                        })
                    elif action == "send_group_msg":
                        await ws.send_json({"status": "ok", "retcode": 0, "data": {"message_id": 1}, "echo": echo})
        finally:
            self.ws = None
        return ws

    async def push(self, event: dict) -> None:
        assert self.ws is not None, "OneBot 未连接"
        await self.ws.send_json(event)

    @staticmethod
    def msg_text(act: dict) -> str:
        return flatten_msg((act.get("params") or {}).get("message", ""))

    def pop_action(self, contains: str) -> dict | None:
        for i, act in enumerate(self.actions):
            if act.get("action") == "send_group_msg" and contains in self.msg_text(act):
                return self.actions.pop(i)
        return None

    def group_messages(self) -> list[str]:
        return [self.msg_text(a) for a in self.actions if a.get("action") == "send_group_msg"]

    async def wait_group_action(self, contains: str, timeout: float = 6.0) -> dict:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            act = self.pop_action(contains)
            if act is not None:
                return act
            await asyncio.sleep(0.05)
        raise AssertionError(f"等待 QQ 群消息超时: {contains!r}; 当前队列={self.group_messages()}")

    async def wait_group(self, contains: str, timeout: float = 6.0) -> str:
        act = await self.wait_group_action(contains, timeout=timeout)
        return self.msg_text(act)


def flatten_msg(message) -> str:
    """把 OneBot 消息（字符串或消息段数组）拼成可读纯文本（@ 显示成 @qq）。"""
    if isinstance(message, str):
        return message
    out: list[str] = []
    for seg in message or []:
        if not isinstance(seg, dict):
            continue
        data = seg.get("data") or {}
        if seg.get("type") == "at":
            out.append("@" + str(data.get("qq") or ""))
        elif seg.get("type") == "text":
            out.append(str(data.get("text") or ""))
    return "".join(out)


def ark_log_line(ts_utc: float | None, body: str) -> str:
    """生成带 ARK 日志 UTC 时间戳前缀的日志行（ts_utc=None 表示不带时间戳）。"""
    if ts_utc is None:
        return body + "\n"
    t = dt.datetime.fromtimestamp(ts_utc, tz=dt.timezone.utc)
    return f"[{t.strftime('%Y.%m.%d-%H.%M.%S')}:{t.microsecond // 1000:03d}][  9]{body}\n"


class MockPanel:
    """模拟 ASA 网页面板（ASA小灰灰 web 管理）的 /api/servers 与 /api/server/start 接口。"""

    def __init__(self, key: str = "testkey") -> None:
        self.key = key
        self.servers: list[dict] = []
        self.start_calls: list[dict] = []
        self.runner: web.AppRunner | None = None
        self.url = ""

    async def start(self) -> None:
        port = free_port()
        app = web.Application()
        app.router.add_get("/api/servers", self._servers)
        app.router.add_post("/api/server/start", self._start)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()
        self.url = f"http://127.0.0.1:{port}"

    async def stop(self) -> None:
        if self.runner is not None:
            try:
                await self.runner.cleanup()
            except Exception:  # noqa: BLE001
                pass
            self.runner = None

    def set_status(self, sid: str, status: str, text: str = "") -> None:
        for s in self.servers:
            if s.get("ProfileId") == sid:
                s["Status"] = status
                s["StatusText"] = text or status

    async def _servers(self, request: web.Request) -> web.Response:
        if request.query.get("key") != self.key:
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response(self.servers)

    async def _start(self, request: web.Request) -> web.Response:
        if request.query.get("key") != self.key:
            return web.json_response({"error": "unauthorized"}, status=401)
        sid = str(request.query.get("id") or "")
        self.start_calls.append({"id": sid, "key": request.query.get("key")})
        for s in self.servers:
            if s.get("ProfileId") == sid:
                # 真实面板点击开启后会先进入「初始化」状态
                s["Status"] = "Initializing"
                s["StatusText"] = "初始化"
        return web.json_response({"ok": True})


class FakeRcon:
    """模拟 ARK 服务器的 Source RCON 服务端（只用于测试）。"""

    def __init__(self, password: str = "testpw") -> None:
        self.password = password
        self.commands: list[str] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            try:
                await asyncio.wait_for(self.server.wait_closed(), timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
            self.server = None

    @staticmethod
    def _packet(pkt_id: int, pkt_type: int, body: str) -> bytes:
        data = body.encode("utf-8") + b"\x00\x00"
        return struct.pack("<iii", 4 + 4 + len(data), pkt_id, pkt_type) + data

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                raw_size = await reader.readexactly(4)
                (size,) = struct.unpack("<i", raw_size)
                payload = await reader.readexactly(size)
                req_id, req_type = struct.unpack("<ii", payload[:8])
                body = payload[8:].split(b"\x00", 1)[0].decode("utf-8", "replace")
                if req_type == 3:  # auth
                    if body == self.password:
                        writer.write(self._packet(req_id, 2, ""))
                    else:
                        writer.write(self._packet(-1, 2, ""))
                elif req_type == 2:  # exec command
                    self.commands.append(body)
                    writer.write(self._packet(req_id, 0, "OK"))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
#  Fake plugin (CrossChat.dll 协议)
# ---------------------------------------------------------------------------

class FakePlugin:
    def __init__(self, name: str, port: int = 0) -> None:
        self.name = name
        self.port = port
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None

    async def connect(self, hub_port: int, token: str = "") -> None:
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", hub_port)
        await self._send({"type": "hello", "plugin": "CrossChat", "version": "test", "map": self.name, "port": self.port, "token": token})

    async def _send(self, obj: dict) -> None:
        assert self.writer is not None
        self.writer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.writer.drain()

    async def chat(self, player: str, text: str, eos: str = "0000", profile: dict | None = None,
                   mode: int = 0) -> None:
        msg = {"type": "chat", "map": self.name, "player": player, "text": text, "eos": eos, "mode": mode}
        if profile:
            msg.update({k: v for k, v in profile.items() if v is not None})
        await self._send(msg)

    async def recv(self, timeout: float = 2.0) -> dict | None:
        assert self.reader is not None
        try:
            line = await asyncio.wait_for(self.reader.readline(), timeout)
        except asyncio.TimeoutError:
            return None
        if not line:
            return None
        return json.loads(line.decode("utf-8"))

    async def expect_chat(self, sender_contains: str, text: str, timeout: float = 5.0) -> dict:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            msg = await self.recv(max(0.1, deadline - asyncio.get_running_loop().time()))
            if msg is None:
                continue
            if msg.get("type") == "chat" and sender_contains in str(msg.get("sender", "")) and msg.get("text") == text:
                return msg
        raise AssertionError(f"[{self.name}] 未收到聊天消息 sender~{sender_contains!r} text={text!r}")

    async def expect_silence(self, seconds: float = 0.7) -> None:
        msg = await self.recv(seconds)
        assert msg is None, f"[{self.name}] 不应收到消息，却收到: {msg}"

    async def close(self) -> None:
        if self.writer is not None:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
#  HTTP 小工具
# ---------------------------------------------------------------------------

async def http_json(session: aiohttp.ClientSession, method: str, url: str, body: dict | None = None, timeout: float = 5.0) -> tuple[int, dict]:
    async with session.request(method, url, json=body, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
        try:
            data = await resp.json()
        except Exception:  # noqa: BLE001
            data = {}
        return resp.status, data


async def wait_state(session: aiohttp.ClientSession, url: str, predicate, timeout: float = 15.0) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    last = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            status, data = await http_json(session, "GET", url, timeout=2.0)
            if status == 200:
                last = data
                if predicate(data):
                    return data
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.15)
    raise AssertionError(f"等待状态超时; last={last}")


# ---------------------------------------------------------------------------
#  主测试流程
# ---------------------------------------------------------------------------

JOIN_LINE = "[2026.12.26-08.33.04:902][577]2026.12.26_08.33.04: yakumo_ran [UniqueNetId:000227021d71488295259e5526ba9366 Platform:None] joined this ARK!\n"
LEAVE_LINE = "[2026.12.26-09.00.27:598][928]2026.12.26_09.00.27: cawqn [UniqueNetId:00024513c3744563bddd1c456d2b4a62 Platform:None] left this ARK!\n"
TAME_RICH = "[2026.12.26-08.40.51:653][608]2026.12.26_08.40.51: Tribe 2233, ID 1866348263: Day 61, 15:30:49: <RichColor Color=\"0, 1, 0, 1\">Bobette Tamed a Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino)!</>)\n"
TAME_PLAIN = "[2026.12.26-08.40.51:674][608]2026.12.26_08.40.51: Bobette of Tribe 2233 Tamed a Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino)!\n"
DEATH_RICH = "[2026.12.26-08.33.46:598][266]2026.12.26_08.33.46: Tribe 摸鱼联盟, ID 1557402072: Day 61, 14:02:09: <RichColor Color=\"1, 0, 0, 1\">Tribemember Avocado - Lvl 245 was killed by a Cerberax - Lvl 45!</>)\n"
DEATH_PLAIN = "[2026.12.26-08.33.46:607][266]2026.12.26_08.33.46: Avocado - Lvl 245 (摸鱼联盟) was killed by a Cerberax - Lvl 45 ()!\n"
DINO_KILLED = "[2026.12.26-08.58.55:843][356]2026.12.26_08.58.55: Pteranodon - Lvl 284 (Pteranodon) (摸鱼联盟) was killed by a Raptor - Lvl 95 ()!\n"
FREEZE = "[2026.12.26-08.55.12:066][669]2026.12.26_08.55.12: Tribe 屠步, ID 1330333925: Day 61, 18:31:34: 屠步 froze Pyraxus - Lvl 280 (Pyraxus))\n"
TAME_EN = "[2026.12.26-09.10.00:000][608]2026.12.26_09.10.00: Alice of Tribe 500 Tamed a Juvenile Cerberax - Lvl 50 (Cerberax)!\n"
# 真实日志格式：部落名是中文（如「无敌测试」）而非数字；RichColor 部落日志 + 纯文本汇总各一行
TAME_CN_RICH = "[2026.12.26-17.05.17:902][220]2026.12.26_17.05.17: Tribe 无敌测试, ID 1363956339: Day 8509, 22:00:00: <RichColor Color=\"0, 1, 0, 1\">Human Tamed a Karkinos - Lvl 7 (Karkinos)!</>)\n"
TAME_CN_PLAIN = "[2026.12.26-17.05.17:911][220]2026.12.26_17.05.17: Human of Tribe 无敌测试 Tamed a Karkinos - Lvl 7 (Karkinos)!\n"
TAME_TRIBE_DEMO = "[2026.12.27-16.46.00:000][608]2026.12.27_16.46.00: 迪亚波罗 of Tribe 星辰远征军 Tamed a Pyraxus - Lvl 217 (Pyraxus)!\n"
# 同部落玩家（自己人）击杀己方恐龙：默认不播报（dino_killed_by_tribe=false），开启后才播报
SELF_KILL_BY_PLAYER = "[2026.12.26-17.09.21:899][512]2026.12.26_17.09.21: Lightning Wyvern - Lvl 7 (Lightning Wyvern) (无敌测试) was killed by Human - Lvl 1-842543173 (无敌测试)! [KillerSID: 842543173]\n"
DEATH_EN = "[2026.12.26-09.10.01:000][266]2026.12.26_09.10.01: Bob - Lvl 100 (摸鱼联盟) was killed by a Raptor - Lvl 30 ()!\n"
TAME_BOTH = "[2026.12.26-09.11.00:000][608]2026.12.26_09.11.00: Carol of Tribe 600 Tamed a Juvenile Pyraxus - Lvl 60 (Pyraxus)!\n"
# 部落日志里的“自己的龙被击杀 / 部落击杀了自己的龙”RichColor 行不应重复发群
OWN_DINO_RICH_1 = "[2026.12.26-08.41.28:777][310]2026.12.26_08.41.28: Tribe 2233, ID 1866348263: Day 61, 15:38:31: <RichColor Color=\"1, 0, 0, 1\">Your Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino) was killed by Bobette - Lvl 80-717240251 (2233)!</>)\n"
OWN_DINO_RICH_2 = "[2026.12.26-08.41.28:794][310]2026.12.26_08.41.28: Tribe 2233, ID 1866348263: Day 61, 15:38:31: <RichColor Color=\"1, 0, 1, 1\">Your Tribe killed Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino) (2233)!</>)\n"
OWN_DINO_PLAIN = "[2026.12.26-08.41.28:806][310]2026.12.26_08.41.28: Juvenile X-Woolly Rhino - Lvl 87 (X-Woolly Rhino) (2233) was killed by Bobette - Lvl 80-717240251 (2233)! [KillerSID: 717240251]\n"
TRIBEMATE_DEATH_RICH = "[2026.12.26-11.03.15:399][549]2026.12.26_11.03.15: Tribe 慧慧, ID 1498773597: Day 62, 23:21:40: <RichColor Color=\"1, 0, 0, 1\">Tribemember 慧慧 - Lvl 61 was killed by a Gacha Claus - Lvl 145!</>)\n"


XM_EOS = "eos-xm"
XM_PROFILE = {"tribe": "摸鱼联盟", "level": 120, "player_id": 11, "tribe_id": 22}
# 游戏聊天栏只解析「消息正文」里的 RichColor，发言人必须是纯文本（否则标签会裸露在聊天里）
COL_MAP_BRACKET = '<RichColor Color="1,1,0,1">[龙域]</>'
COL_TRIBE = '<RichColor Color="1,0,0,1">[摸鱼联盟]</>'
COL_PLAYER_XM = '<RichColor Color="1,1,1,1">小明</>'
DEFAULT_SENDER_XM = "小明"


def col_msg(text: str) -> str:
    return f'<RichColor Color="0,0.502,1,1">{text}</>'


def cross_body(text: str, tribe: str = "摸鱼联盟", map_name: str = "龙域") -> str:
    """默认模板 {tribe}[{map}]: {message} 的期望正文（正文彩色，发言人纯文本）。"""
    return f"{COL_TRIBE if tribe else ''}{COL_MAP_BRACKET if map_name == '龙域' else f'<RichColor Color="1,1,0,1">[{map_name}]</>'}: {col_msg(text)}"


def col_player(name: str) -> str:
    return f'<RichColor Color="1,1,1,1">{name}</>'


def group_event(group_id: int, user_id: int, nickname: str, text: str) -> dict:
    return {
        "post_type": "message", "message_type": "group", "group_id": group_id, "user_id": user_id,
        "sender": {"nickname": nickname, "card": ""},
        "message": [{"type": "text", "data": {"text": text}}], "raw_message": text,
    }


def test_ark_update_unit() -> None:
    """ARK 更新公告监测：基线不推送、版本变化推送、跨源同版本去重、消息格式、配置默认值。"""
    tmp = Path(tempfile.mkdtemp(prefix="crosschat_ark_"))
    try:
        cfg = botmod.normalize_config({"ark_update": {"enabled": True, "interval_sec": 5, "use_dinoindex": True}})
        assert cfg["ark_update"]["enabled"] is True and cfg["ark_update"]["interval_sec"] == 30, cfg["ark_update"]
        assert cfg["ark_update"]["use_dinoindex"] is True and cfg["ark_update"]["use_forum"] is False
        assert cfg["ark_update"]["notify_group"] is True
        assert cfg["ark_update"]["lang"] == "zh"
        assert botmod.normalize_config({"ark_update": {"lang": "en"}})["ark_update"]["lang"] == "en"
        assert botmod.normalize_config({"ark_update": {"lang": "原文"}})["ark_update"]["lang"] == "en"
        # 更新公告 / 资源分布各自单独设置推送群号（中英文逗号分隔，可多个；非法值过滤、去重）
        assert cfg["ark_update"]["group_ids"] == []
        assert botmod.normalize_config({"ark_update": {"group_ids": "123456，654321, 123456, abc"}})["ark_update"]["group_ids"] == [123456, 654321]
        assert botmod.normalize_config({"resource_map": {"group_ids": "111111,222222"}})["resource_map"]["group_ids"] == [111111, 222222]
        assert botmod.normalize_config({"resource_map": {"group_ids": [333333, "444444"]}})["resource_map"]["group_ids"] == [333333, 444444]
        assert botmod.normalize_config({})["resource_map"]["group_ids"] == []
        assert botmod.normalize_config({})["features"]["resource_map"] is True
        assert botmod.normalize_config({"features": {"resource_map": False}})["features"]["resource_map"] is False
        assert cfg["napcat"]["mode"] == "builtin"
        assert botmod.normalize_config({"napcat": {"mode": "existing"}})["napcat"]["mode"] == "existing"
        assert botmod.normalize_config({"napcat": {"mode": "garbage"}})["napcat"]["mode"] == "builtin"

        ark_groups = [123456, 789012]
        bridge = botmod.Bridge(tmp / "config.json", botmod.normalize_config(
            {"ark_update": {"enabled": True, "interval_sec": 60, "group_ids": ark_groups}}))
        w = botmod.ArkUpdateWatcher(bridge)
        pushed = []

        async def fake_send(group_ids, text="", image=None, at_qq=None):
            pushed.append((list(group_ids), text))
            return {"ok": True, "sent": list(group_ids), "failed": [], "error": ""}

        bridge.send_groups = fake_send
        queue = []

        async def fake_collect(cfg):
            return [dict(x) for x in queue.pop(0)]

        w._collect = fake_collect

        def dino(ver, date="2026-12-24"):
            return {"source": "dinoindex", "ok": True, "key": f"{ver}|{date}", "version": ver,
                    "date": date, "kind": "Hotfix", "bullets": ["Fixed a server crash"], "observed_server_build": ver}

        def disc(ver):
            return {"source": "discord", "ok": True, "key": "msg-" + ver, "version": ver,
                    "headline": "Minor version for Servers", "timestamp": "2026-12-26T10:00:00+00:00",
                    "content": f"{ver} - Minor version for Servers\n- Fixed a crash\n- Improved stability"}

        def forum(ver):
            return {"source": "survivetheark-forum", "ok": True, "key": f"{ver}|x", "network_version": ver,
                    "first_entry": f"{ver} - Major version - 12/22/2026", "title": "ASA Server Patch Notes"}

        # 1) 首次检测只记录基线，不推送
        queue.append([dino("v104.12"), disc("v104.12"), forum("v104.5")])
        r1 = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60}, save_state=True))
        assert sorted(r1["baseline"]) == ["dinoindex", "discord", "survivetheark-forum"] and not r1["changes"] and not pushed, r1
        assert (tmp / "ark_update_state.json").is_file()

        # 2) 版本没变，不推送
        queue.append([dino("v104.12"), disc("v104.12"), forum("v104.5")])
        r2 = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60}, save_state=True))
        assert not r2["changes"] and not pushed, r2

        # 3) 检测到新版本：dinoindex + Discord 同时报同一版本 -> 合并成一条群消息（不会发两条）
        queue.append([dino("v104.13", "2026-12-26"), disc("v104.13")])
        r3 = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "lang": "en"}, save_state=True))
        assert len(r3["changes"]) == 1 and r3["pushed"] is True and len(pushed) == 1, (r3, pushed)
        assert pushed[0][0] == ark_groups, pushed  # 只发到「更新公告推送群号」里设置的群
        msg = pushed[0][1]
        assert "方舟" in msg and "v104.13" in msg and "Discord" in msg and "dinoindex" not in msg, msg
        assert "Fixed a crash" in msg and "Fixed a server crash" not in msg, msg

        # 4) 后面的论坛源再报同一个 v104.13 -> 去重，不再重复发群
        queue.append([dino("v104.13", "2026-12-26"), forum("v104.13")])
        r4 = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60}, save_state=True))
        assert not r4["changes"] and len(pushed) == 1, (r4, pushed)

        # 4.1) 没设置「更新公告推送群号」：检测到更新也不发群（不会回退到机器人绑定群），并记下原因
        queue.append([dino("v104.16", "2026-12-26")])
        r4b = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "group_ids": []}, save_state=True))
        assert len(r4b["changes"]) == 1 and r4b["pushed"] is False and len(pushed) == 1, (r4b, pushed)
        assert "群号" in w.last_error, w.last_error

        # 5) 临时检测（save_state=False / push=False）不落盘、不发群
        queue.append([dino("v104.14", "2026-12-27")])
        before = (tmp / "ark_update_state.json").read_text(encoding="utf-8")
        r5 = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60}, push=False, save_state=False))
        assert r5["changes"] and not r5["pushed"] and len(pushed) == 1, r5
        assert (tmp / "ark_update_state.json").read_text(encoding="utf-8") == before

        # 6) 消息格式：SteamCMD 构建号、论坛
        text = botmod.ArkUpdateWatcher.format_changes([
            {"source": "steamcmd-build", "buildid": "12345678"},
            {"source": "survivetheark-forum", "network_version": "v104.5", "first_entry": "v104.5 - Major - 12/22/2026"},
        ])
        assert "12345678" in text and "官方论坛" not in text and "v104.5" not in text, text

        # 6.1) 中文翻译：用内置词库翻译名称 + 固定句式；可切换原文/中文
        demo = ("【方舟：生存飞升 · 更新公告】最新版本（测试消息）\n"
                "◆ dinoindex 补丁追踪：v104.12 · Minor version for Servers（2026-12-24）\n"
                "  · Fixed a client crash when loading into a second map (Caused by Winter Wonderland Mod. Please update your servers)\n"
                "  · Increased the number of Potions produced per brew at the Potion Station.\n"
                "  · Potion of Featherfall\n"
                "  · Potion of Springstep\n"
                "◆ 官方论坛 Server 帖：v104.5 · v104.5 - Major version for Servers and Clients - 12/22/2026")
        tr = botmod.translate_ark_text(demo)
        for expect in ("服务器小版本更新", "修复了加载第二张地图时客户端崩溃的问题", "冬季仙境模组", "请更新你的服务器",
                       "提高了在药剂站每次酿造产出的药剂数量", "缓降药剂", "跃步药剂", "服务器与客户端大版本更新"):
            assert expect in tr, (expect, tr)
        for gone in ("Featherfall", "Springstep", "Caused by", "Minor version", "Fixed a client crash"):
            assert gone not in tr, (gone, tr)
        assert "\n  · 缓降药剂\n  · 跃步药剂\n" in tr, tr
        tr2 = botmod.translate_ark_text("Ragnarok / Aberration plus Metal Armor, Assault Rifle, Tek Foundation and Cerberax boss Dragon")
        assert "仙境" in tr2 and "畸变" in tr2 and "金属甲" in tr2 and "突击步枪" in tr2 and "泰克地基" in tr2 and "三相狱犬" in tr2 and "喷火龙" in tr2, tr2
        # 语言开关：lang=en 发原文，lang=zh 发中文
        queue.append([dino("v104.15", "2026-12-27")])
        r6a = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "lang": "zh"}, save_state=False))
        assert r6a["pushed"] is True and "服务器小版本更新" in r6a["message"] or "v104.15" in r6a["message"], r6a
        queue.append([dino("v104.15", "2026-12-27")])
        r6b = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "lang": "en"}, save_state=False))
        assert r6b["message"] and "Hotfix" in r6b["message"] and "Fixed a server crash" in r6b["message"], r6b["message"]
        assert "修复了" not in r6b["message"], r6b["message"]

        # 7) 测试按钮：把各源当前最新版本直接发群（标记测试消息），不依赖是否有新版本变化；发不出去要报错
        n_before = len(pushed)
        queue.append([dino("v104.14", "2026-12-27"), forum("v104.5"), disc("v104.14")])
        r6 = asyncio.run(w.send_latest_notice(cfg={"enabled": True, "interval_sec": 60}))
        assert r6["ok"] is True and r6["summary"] and len(pushed) == n_before + 1, (r6, pushed)
        assert pushed[-1][0] == ark_groups, pushed
        sent = pushed[-1][1]
        assert "测试消息" in sent and "v104.14" in sent and "v104.5" not in sent and sent.count("◆") == 1, sent
        queue.append([{"source": "dinoindex", "ok": False, "error": "HTTP 503"},
                      {"source": "survivetheark-forum", "ok": False, "error": "timeout"}])
        r7 = asyncio.run(w.send_latest_notice(cfg={"enabled": True, "interval_sec": 60}))
        assert r7["ok"] is False and "没有获取到更新公告内容" in r7.get("error", ""), r7

        async def fail_send(group_ids, text="", image=None, at_qq=None):
            return {"ok": False, "sent": [], "failed": list(group_ids), "error": "发送失败"}

        old_send = bridge.send_groups
        bridge.send_groups = fail_send
        try:
            queue.append([dino("v104.14", "2026-12-27")])
            r8 = asyncio.run(w.send_latest_notice(cfg={"enabled": True, "interval_sec": 60}))
            assert r8["ok"] is False and "发群失败" in r8.get("error", ""), r8
        finally:
            bridge.send_groups = old_send
        # 8) arkbaike 免 Token 镜像（含冬季仙境 MOD 更新）+ dinoindex 新页面结构 + Discord MOD 版本号
        ncfg = botmod.normalize_config({"ark_update": {}})["ark_update"]
        assert ncfg["use_arkbaike"] is True and ncfg["discord_channel_id"] == "1319488362159276064", ncfg
        legacy_ncfg = botmod.normalize_config({"ark_update": {"discord_channel_id": "735188487615283232"}})["ark_update"]
        assert legacy_ncfg["discord_channel_id"] == "1319488362159276064", legacy_ncfg
        custom_ncfg = botmod.normalize_config({"ark_update": {"discord_channel_id": "123456789012345678"}})["ark_update"]
        assert custom_ncfg["discord_channel_id"] == "123456789012345678"

        assert botmod.ArkUpdateWatcher._match_discord_patch(
            "Winter Wonderland Mod Update - v66\n- Increased Jolly Stone spawns") == ("v66", "Winter Wonderland Mod Update - v66")
        dm = botmod.ArkUpdateWatcher._match_discord_patch("v104.13 - Minor version for Servers\n- Fixed a crash")
        assert dm and dm[0] == "v104.13", dm

        new_di_html = """
        <html><body>
        <aside class="pt-status behind"><strong>Observed server build v104.13</strong></aside>
        <div id="patchList">
          <details class="pt-record" id="patch-v104-12-2026-12-24" data-patch-card data-platforms="Server" open>
           <summary><div class="pt-summary">
             <div class="pt-build"><strong>v104.12</strong><small class="pt-latest">Latest</small></div>
             <div class="pt-title"><b>Minor version for Servers</b><span>Server</span></div>
             <div class="pt-date"><time datetime="2026-12-24">Dec 24, 2026</time><span>29 changes</span></div>
           </div></summary>
           <div class="pt-content"><ul>
             <li><span class="pt-tag">Bug fixes</span><span class="pt-line">Fixed a client crash when loading into a second map (Caused by Winter Wonderland Mod. Please update your servers)</span></li>
             <li><span class="pt-tag">Gameplay</span><span class="pt-line">Increased the number of Potions produced per brew at the Potion Station.</span></li>
           </ul></div>
          </details>
        </div></body></html>
        """
        fixture = json.loads((ROOT / "tests" / "fixtures" / "arkbaike_patch_sample.json").read_text(encoding="utf-8"))

        async def fake_text_html(url, headers=None, timeout=30):
            if "dinoindex" in url:
                return new_di_html
            if "arkbaike.com" in url:
                return json.dumps(fixture, ensure_ascii=False)
            raise RuntimeError("unexpected url " + url)

        old_ft = w._fetch_text
        w._fetch_text = fake_text_html
        try:
            di = asyncio.run(w._fetch_dinoindex())
            assert di["ok"] and di["version"] == "v104.12" and di["date"] == "2026-12-24", di
            assert "Minor version for Servers" in (di["kind"] or "") and di["observed_server_build"] == "v104.13", di
            assert len(di["bullets"]) == 2 and "Winter Wonderland Mod" in di["bullets"][0], di
            ab = asyncio.run(w._fetch_arkbaike())
            assert ab["ok"] and ab["version"] == "v66" and len(ab["items"]) >= 2, ab
            top_it = ab["items"][0]
            assert top_it["title_zh"] == "冬季仙境 Mod 更新 - v66" and top_it["is_mod"] is True, top_it
            assert top_it["bullets_zh"] and not top_it["bullets_zh"][0].startswith("-"), top_it
            assert ab["items"][1]["version"] == "v104.12" and ab["items"][1]["is_mod"] is False, ab["items"][1]
        finally:
            w._fetch_text = old_ft

        def ab_wrap(items):
            return {"source": "arkbaike", "ok": True, "key": items[0]["id"], "version": items[0]["version"],
                    "kind": items[0]["kind"], "title_zh": items[0]["title_zh"], "items": items}

        base_items = fixture_to_items = [
            dict(top_it),
            dict(ab["items"][1]),
        ]
        n_pushed0 = len(pushed)
        # 首次接入 arkbaike：只记基线不刷历史（哪怕里面有冬季仙境 v66）
        queue.append([ab_wrap(base_items)])
        ra = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60}, save_state=True))
        assert ra["baseline"] == ["arkbaike"] and not ra["changes"] and len(pushed) == n_pushed0, ra
        # 内容不变：不推送
        queue.append([ab_wrap(base_items)])
        rb = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60}, save_state=True))
        assert not rb["changes"] and len(pushed) == n_pushed0, rb

        # 同一个检测间隔内连出 2 条新补丁（一条本体服务器 v104.13 + 一条冬季仙境 MOD v67）：两条都要推出来，按时间顺序
        new_srv = {
            "source": "arkbaike", "id": "1999999999999999901", "key": "1999999999999999901", "ok": True,
            "version": "v104.25", "kind": "server", "is_mod": False,
            "title_zh": "v104.25 - 服务器端小版本", "title_en": "v104.25 - Minor version for Servers",
            "bullets_zh": ["修复了若干服务器崩溃问题"], "bullets_en": ["Fixed several server crashes"],
            "date": "2026-12-29", "timestamp": "2026-12-29T01:00:00+00:00", "url": "https://arkbaike.com/patches",
        }
        new_mod = {
            "source": "arkbaike", "id": "1999999999999999902", "key": "1999999999999999902", "ok": True,
            "version": "v67", "kind": "patch", "is_mod": True,
            "title_zh": "冬季仙境 Mod 更新 - v67", "title_en": "Winter Wonderland Mod Update - v67",
            "bullets_zh": ["- Jolly Stone 陆军飞艇刷新率调整为 60%"], "bullets_en": ["- Increased Jolly Stone spawns to 60%"],
            "date": "2026-12-29", "timestamp": "2026-12-29T02:00:00+00:00", "url": "https://arkbaike.com/patches",
        }
        queue.append([ab_wrap([new_mod, new_srv] + base_items)])
        rc = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "lang": "zh"}, save_state=True))
        assert rc["pushed"] is True and len(pushed) == n_pushed0 + 1, (rc, len(pushed))
        cm = pushed[-1][1]
        assert "官方 MOD 更新：冬季仙境 Mod 更新 - v67" in cm and "Jolly Stone 陆军飞艇刷新率调整为 60%" in cm, cm
        assert "Jolly 石头" not in cm, cm
        assert "修复了若干服务器崩溃问题" in cm and cm.index("v104.25") < cm.index("v67"), cm

        # 后面的论坛源再报同一个本体 v104.25 -> 跨源去重不再发
        queue.append([forum("v104.25")])
        rd = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60}, save_state=True))
        assert not rd["changes"] and len(pushed) == n_pushed0 + 1, rd

        # lang=en 时 arkbaike 发英文原文（title_en / bullets_en）
        new_mod2 = dict(new_mod, id="1999999999999999903", key="1999999999999999903", version="v68",
                        title_zh="冬季仙境 Mod 更新 - v68", title_en="Winter Wonderland Mod Update - v68")
        queue.append([ab_wrap([new_mod2, new_mod, new_srv] + base_items)])
        re_en = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "lang": "en"}, save_state=True))
        assert re_en["pushed"] is True and "Winter Wonderland Mod Update - v68" in re_en["message"], re_en
        assert "冬季仙境 Mod 更新 - v68" not in re_en["message"] and "Increased Jolly Stone spawns to 60%" in re_en["message"], re_en["message"]

        # 发群失败时不推进 arkbaike 已见状态，下轮自动重试
        bridge.send_groups = fail_send
        try:
            fail_item = dict(new_srv, id="1999999999999999904", key="1999999999999999904", version="v104.26", title_zh="v104.26 - 服务器端小版本")
            queue.append([ab_wrap([fail_item, new_mod2, new_mod, new_srv] + base_items)])
            rf1 = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "lang": "zh"}, save_state=True))
            assert rf1["pushed"] is False and rf1["changes"], rf1
        finally:
            bridge.send_groups = fake_send
        queue.append([ab_wrap([fail_item, new_mod2, new_mod, new_srv] + base_items)])
        rf2 = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "lang": "zh"}, save_state=True))
        assert rf2["pushed"] is True and "v104.26" in rf2["message"], rf2

        # 群里问「更新公告」时展开 arkbaike 最新两条（直接能看到最新 MOD 补丁与本体补丁）
        queue.append([ab_wrap([fail_item, new_mod2, new_mod, new_srv] + base_items)])
        latest_txt = asyncio.run(w.build_latest_message(cfg={"lang": "zh"}))
        assert "最新版本" in latest_txt and fail_item["title_zh"] in latest_txt and new_mod2["title_zh"] in latest_txt, latest_txt

        # 9) 跨源大重复合并 + 无论坛帖 + 药水短列表折叠 + 精确名称汉化（不猜缩写）
        assert botmod.ArkUpdateWatcher.localize_patch_names("Yutyrannus") == "羽暴龙"
        assert botmod.ArkUpdateWatcher.localize_patch_names("冬季仙境 Yuty 生成覆盖") == "冬季仙境 Yuty 生成覆盖"
        assert botmod.ArkUpdateWatcher.localize_patch_names("Jolly Stone 陆军飞艇") == "Jolly Stone 陆军飞艇"
        assert botmod.ArkUpdateWatcher.localize_patch_names("Dragontopia 上的 Winter Wonderland Mod 更新") == "龙国上的冬季仙境模组更新"
        merged_demo = botmod.ArkUpdateWatcher.format_changes([
            fixture_to_items[0], fixture_to_items[1],
            {"source": "dinoindex", "ok": True, "version": "v104.12", "date": "2026-12-24", "kind": "服务器小版本更新",
             "bullets": ["修复了加载第二张地图时客户端崩溃的问题", "羽落药水", "春步药水"], "observed_server_build": "v104.13"},
            forum("v104.5"),
        ], lang="zh")
        assert merged_demo.count("◆") == 2, merged_demo
        assert "dinoindex" not in merged_demo and "v104.5" not in merged_demo, merged_demo
        assert "羽落药水、春步药水" in merged_demo and merged_demo.count("羽落药水") == 1, merged_demo
        assert "龙国" in merged_demo and "Dragontopia" not in merged_demo, merged_demo
        assert "官服实际构建" not in merged_demo and "arkbaike.com" not in merged_demo and "更新服务器前请" not in merged_demo, merged_demo

        # 手动「更新公告」/测试推送：混入 dinoindex 与 forum 后只发 1 条 MOD + 1 条本体（2 个标题），不重复、无 v104.5 论坛帖
        n_before2 = len(pushed)
        queue.append([ab_wrap(base_items),
                      {"source": "dinoindex", "ok": True, "key": "v104.12|2026-12-24", "version": "v104.12",
                       "date": "2026-12-24", "kind": "Minor", "bullets": ["Fixed a crash"], "observed_server_build": "v104.13"},
                      forum("v104.5")])
        rman = asyncio.run(w.send_latest_notice(cfg={"enabled": True, "interval_sec": 60, "lang": "zh"}))
        assert rman["ok"] is True and len(pushed) == n_before2 + 1, rman
        sm = pushed[-1][1]
        assert sm.count("◆") == 2 and "冬季仙境 Mod 更新 - v66" in sm and "v104.12 - 服务器端小版本" in sm, sm
        assert "dinoindex" not in sm and "v104.5" not in sm and "羽落药水、春步药水、水呼吸药水、变形药水、遮蔽迷雾药水" in sm, sm
        assert "官服实际构建" not in sm and "arkbaike.com" not in sm and "更新服务器前请" not in sm, sm

        # 纯论坛帖变化只推进基线、不发群
        f_base_q = [forum("v104.5")]
        queue.append(f_base_q)
        asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "group_ids": ark_groups}, save_state=True))
        n_f = len(pushed)
        queue.append([forum("v104.6")])
        rf_only = asyncio.run(w.check_once(cfg={"enabled": True, "interval_sec": 60, "group_ids": ark_groups}, save_state=True))
        assert not rf_only["pushed"] and not rf_only["message"] and len(pushed) == n_f, rf_only

        print("[ok] ARK 更新公告监测单测：基线/变化检测/同版本去重/群消息格式/临时检测/手动发最新公告/arkbaike MOD补丁/dinoindex新结构/跨源合并瘦身/精确名称汉化 均正常")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_hanhua_update_unit() -> None:
    """民间汉化补丁飞书监控：解析文案逐字一致、基线不推、新版本推送群隔离、失败重试、测试推送不改基线。"""
    fixture_path = ROOT / "tests" / "fixtures" / "feishu_hanhua_sample.html"
    html0 = fixture_path.read_text(encoding="utf-8")
    expected_msg = (
        "汉化补丁文件更新日志：V10.3.1  2038年12月2日\n"
        "- 新增: 龙族部分技能名称的翻译。\n"
        "- 新增: 2026圣诞节活动的翻译。\n"
        "- 新增: 高棘龙图鉴的翻译。\n"
        "- 新增: 补一些龙国毅力的翻译。\n"
        "- 新增: 补齐之前没有翻译的鲍勃笔记翻译。\n"
        "- 调整: 稍微调整之前的部分翻译。\n"
        "- 修正: 修正棘弹龙蛋翻译错误。\n"
        "更新文件：https://my.feishu.cn/wiki/ZipZwbSwZipThMkiFrHcibeCn6e"
    )
    parsed = botmod.parse_hanhua_changelog(html0)
    assert parsed["latest"]["version"] == "V10.3.1" and parsed["latest"]["date"] == "2038年12月2日", parsed["latest"]
    assert parsed["message"] == expected_msg, parsed["message"]
    # 自定义更新文件链接时替换末尾链接
    p2 = botmod.parse_hanhua_changelog(html0, "https://example.com/dl")
    assert p2["message"].endswith("\n更新文件：https://example.com/dl")

    # 配置默认值与归一化
    d0 = botmod.normalize_config({})["hanhua_update"]
    assert d0["enabled"] is False and d0["interval_sec"] == 300 and d0["group_ids"] == []
    assert d0["log_url"] == botmod.HANHUA_DEFAULT_LOG_URL and d0["file_url"] == botmod.HANHUA_DEFAULT_FILE_URL
    hn = botmod.normalize_config({"hanhua_update": {
        "enabled": True, "interval_sec": 5, "group_ids": "555001，555002, 555001 555003"}})["hanhua_update"]
    assert hn["enabled"] is True and hn["interval_sec"] == 30 and hn["group_ids"] == [555001, 555002, 555003], hn

    tmp = Path(tempfile.mkdtemp(prefix="crosschat_hanhua_"))
    try:
        bridge = botmod.Bridge(tmp / "config.json", botmod.normalize_config({
            "hanhua_update": {"enabled": True, "interval_sec": 60, "group_ids": [555001, 555002]},
            "ark_update": {"group_ids": [999999]},
        }))
        w = botmod.HanHuaUpdateWatcher(bridge)
        pushed = []
        state = {"html": html0, "fail": False}

        async def fake_fetch(url, timeout=35):
            return state["html"]

        async def fake_send(group_ids, text="", image=None, at_qq=None):
            if state["fail"]:
                return {"ok": False, "sent": [], "failed": list(group_ids), "error": "模拟发群失败"}
            pushed.append((list(group_ids), text))
            return {"ok": True, "sent": list(group_ids), "failed": [], "error": ""}

        w._fetch_text = fake_fetch
        bridge.send_groups = fake_send

        # 1) 首次只记基线，不发群
        r1 = asyncio.run(w.check_once())
        assert r1["baseline"] is True and r1["pushed"] is False and not pushed, r1
        assert (tmp / "hanhua_update_state.json").is_file()

        # 2) 版本未变不推送
        r2 = asyncio.run(w.check_once())
        assert r2["changed"] is False and r2["pushed"] is False and not pushed, r2

        # 3) 出现新版本 -> 只推送到 hanhua_update.group_ids，严格按参考文案格式
        state["html"] = html0.replace("V10.3.1", "V10.3.2")
        r3 = asyncio.run(w.check_once())
        assert r3["changed"] is True and r3["pushed"] is True and len(pushed) == 1, (r3, pushed)
        assert pushed[0][0] == [555001, 555002] and 999999 not in pushed[0][0]
        assert pushed[0][1] == expected_msg.replace("V10.3.1", "V10.3.2"), pushed[0][1]

        # 4) 发群失败不更新基线，下一轮自动重试成功
        state["html"] = html0.replace("V10.3.1", "V10.3.3")
        state["fail"] = True
        r4 = asyncio.run(w.check_once())
        assert r4["pushed"] is False and r4["error"] and len(pushed) == 1, r4
        state["fail"] = False
        r5 = asyncio.run(w.check_once())
        assert r5["pushed"] is True and len(pushed) == 2 and "V10.3.3" in pushed[1][1], (r5, pushed)

        # 5) 测试推送：用草稿群号覆盖发送，不改基线、不受 enabled=False 影响
        state["html"] = html0
        before_state = (tmp / "hanhua_update_state.json").read_text(encoding="utf-8")
        r6 = asyncio.run(w.send_latest_notice({"enabled": False, "group_ids": [777001]}))
        assert r6["ok"] is True and pushed[-1][0] == [777001] and "V10.3.1" in pushed[-1][1], (r6, pushed)
        assert (tmp / "hanhua_update_state.json").read_text(encoding="utf-8") == before_state

        # 6) 未设置群号时测试推送返回明确错误
        r7 = asyncio.run(w.send_latest_notice({"group_ids": []}))
        assert r7["ok"] is False and "群号" in r7["error"], r7
        print("[ok] 民间汉化补丁监控单测：飞书解析文案/基线/群隔离/失败重试/测试推送不改基线 均正常")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_discover_roots_unit() -> None:
    """自动寻找服务器路径：开服器 userconfig.json / *.profile / 日志路径反推 / 误认过滤 / 找不到时提示。"""
    import os
    import shutil
    tmp = Path(tempfile.mkdtemp(prefix="cc_discover_unit_"))
    old_drives = botmod._fixed_drive_roots
    old_local = os.environ.get("LOCALAPPDATA")
    try:
        asm = tmp / "asmdata"
        s1 = asm / "Servers" / "Server1"
        (s1 / "ShooterGame" / "Binaries" / "Win64" / "ArkApi").mkdir(parents=True)
        s2 = asm / "Servers" / "Server2"
        (s2 / "ShooterGame" / "Binaries" / "Win64").mkdir(parents=True)
        (s2 / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe").write_bytes(b"MZ")
        fake_game = tmp / "OtherGame" / "live"
        (fake_game / "ShooterGame" / "Binaries" / "Win64").mkdir(parents=True)
        prog = tmp / "方舟飞升开服器1.2版本"
        prof = asm / "Profiles"
        prof.mkdir(parents=True)
        custom = tmp / "elif" / "CustomMap"
        (custom / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        (custom / "ShooterGame" / "Binaries" / "Win64").mkdir(parents=True)
        (prof / "CustomMap.profile").write_text(
            json.dumps({"InstallDirectory": str(custom)}, ensure_ascii=False), encoding="utf-8")
        (prof / "IniStyle.profile").write_text("InstallDirectory = " + str(custom) + chr(10), encoding="utf-8")
        prog.mkdir(parents=True)
        (prog / "userconfig.json").write_text(
            json.dumps({"ConfigDirectory": str(prof), "DataDir": str(asm)}, ensure_ascii=False), encoding="utf-8")

        res = botmod.discover_server_roots(str(prog), {})
        assert res["ok"] and res["best"] == str(asm / "Servers"), res
        names = sorted(x["name"] for x in res["instances"])
        assert names == ["CustomMap", "Server1", "Server2"], names
        roots = {r["path"]: r for r in res["roots"]}
        assert roots[str(asm / "Servers")]["instances"] == ["Server1", "Server2"], roots
        assert roots[str(asm / "Servers")]["arkapi"] == 1
        assert str(custom.parent) in roots, "profile 里的 InstallDirectory 也要能找到"
        assert all("OtherGame" not in x["path"] for x in res["instances"]), "非方舟目录不能误认"

        res2 = botmod.discover_server_roots(str(s1), {})
        assert res2["best"] == str(asm / "Servers"), res2["best"]

        res3 = botmod.discover_server_roots("", {"maps": [{
            "name": "Server2", "log": str(s2 / "ShooterGame" / "Saved" / "Logs" / "ShooterGame.log")}]})
        assert res3["best"] == str(asm / "Servers"), res3["best"]

        empty = tmp / "空目录"
        empty.mkdir()
        empty_local = tmp / "empty_localappdata"
        empty_local.mkdir()
        botmod._fixed_drive_roots = lambda: []
        os.environ["LOCALAPPDATA"] = str(empty_local)
        res4 = botmod.discover_server_roots(str(empty), {})
        assert res4["ok"] is False and res4["best"] == "" and res4["instances"] == [], res4
    finally:
        botmod._fixed_drive_roots = old_drives
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] 自动寻找服务器路径单测：开服器配置/Profiles/日志反推/过滤非方舟目录/找不到不报错")


def test_started_and_autostart_unit() -> None:
    """开服提醒日志标记 / 自动开服监控配置规范化 / 日志路径自动推导 单元测试。"""
    import os
    # 开服日志标记与 UTC 时间戳
    now = time.time()
    line = ark_log_line(now, "Server has completed startup and is now advertising for join. (17.05GB Mem)")
    age = botmod.log_line_age_seconds(line)
    assert age is not None and -2 <= age <= 5, age
    old = ark_log_line(now - 7200, "Server has completed startup and is now advertising for join. (1.0GB Mem)")
    assert botmod.log_line_age_seconds(old) >= 7000
    assert botmod.log_line_age_seconds("no timestamp line") is None
    assert botmod.log_line_age_seconds("[2026.99.99-99.99.99:999][  1]x") is None
    assert botmod.RE_SERVER_ADVERTISING_LINE.search(line)
    assert not botmod.RE_SERVER_ADVERTISING_LINE.search("[2026.12.26-15.51.58:336][440]ServerPerf: fps=30.2")
    m = botmod.RE_SERVER_STARTED_LINE.search('[2026.12.26-15.38.17:412][  9]Server: "333测试" has successfully started!')
    assert m and m.group("name") == "333测试", m
    # 配置规范化
    cfg = botmod.normalize_config({
        "auto_start": {"enabled": True, "base_url": "http://1.2.3.4:8080/", "key": " 666 ",
                       "interval_sec": 1, "start_cooldown_sec": -5, "request_timeout_sec": 999,
                       "only_names": "JT, WE，MJ"},
        "features": {"server_started": False, "server_started_max_age_sec": 1},
    })
    a = cfg["auto_start"]
    assert a["enabled"] is True and a["base_url"] == "http://1.2.3.4:8080" and a["key"] == "666", a
    assert a["interval_sec"] == 2 and a["start_cooldown_sec"] == 0 and a["request_timeout_sec"] == 60, a
    assert a["only_names"] == ["JT", "WE", "MJ"], a
    assert cfg["features"]["server_started"] is False and cfg["features"]["server_started_max_age_sec"] == 30, cfg["features"]
    d = botmod.normalize_config({})
    assert d["auto_start"]["enabled"] is False and d["features"]["server_started"] is True
    assert d["auto_start"]["base_url"] == "" and d["auto_start"]["key"] == "" and d["auto_start"]["interval_sec"] == 10
    assert d["templates"]["server_started"] == "[[{map}]] 服务器已开服，可以进服啦"
    assert d["auto_start"]["mode"] == "local" and d["auto_start"]["notify_group"] is True
    assert botmod.normalize_config({"auto_start": {"mode": "  LOCAL ", "notify_group": False}})["auto_start"]["mode"] == "local"
    assert botmod.normalize_config({"auto_start": {"mode": "乱填"}})["auto_start"]["mode"] == "local"
    # 旧版「自动」模式迁移为本机检测；旧版写死的示例面板地址/密码自动清空，必须用户自己填写
    legacy = botmod.normalize_config({"auto_start": {"mode": "auto", "base_url": "http://192.0.2.1:8080/", "key": "654321"}})["auto_start"]
    assert legacy["mode"] == "local", legacy  # 非 panel 模式只做本机检测，不请求面板接口
    pcfg = botmod.normalize_config({"auto_start": {"mode": "panel", "base_url": " http://my.panel:8080/ ", "key": "secret "}})["auto_start"]
    assert pcfg["mode"] == "panel" and pcfg["base_url"] == "http://my.panel:8080" and pcfg["key"] == "secret", pcfg
    # 用户在面板自己填写并保存的地址/密码（mode=panel/local）绝不能被当成旧版默认值清空
    keep = botmod.normalize_config({"auto_start": {"mode": "panel", "base_url": "http://192.0.2.1:8080",
                                                    "key": "654321"}})["auto_start"]
    assert keep["mode"] == "panel" and keep["base_url"] == "http://192.0.2.1:8080" and keep["key"] == "654321", keep
    keep_local = botmod.normalize_config({"auto_start": {"mode": "local", "base_url": "http://192.0.2.1:8080",
                                                          "key": "654321"}})["auto_start"]
    assert keep_local["base_url"] == "http://192.0.2.1:8080" and keep_local["key"] == "654321", keep_local
    assert not botmod.normalize_config({"auto_start": {"notify_group": False}})["auto_start"]["notify_group"]
    assert d["templates"]["server_stopped"].startswith("[[{map}]] 服务器已停止运行")
    assert d["features"]["dino_killed_by_tribe"] is False
    assert botmod.normalize_config({"features": {"dino_killed_by_tribe": 1}})["features"]["dino_killed_by_tribe"] is True
    assert d["features"]["tame_show_tribe"] is False
    assert botmod.normalize_config({"features": {"tame_show_tribe": 1}})["features"]["tame_show_tribe"] is True
    assert d["templates"]["dino_killed"] == "[[{map}]] {owner}的{dino} - Lvl {level} 被 {killer} - Lvl {killer_level} 击杀了"
    # 存档备份配置规范化 + 自动删除只删本程序命名的过期 CrossChat_*.ark
    assert d["save_backup"] == {"enabled": False, "dir": "", "auto_delete_enabled": False,
                                "keep_days": 7, "wait_seconds": 1}
    sb_cfg = botmod.normalize_config({"save_backup": {
        "enabled": True, "dir": " D:\\bak ", "auto_delete_enabled": 1, "keep_days": 0, "wait_seconds": 999,
    }})["save_backup"]
    assert sb_cfg["enabled"] is True and sb_cfg["dir"] == "D:\\bak" and sb_cfg["auto_delete_enabled"] is True, sb_cfg
    assert sb_cfg["keep_days"] == 1 and sb_cfg["wait_seconds"] == 60, sb_cfg
    btmp = Path(tempfile.mkdtemp(prefix="cc_bak_"))
    try:
        broot = btmp / botmod.SAVE_BACKUP_SUBDIR / "Server2"
        broot.mkdir(parents=True)
        bnow = time.time()
        b_old = broot / f"CrossChat_Astraeos_WP_{time.strftime('%Y%m%d-%H%M%S', time.localtime(bnow - 3 * 86400))}.ark"
        b_new = broot / f"CrossChat_Astraeos_WP_{time.strftime('%Y%m%d-%H%M%S', time.localtime(bnow - 60))}.ark"
        b_old.write_bytes(b"old")
        b_new.write_bytes(b"new")
        b_foreign = [broot / nm for nm in (
            "Astraeos_WP.ark", "Astraeos_WP_26.12.2026_16.23.18.arkrbf",
            f"OtherTool_{time.strftime('%Y%m%d-%H%M%S', time.localtime(bnow - 3 * 86400))}.ark",
            f"CrossChat_{time.strftime('%Y%m%d-%H%M%S', time.localtime(bnow - 3 * 86400))}.ark",
            "CrossChat_manual.ark",
        )]
        for p in b_foreign:
            p.write_bytes(b"foreign")
        removed = botmod.cleanup_old_save_backups(btmp / botmod.SAVE_BACKUP_SUBDIR, 1, now=bnow)
        assert removed == [str(b_old)], removed
        assert not b_old.exists() and b_new.exists()
        for p in b_foreign:
            assert p.exists(), f"不应删除非本程序自动备份: {p.name}"
    finally:
        shutil.rmtree(btmp, ignore_errors=True)
    # 本机检测：状态判定语义（红/绿/黄）
    ltmp = Path(tempfile.mkdtemp(prefix="cc_local_"))
    try:
        lin = ltmp / "asm" / "Servers" / "Server7"
        llog = lin / "ShooterGame" / "Saved" / "Logs" / "ShooterGame.log"
        (lin / "ShooterGame" / "Binaries" / "Win64").mkdir(parents=True)
        llog.parent.mkdir(parents=True)
        lexe = str(lin / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe")
        exe_key = botmod._norm_path_key(lexe)
        # 没有进程 → 红（Stopped）
        assert botmod.local_instance_status(str(lin), [])[0] == "Stopped"
        # 进程在、没有日志 → 黄（启动中）
        assert botmod.local_instance_status(str(lin), [exe_key])[0] == "Initializing"
        llog.write_text("[2026.12.26-15.38.11:616][  0]Log file open, 12/26/26 23:38:11\n"
                        "[2026.12.26-15.40.37:427][237]Server has completed startup and is now advertising for join. (17GB Mem)\n",
                        encoding="utf-8")
        assert botmod.local_instance_status(str(lin), [exe_key])[0] == "Running"
        # 旧日志里的 advertising 出现在新的 Log file open 之前 → 不算本次运行，仍是启动中
        with open(llog, "a", encoding="utf-8") as fh:
            fh.write("[2026.12.26-17.00.00:000][  0]Log file open, 12/27/26 01:00:00\n[2026.12.26-17.00.01:000][  1]LogMemory\n")
        assert botmod.local_instance_status(str(lin), [exe_key])[0] == "Initializing"
        with open(llog, "a", encoding="utf-8") as fh:
            fh.write("[2026.12.26-17.02.00:000][900]LogExit: Executing StaticShutdown\n")
        assert botmod.local_instance_status(str(lin), [exe_key])[0] == "Stopping"
        # 开服器 profile（同级 Profiles 目录）+ servers_root 扫描 + 地图别名合并
        (ltmp / "asm" / "Profiles").mkdir(parents=True)
        (ltmp / "asm" / "Profiles" / "abc.profile").write_text(json.dumps({
            "ProfileID": "abc", "ProfileName": "测试", "InstallDirectory": str(lin), "ServerMap": "Astraeos_WP",
        }, ensure_ascii=False), encoding="utf-8")
        lcfg = botmod.normalize_config({"servers_root": str(ltmp / "asm" / "Servers"),
                                        "maps": [{"name": "Server7", "alias": "龙域", "log": str(llog), "enabled": True}]})
        insts = botmod.list_local_instances(lcfg)
        assert len(insts) == 1, insts
        it = insts[0]
        assert it["name"] == "龙域" and it["profile_id"] == "abc" and it["profile_name"] == "测试", it
        assert "测试" in it["aliases"] and "Server7" in it["aliases"] and "Server7" == it["map_name"], it
        # 仅按日志反推实例目录（没有 servers_root / Profiles 时）
        insts2 = botmod.list_local_instances(botmod.normalize_config({
            "maps": [{"name": "Server7", "alias": "", "log": str(llog), "enabled": True}]}))
        assert len(insts2) == 1 and botmod._norm_path_key(insts2[0]["dir"]) == botmod._norm_path_key(str(lin)), insts2
        assert insts2[0]["name"] == "Server7", insts2
        # 开服器名字识别：asm_profile_lookup 按实例目录索引 profile；display_map 没配显示名时回落 profile 名（JB/WE…）
        lookup = botmod.asm_profile_lookup(str(ltmp / "asm" / "Servers"))
        assert any(v.get("name") == "测试" for v in lookup.values()), lookup
        fake_bridge = type("FB", (), {})()
        fake_bridge.config = lcfg
        assert botmod.Bridge.display_map(fake_bridge, "Server7") == "龙域"
        noalias_cfg = botmod.normalize_config({**lcfg, "maps": [{**lcfg["maps"][0], "alias": ""}]})
        fake_bridge.config = noalias_cfg
        assert botmod.Bridge.display_map(fake_bridge, "Server7") == "测试", botmod.Bridge.display_map(fake_bridge, "Server7")
    finally:
        shutil.rmtree(ltmp, ignore_errors=True)
    # 日志路径自动推导：地图 log 留空时按 servers_root/<地图标识>/ShooterGame/Saved/Logs/ShooterGame.log
    tmp = Path(tempfile.mkdtemp(prefix="cc_logres_"))
    inst = tmp / "Server9" / "ShooterGame"
    logs_dir = inst / "Saved" / "Logs"
    logs_dir.mkdir(parents=True)
    shown = botmod.resolve_map_log({"name": "Server9", "log": ""}, str(tmp))
    assert shown == str(logs_dir / "ShooterGame.log"), shown
    assert botmod.resolve_map_log({"name": "Server9", "log": "X:/custom.log"}, str(tmp)) == "X:/custom.log"
    assert botmod.resolve_map_log({"name": "NoSuch", "log": ""}, str(tmp)) == ""
    assert botmod.resolve_map_log({"name": "Server9", "log": ""}, "") == ""
    # Windows 下日志句柄允许其它进程重命名（模拟 ARK 开服时把旧日志改名备份），且能识别文件已被替换
    logp = logs_dir / "ShooterGame.log"
    logp.write_text("old run line\n", encoding="utf-8")
    f = botmod._open_shared_read(logp)
    try:
        fst = os.fstat(f.fileno())
        os.replace(logp, logs_dir / "ShooterGame-backup-2026.12.26-23.38.11.log")
        logp.write_text("new run line, longer than the old one\n", encoding="utf-8")
        st = os.stat(logp)
        assert st.st_ino and (st.st_dev, st.st_ino) != (fst.st_dev, fst.st_ino), (st, fst)
    finally:
        f.close()
    print("[ok] 开服提醒日志标记 / 自动开服监控配置 / 日志路径推导 / 日志共享打开 单元测试通过")


def test_resource_maps_unit() -> None:
    """资源分布 / 龙刷新密度图：10 张 ASA 地图、/分布 统一查资源与龙、@机器人 省指令词、地图缩写与俗名。"""
    import ark_maps as ammod
    tmp = Path(tempfile.mkdtemp(prefix="cc_maps_unit_"))
    try:
        names = botmod.DinosaurNames()
        cache = tmp / "cache"
        am = ammod.ArkMaps(ROOT / "bridge" / "mapdata", cache, names)
        assert am.available, am.unavailable_reason
        map_names = [m["name"] for m in am.maps]
        assert len(am.maps) == 10, map_names
        assert "瓦尔盖罗" in map_names and "失落之地" in map_names and "星耀" in map_names, map_names
        # 水晶岛 / 峡湾是进化的地图，飞升没有出；失落殖民地已作为失落之地的别名，不再单列
        for gone in ("水晶岛", "峡湾", "瓦盖罗", "失落岛", "失落殖民地"):
            assert gone not in map_names, map_names
        assert not (ROOT / "bridge" / "mapdata" / "resources" / "crystal-isles.json").exists()
        assert not (ROOT / "bridge" / "mapdata" / "resources" / "fjordur.json").exists()
        assert not (ROOT / "bridge" / "mapdata" / "resources" / "lost-island.json").exists()
        assert not (ROOT / "bridge" / "mapdata" / "base" / "lost-island.jpg").exists()
        # 每张图底图与数据文件齐全
        for m in am.maps:
            assert (ROOT / "bridge" / "mapdata" / m["base"]).is_file(), m["base"]
            assert (ROOT / "bridge" / "mapdata" / "spawns" / f"{m['id']}.json").is_file(), m["id"]

        # 不是指令的普通聊天不抢
        assert am.respond("你好 世界") is None
        assert am.respond("今天天气不错") is None
        assert am.respond("资源 黑珍珠") is None
        assert am.respond("地图") is None
        assert am.respond("龙国 水晶") is None          # 没 @ / 没写 分布 时普通聊天不抢
        assert am.respond("地图", force_plain=True)["type"] == "text"

        # ---- 资源分布图：群消息只发一行摘要（不再附换图/同图命令）----
        r = am.respond("/分布 畸变 聚合物")
        assert r["type"] == "image" and r["meta"]["count"] > 1000, r["meta"]
        path = Path(r["file"])
        assert path.is_file() and path.read_bytes()[:2] == b"\xff\xd8", path
        assert r["caption"].startswith("【畸变 · 聚合物】") and "换图" not in r["caption"] and "\n" not in r["caption"], r["caption"]
        assert r["meta"]["id"] == "res_aberration_polymer" and r["meta"]["width"] == ammod.SIZE
        r2 = am.respond("/分布 畸变 聚合物")
        assert r2["meta"]["id"] == r["meta"]["id"] and Path(r2["file"]).samefile(path)
        assert am.respond("分布 仙境 黑珍珠")["meta"]["map_id"] == "ragnarok"   # 不带斜杠、不带 @ 也认
        assert am.respond("/分布 畸变 黑珍珠")["meta"]["count"] > 10
        assert am.respond("/分布 aberration black pearl")["meta"]["res_id"] == "black-pearl"

        # 地图官方名 / 玩家简称 / 拼音缩写
        for q in ("/分布 瓦尔盖罗 聚合物", "/分布 瓦盖罗 聚合物", "/分布 瓦尔 聚合物",
                  "/分布 瓦而 聚合物", "/分布 瓦儿 聚合物", "/分布 瓦盖 聚合物",
                  "/分布 wgl 聚合物", "/分布 valguero 聚合物"):
            assert am.respond(q)["type"] == "image" and am.respond(q)["meta"]["map_id"] == "valguero", q
            assert "瓦尔盖罗" in am.respond(q)["caption"], q
        # 失落之地 = Lost Colony（lost-colony），失落/失落岛/失落殖民地/sld 全部指向它，不再有 Lost Island 绿地图
        for q in ("/分布 失落 水晶", "/分布 失落之地 水晶", "/分布 失落岛 水晶", "/分布 sld 水晶"):
            assert am.respond(q)["type"] == "image" and am.respond(q)["meta"]["map_id"] == "lost-colony", q
            assert "失落之地" in am.respond(q)["caption"], q
        assert am.respond("/分布 失落殖民地 聚合物")["meta"]["map_id"] == "lost-colony"
        assert am.respond("/分布 失落 黑珍珠")["meta"]["map_id"] == "lost-colony"
        # 星耀（繁星，Astraeos）与缩写 xy / fx
        for q in ("/分布 星耀 水晶", "/分布 繁星 水晶", "/分布 xy 水晶", "/分布 fx 黑珍珠", "/分布 astraeos 水晶"):
            assert am.respond(q)["type"] == "image" and am.respond(q)["meta"]["map_id"] == "astraeos", q
        assert am.respond("/分布 gd 金属")["meta"]["map_id"] == "the-island"
        assert am.respond("/分布 gd金属")["meta"]["map_id"] == "the-island"
        assert am.respond("/分布 jt 硫磺")["meta"]["map_id"] == "scorched-earth"
        assert am.respond("/分布 mj 金属")["meta"]["map_id"] == "extinction"
        assert am.respond("/分布 jb 聚合物")["meta"]["map_id"] == "aberration"

        # 珍珠：白珍珠(含硅珍珠) ≠ 黑珍珠
        white = am.respond("/分布 龙国 白珍珠")
        assert white["meta"]["res_id"] == "silica" and "硅珍珠" in white["caption"], white["meta"]
        assert am.respond("/分布 龙国 含硅珍珠")["meta"]["res_id"] == "silica"
        assert am.respond("/分布 龙国 珍珠")["meta"]["res_id"] == "silica"
        black = am.respond("/分布 龙国 黑珍珠")
        assert black["meta"]["res_id"] == "black-pearl" and black["caption"].startswith("【龙之国度 · 黑珍珠】") and "矿簇" in black["caption"], black["caption"]
        assert white["meta"]["id"] != black["meta"]["id"]

        # 树脂：龙之国度 · 树脂（不是红树液）；红树液作为别名仍能查同一张图
        sap = am.respond("/分布 龙国 树脂")
        assert sap["type"] == "image" and sap["meta"]["res_id"] == "red-sap", sap
        assert sap["meta"]["title"] == "龙之国度 · 树脂" and sap["caption"].startswith("【龙之国度 · 树脂】"), sap["caption"]
        assert am.respond("/分布 龙国 红树液")["meta"]["id"] == sap["meta"]["id"]

        # 资源 / 龙 名字同图共存：/分布 统一入口
        assert am.respond("/分布 畸变 金属")["meta"]["res_id"] == "metal"
        assert am.respond("/分布 畸变 富金属")["meta"]["res_id"] == "metal-rich"
        m = am.respond("/分布 龙之国度 聚合物")["meta"]
        assert m["cluster"] is True and m["count"] > 1000, m

        # ---- 龙刷新密度图：仍然用 /分布（不再用 /刷龙）----
        s = am.respond("/分布 畸变 岩龙")
        assert s["type"] == "image" and s["meta"]["kind"] == "spawn", s
        d = s["meta"]["density"]
        assert d["high"] > 0 and d["mid"] > 0 and d["low"] > 0, d
        assert s["meta"]["target"] == "Rock Drake" and s["meta"]["grid"] == ammod.SPAWN_GRID
        assert s["caption"].startswith("【畸变 · 岩龙】刷新密度：红 ") and "换图" not in s["caption"] and "\n" not in s["caption"], s["caption"]
        assert Path(s["file"]).read_bytes()[:2] == b"\xff\xd8"
        s2 = am.respond("/分布 畸变 rock drake")      # 英文名
        assert s2["meta"]["id"] == s["meta"]["id"]
        assert am.respond("/分布 瓦尔盖罗 岩龙")["meta"]["map_id"] == "valguero"
        assert am.respond("/分布 瓦盖 岩龙")["meta"]["map_id"] == "valguero"
        # 变体名不要张冠李戴：畸变没有普通猛龙/精英迅猛龙，只有畸变迅猛龙
        assert am.respond("/分布 畸变 畸变迅猛龙")["meta"]["target"] == "Aberrant Raptor"
        bad = am.respond("/分布 畸变 精英迅猛龙")
        assert bad["type"] == "text" and "没有" in bad["text"], bad
        # 官方 Wiki 叠加后仙境已补入普通精英迅猛龙（Alpha Raptor）刷新点；畸变仍没有，不能拿普通迅猛龙冒充
        s4 = am.respond("/分布 仙境 精英迅猛龙")
        assert s4["type"] == "image" and s4["meta"]["target"] == "Alpha Raptor", s4
        # 地图名取最左出现优先：仙境 畸变迅猛龙 不能把地图误判成龙名里的「畸变」
        s_xj_ab = am.respond("仙境 畸变迅猛龙", force_plain=True)
        assert s_xj_ab["type"] == "text", s_xj_ab
        cr = am.respond("/分布 灭绝 腐化迅猛龙")
        assert cr["type"] == "image" and cr["meta"]["target"] == "Corrupted Raptor", cr

        # 玩家俗称：南巨/南方 = 南方巨兽龙；马纳/玛娜/玛纳/跳跳/玛纳迦尔姆 = 玛纳迦尔姆
        for q_nj in ("灭绝 南巨", "灭绝 南方", "灭绝 南方巨兽", "灭绝 南方巨兽龙"):
            rn = am.respond(q_nj, force_plain=True)
            assert rn["type"] == "image" and rn["meta"]["target"] == "Giganotosaurus" and rn["meta"]["map_id"] == "extinction", (q_nj, rn)
        for q_mg in ("灭绝 马纳", "灭绝 玛娜", "灭绝 玛纳", "灭绝 跳跳", "灭绝 玛纳迦尔姆", "灭绝 玛纳加尔姆"):
            rm_ = am.respond(q_mg, force_plain=True)
            assert rm_["type"] == "image" and rm_["meta"]["target"] == "Managarmr" and "玛纳迦尔姆" in rm_["caption"], (q_mg, rm_)
        assert am.respond("星耀 跳跳", force_plain=True)["meta"]["map_id"] == "astraeos"
        # 灭绝玛纳迦尔姆刷新重心必须在右上雪原坑（lat/lon 对应网格行 i 偏小、列 j 偏大），不能在左下草地
        import json as _json
        sp_ext = _json.loads((ROOT / "bridge" / "mapdata" / "spawns" / "extinction.json").read_text(encoding="utf-8"))["species"]["Managarmr"]["cells"]
        n_grid = 56
        wsum = sum(iv for _j, _i, iv in sp_ext) or 1
        row_avg = sum(j * iv for j, _i, iv in sp_ext) / wsum  # j 为行（y，越小越靠上）
        col_avg = sum(i * iv for _j, i, iv in sp_ext) / wsum  # i 为列（x，越大越靠右）
        assert col_avg > n_grid * 0.6 and row_avg < n_grid * 0.35, (row_avg, col_avg)
        # 玩家简称（龙名缩写，不加首字母判定）：鲨齿 → 鲨齿龙，巨鹰 → 阿根廷巨鹰，高棘/高棘龙 → 高棘龙
        sc = am.respond("/分布 龙国 鲨齿")
        assert sc["type"] == "image" and sc["meta"]["target"] == "Carcharodontosaurus", sc
        assert am.respond("/分布 龙国 鲨齿龙")["meta"]["id"] == sc["meta"]["id"]
        eagle = am.respond("龙国 巨鹰", force_plain=True)
        assert eagle["type"] == "image" and eagle["meta"]["target"] == "Argentavis", eagle
        acro = am.respond("龙国 高棘", force_plain=True)
        assert acro["type"] == "image" and acro["meta"]["target"] == "Acrocanthosaurus" and "高棘龙" in acro["caption"], acro
        assert am.respond("龙国 高棘龙", force_plain=True)["meta"]["id"] == acro["meta"]["id"]
        assert am.respond("龙国 高棘背龙", force_plain=True)["meta"]["id"] == acro["meta"]["id"]
        # 高棘龙（Acrocanthosaurus）和脊背龙（Spino/Spinosaurus）是两种不同的龙，必须严格区分
        # （在两种龙都有的瓦尔盖罗同图测试；龙之国度只有 X-Spino，普通「脊背」不应错配成 X- 或高棘龙）
        for q_sp in ("瓦尔 脊背", "瓦尔 脊背龙", "瓦尔 棘背", "瓦尔 棘背龙", "valguero Spino"):
            sp_r = am.respond(q_sp, force_plain=True)
            assert sp_r["type"] == "image" and sp_r["meta"]["target"] == "Spino", (q_sp, sp_r)
            assert "脊背龙" in sp_r["caption"] and "高棘" not in sp_r["caption"], sp_r["caption"]
        acro_val = am.respond("瓦尔 高棘", force_plain=True)
        assert acro_val["type"] == "image" and acro_val["meta"]["target"] == "Acrocanthosaurus", acro_val
        assert sp_r["meta"]["id"] != acro_val["meta"]["id"]
        dt_sp = am.respond("龙国 脊背", force_plain=True)
        assert dt_sp["type"] == "text", dt_sp  # 龙国没有普通脊背龙，不能拿高棘龙或 X-Spino 冒充
        # 龙和物资不做拼音首字母判定：scl / bp 一律不认成鲨齿龙/白珍珠；地图缩写 gd/jt/mj 仍保留
        for bad_q in ("scl", "龙国 scl"):
            r_bad = am.respond(bad_q, force_plain=True)
            assert r_bad["type"] == "text" and "没有认出来" in r_bad["text"], (bad_q, r_bad)
            r_noat = am.respond("分布 " + bad_q)
            assert r_noat is None or r_noat["type"] == "text", (bad_q, r_noat)
        for bad_q in ("/分布 龙国 bp", "/分布 bp", "/分布 龙国 tre"):
            assert am.respond(bad_q)["type"] == "text", bad_q
        qilin = am.respond("/分布 龙国 麒麟")
        assert qilin["type"] == "image" and qilin["meta"]["kind"] == "spawn", qilin

        # 旧 /刷龙 指令已合并到 /分布：给出提示而不是出图
        old = am.respond("/刷龙 畸变 岩龙")
        assert old["type"] == "text" and "合并" in old["text"] and "/分布" in old["text"], old

        # ---- @机器人（force_plain=True）不带“分布”两字也能查 ----
        a1 = am.respond("龙国 水晶", force_plain=True)
        assert a1["type"] == "image" and a1["meta"]["res_id"] == "crystal" and a1["meta"]["map_id"] == "dragontopia", a1
        a2 = am.respond("龙国 树脂", force_plain=True)
        assert a2["type"] == "image" and a2["meta"]["res_id"] == "red-sap" and a2["meta"]["title"] == "龙之国度 · 树脂", a2
        a3 = am.respond("龙国 白珍珠", force_plain=True)
        assert a3["type"] == "image" and a3["meta"]["res_id"] == "silica", a3
        a4 = am.respond("龙国 白珍珠", force_plain=True)
        assert a4["meta"]["id"] == a3["meta"]["id"] and am.respond("龙国 黑珍珠", force_plain=True)["meta"]["id"] != a3["meta"]["id"]
        a5 = am.respond("龙国 鲨齿", force_plain=True)
        assert a5["type"] == "image" and a5["meta"]["target"] == "Carcharodontosaurus", a5
        a6 = am.respond("龙国 麒麟", force_plain=True)
        assert a6["type"] == "image" and a6["meta"]["kind"] == "spawn", a6
        a7 = am.respond("gd 金属", force_plain=True)
        assert a7["type"] == "image" and a7["meta"]["map_id"] == "the-island" and a7["meta"]["res_id"] == "metal", a7
        a8 = am.respond("jt 硫磺", force_plain=True)
        assert a8["type"] == "image" and a8["meta"]["map_id"] == "scorched-earth", a8
        a9 = am.respond("mj 金属", force_plain=True)
        assert a9["type"] == "image" and a9["meta"]["map_id"] == "extinction", a9
        a10 = am.respond("瓦而 聚合物", force_plain=True)
        assert a10["type"] == "image" and a10["meta"]["map_id"] == "valguero", a10
        a11 = am.respond("失落 水晶", force_plain=True)
        assert a11["type"] == "image" and a11["meta"]["map_id"] == "lost-colony", a11
        a12 = am.respond("地图", force_plain=True)
        assert a12["type"] == "text" and "10 张地图" in a12["text"], a12
        a13 = am.respond("今天天气不错", force_plain=True)
        assert a13["type"] == "text" and a13["text"] == "没有认出来「今天天气不错」这个资源或龙。", a13
        a14 = am.respond("少爷黑丝图片", force_plain=True)
        assert a14 == {"type": "text", "text": "没有认出来「少爷黑丝图片」这个资源或龙。"}, a14

        # ---- 提示类文本 ----
        t = am.respond("/分布 仙境 元素矿")
        assert t["type"] == "text" and "仙境" in t["text"] and "没有" in t["text"], t
        t = am.respond("/分布 畸变")
        assert t["type"] == "text" and "金属矿" in t["text"] and "聚合物" in t["text"] and "常见龙" in t["text"], t
        t = am.respond("/分布 聚合物")
        assert t["type"] == "text" and "畸变" in t["text"] and "/分布 畸变 聚合物" in t["text"], t
        t = am.respond("/分布 岩龙")
        assert t["type"] == "text" and "畸变" in t["text"] and "/分布 畸变 岩龙" in t["text"], t
        t = am.respond("/分布 畸变 火属性魔法")
        assert t["type"] == "text" and "没有" in t["text"], t
        t = am.respond("/分布 畸变 火焰哥斯拉")
        assert t["type"] == "text" and "没有" in t["text"] and "资源或龙" in t["text"], t
        t = am.respond("/地图")
        assert t["type"] == "text" and "10 张地图" in t["text"] and "瓦尔盖罗" in t["text"] and "失落之地" in t["text"], t
        assert "水晶岛" not in t["text"] and "峡湾" not in t["text"], t
        # 用法提示：不再出现刷龙指令
        assert "用法" in am.usage_res_text() and "用法" in am.usage_spawn_text()
        assert "/分布" in am.menu_text() and "刷龙" not in am.menu_text() and "gd" in am.menu_text(), am.menu_text()
        assert "/刷龙" not in am.maps_text() and "刷龙" not in am.usage_res_text()

        # ---- 面板目录 / 缓存 / 发送记录 ----
        info = am.web_info()
        assert len(info["maps"]) == 10 and len(info["cache"]) >= 5, info["stats"]
        ab = next(x for x in info["maps"] if x["id"] == "aberration")
        assert len(ab["resources"]) >= 10 and ab["spawn_count"] >= 60, ab.get("spawn_count")
        assert any(r["id"] == "polymer" and r["points"] == r_orig_cnt for r in ab["resources"]
                   for r_orig_cnt in [am.respond("/分布 畸变 聚合物")["meta"]["count"]]), ab["resources"]
        meta = am.get_meta("res_aberration_polymer")
        am.record_send(meta, [987654321], True, via="group", note="tester")
        assert am.logs[0]["title"] == "畸变 · 聚合物" and am.logs[0]["ok"] is True and am.logs[0]["via"] == "group"
        assert (cache / "logs.json").is_file() and (cache / "index.json").is_file()
        # 重新加载同一缓存目录：缓存和发送记录都还在
        am2 = ammod.ArkMaps(ROOT / "bridge" / "mapdata", cache, names)
        assert am2.get_meta("res_aberration_polymer") is not None and len(am2.logs) >= 1
        assert am2.cache_path("res_aberration_polymer") is not None
        assert am2.cache_path("不存在") is None
        # 找不到数据目录时：不影响机器人启动，只是 available=False 并给出原因
        broken = ammod.ArkMaps(tmp / "nope", cache, names)
        assert broken.available is False and broken.unavailable_reason
        print("[ok] 资源分布 / 龙刷新密度图单元测试通过（10 张地图 / 统一 /分布 / @机器人省指令词 / 缩写与俗名 / 缓存）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_poi_and_nicknames_unit() -> None:
    """v1.8.3：龙国瞭望台分区域、矿脉/空投官方校准、8 图神器与单神器、新龙俗称与面板兼容。"""
    import json as _json
    import ark_maps as ammod
    tmp = Path(tempfile.mkdtemp(prefix="cc_poi_unit_"))
    try:
        names = botmod.DinosaurNames()
        am = ammod.ArkMaps(ROOT / "bridge" / "mapdata", tmp / "cache", names)
        assert am.available, am.unavailable_reason

        pois_raw = _json.loads((ROOT / "bridge" / "mapdata" / "pois.json").read_text(encoding="utf-8"))["maps"]
        # 1) 龙国瞭望台：全部 84 点；火山右下、森林左下、雪山=冰川左上
        all_w = am.respond("/分布 龙国 瞭望台")
        assert all_w["type"] == "image" and all_w["meta"]["res_id"] == "watchtower" and all_w["meta"]["count"] == 84, all_w
        assert Path(all_w["file"]).is_file()
        grp_expect = {
            "volcano": ("/分布 龙国 火山瞭望台", 20, "火山", "x>50,y>50"),
            "forest": ("/分布 龙国 森林瞭望台", 20, "森林", "x<50,y>50"),
            "glacier": ("/分布 龙国 雪山瞭望台", 20, "雪山", "x<50,y<50"),
        }
        centroids = {}
        for g in pois_raw["dragontopia"]["watchtower"]["groups"]:
            pts = g["pts"]
            centroids[g["key"]] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        vx, vy = centroids["volcano"]
        assert vx > 50 and vy > 50, (vx, vy)
        fx, fy = centroids["forest"]
        assert fx < 50 and fy > 50, (fx, fy)
        gx, gy = centroids["glacier"]
        assert gx < 50 and gy < 50, (gx, gy)

        for q, key, n in [
            ("/分布 龙国 火山瞭望台", "volcano", 20), ("火山瞭望塔", "volcano", 20), ("龙国 火山瞭望塔", "volcano", 20),
            ("/分布 龙国 森林瞭望台", "forest", 20), ("森林瞭望塔", "forest", 20),
            ("/分布 龙国 雪山瞭望台", "glacier", 20), ("/分布 龙国 冰川瞭望台", "glacier", 20), ("冰川瞭望塔", "glacier", 20),
        ]:
            r = am.respond(q, force_plain=True)
            assert r["type"] == "image" and r["meta"]["count"] == n and r["meta"]["res_id"] == "watchtower", (q, r)
        assert am.respond("火山瞭望台", force_plain=True)["meta"]["id"] == am.respond("龙国 火山瞭望台", force_plain=True)["meta"]["id"]
        # 其它地图没有瞭望台 -> 文字提示龙国专属
        for q in ("/分布 孤岛 瞭望台", "/分布 星耀 瞭望台"):
            r = am.respond(q)
            assert r["type"] == "text" and "龙国" in r["text"] and "专属" in r["text"], (q, r)

        # 2) 矿脉 / 空投：龙国矿脉 12 且无空投；灭绝矿脉 41 / 空投 38；星耀矿脉/空投 7（排除左下 5 个假点）
        for q in ("/分布 龙国 矿脉", "/分布 龙国 元素矿脉"):
            r = am.respond(q)
            assert r["type"] == "image" and r["meta"]["res_id"] == "element-vein" and r["meta"]["count"] == 12, (q, r)
        for q in ("/分布 龙国 空投", "/分布 龙国 轨道空投", "龙国 空投"):
            r = am.respond(q, force_plain=True)
            assert r["type"] == "text" and "没有轨道空投" in r["text"] and "矿脉" in r["text"], (q, r)
        r_ext_v = am.respond("/分布 灭绝 矿脉")
        assert r_ext_v["type"] == "image" and r_ext_v["meta"]["count"] == 41 and r_ext_v["meta"]["res_id"] == "element-vein", r_ext_v
        r_ext_d = am.respond("/分布 灭绝 空投")
        assert r_ext_d["type"] == "image" and r_ext_d["meta"]["count"] == 38 and r_ext_d["meta"]["res_id"] == "orbital-drop", r_ext_d
        for q, cnt, rid in [
            ("/分布 星耀 矿脉", 7, "element-vein"), ("/分布 繁星 元素矿脉", 7, "element-vein"),
            ("/分布 星耀 空投", 7, "orbital-drop"), ("/分布 繁星 轨道空投", 7, "orbital-drop"),
        ]:
            r = am.respond(q)
            assert r["type"] == "image" and r["meta"]["count"] == cnt and r["meta"]["res_id"] == rid, (q, r)
        # 星耀官方事件点坐标必须全部落在 Therokis 火山岛（45<=x<=76, 50<=y<=75），排除左下假点
        for rid in ("element-vein", "orbital-drop"):
            for g in pois_raw["astraeos"][rid]["groups"]:
                for x, y in g["pts"]:
                    assert 45 <= x <= 76 and 50 <= y <= 75, (rid, x, y)

        # 普通矿脉关键词不冲突 + 官方补齐普通矿脉正常出图
        assert am.respond("/分布 仙境 油井")["meta"]["count"] == 46
        assert am.respond("/分布 仙境 水矿脉")["meta"]["count"] == 67
        assert am.respond("/分布 星耀 水矿脉")["meta"]["count"] == 20
        assert am.respond("/分布 星耀 气矿脉")["meta"]["count"] == 24
        assert am.respond("/分布 畸变 气矿脉")["meta"]["count"] == 169
        assert am.respond("/分布 畸变 矿脉")["type"] == "text"  # 畸变不在元素矿脉三图内

        # 3) 神器：8 张图全量出图（畸变 3 且无「迷失」、龙国无神器提示）、单神器精确 GPS、无此神器列本图名单
        art_expect = {"孤岛": 10, "焦土": 3, "畸变": 3, "灭绝": 3, "中心岛": 11, "仙境": 10, "瓦尔盖罗": 10, "星耀": 12}
        for mname, cnt in art_expect.items():
            r = am.respond(f"/分布 {mname} 神器")
            assert r["type"] == "image" and r["meta"]["res_id"] == "artifact" and r["meta"]["count"] == cnt, (mname, r)
        ab_art = am.respond("/分布 畸变 神器")
        assert "迷失" not in ab_art["caption"], ab_art["caption"]
        for mname in ("龙国", "失落之地"):
            r = am.respond(f"/分布 {mname} 神器")
            assert r["type"] == "text" and "没有神器" in r["text"], (mname, r)
        for q in ("/分布 孤岛 免疫神器", "/分布 孤岛 上古神器之免疫"):
            r = am.respond(q)
            assert r["type"] == "image" and r["meta"]["count"] == 1 and "GPS" in r["caption"], (q, r)
        wrong = am.respond("/分布 焦土 免疫神器")
        assert wrong["type"] == "text" and "岩壁" in wrong["text"] and "卫士" in wrong["text"], wrong
        # 管理面板 render_resource 对 POI 同样出图
        rp = am.render_resource("dragontopia", "watchtower")
        assert rp["count"] == 84 and (am.cache_dir / rp["file"]).is_file(), rp
        rp2 = am.render_resource("the-island", "artifact")
        assert rp2["count"] == 10 and (am.cache_dir / rp2["file"]).is_file(), rp2

        # 4) 新龙俗称：迷龙/变色龙/迷影龙 -> Enigmasaur；三头犬/三头狗 -> Cerberax；鸡蛋龙 -> Zuffin
        for alias in ("迷龙", "变色龙", "迷影龙", "谜影龙"):
            for mname in ("龙国", "星耀"):
                r = am.respond(f"/分布 {mname} {alias}")
                assert r["type"] == "image" and r["meta"]["target"] == "Enigmasaur", (mname, alias, r)
        for alias in ("三头犬", "三头狗"):
            r = am.respond(f"/分布 龙国 {alias}")
            assert r["type"] == "image" and r["meta"]["target"] == "Cerberax", (alias, r)
        r_jd = am.respond("/分布 龙国 鸡蛋龙")
        assert r_jd["type"] == "image" and r_jd["meta"]["target"] == "Zuffin", r_jd
        r_zf = am.respond("/分布 龙国 棘弹龙")
        assert r_zf["meta"]["id"] == r_jd["meta"]["id"], (r_zf, r_jd)

        # 帮助与资源目录包含新点位说明
        assert "瞭望台" in am.usage_res_text() and "神器" in am.usage_res_text()
        rids = [r["id"] for r in am.resource_rows("dragontopia")]
        for poi_id in ("watchtower", "element-vein"):
            assert poi_id in rids, rids
        assert "artifact" in [r["id"] for r in am.resource_rows("the-island")]
        assert "orbital-drop" not in [r["id"] for r in am.resource_rows("dragontopia")]
        print("[ok] POI（瞭望台/矿脉/空投/神器）与新增龙俗称单元测试通过")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="crosschat_test_"))
    hub_port, web_port, ob_port, ob2_port, ob3_port = (free_port() for _ in range(5))
    group_id = 987654321
    group2 = 222333
    group3 = 333333
    log_file = tmp / "ShooterGame.log"
    log_file.write_text("old line before bot start should be ignored\n", encoding="utf-8")

    # 假 RCON 服务端：用于测试 rcon_command / 定时清野 / 群内下线
    rcon = FakeRcon("testpw")
    await rcon.start()

    # 假 ASA 网页面板：用于测试自动开服监控（Server2 运行中、Server3 已停止）
    panel = MockPanel("testkey")
    await panel.start()
    panel.servers = [
        {"ProfileId": "p1", "Name": "Server2", "Status": "Running", "StatusText": "运行中"},
        {"ProfileId": "p2", "Name": "Server3", "Status": "Stopped", "StatusText": "已停止"},
    ]

    # 测试会通过上传接口写入 bridge/CrossChat.dll；测试结束恢复原状
    bridge_dir = ROOT / "bridge"
    dll_path = bridge_dir / "CrossChat.dll"
    dll_backup = dll_path.read_bytes() if dll_path.is_file() else None

    cfg = {
        "hub": {"host": "127.0.0.1", "port": hub_port, "token": ""},
        "onebot": {"ws_url": f"ws://127.0.0.1:{ob_port}", "access_token": "", "group_id": group_id},
        "web": {"host": "127.0.0.1", "port": web_port, "password": ""},
        "features": {"tail_from_end": True, "dedupe_seconds": 8},
        "auto_start": {
            "enabled": True, "mode": "panel", "base_url": panel.url, "key": "testkey",
            "interval_sec": 2, "start_cooldown_sec": 20, "request_timeout_sec": 5, "only_names": [],
        },
        "maps": [{
            "name": "Server2", "alias": "龙域", "log": str(log_file), "enabled": True,
            "rcon_host": "127.0.0.1", "rcon_port": rcon.port, "rcon_password": "testpw",
        }],
    }
    cfg_path = tmp / "config.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # RCON 协议自测（在启动子进程前直接调函数）
    assert await botmod.rcon_command("127.0.0.1", rcon.port, "testpw", "ListPlayers") == "OK"
    try:
        await botmod.rcon_command("127.0.0.1", rcon.port, "badpw", "ListPlayers")
    except botmod.RconError as exc:
        assert "密码" in str(exc), str(exc)
    else:
        raise AssertionError("错误 RCON 密码未被拒绝")
    rcon.commands.clear()

    mock = MockOneBot(qq=11111, nickname="一号机")
    await mock.start(ob_port)
    mock2: MockOneBot | None = None
    mock3: MockOneBot | None = None

    out_file = open(tmp / "bot.log", "wb")
    proc = subprocess.Popen([sys.executable, str(BOT), "--config", str(cfg_path)], stdout=out_file, stderr=subprocess.STDOUT)

    session = aiohttp.ClientSession()
    base = f"http://127.0.0.1:{web_port}"
    plugin_a = FakePlugin("Server2", 16931)
    plugin_b = FakePlugin("Server3", 16941)
    try:
        # 1. 等待 bot / OneBot 就绪（连接后自动 get_login_info 识别登录 QQ）
        state = await wait_state(session, base + "/api/state", lambda s: s.get("onebot", {}).get("connected") is True)
        assert state["hub"]["port"] == hub_port
        b0 = state["onebot_bindings"][0]
        assert b0["detected_qq"] == 11111 and b0["nickname"] == "一号机", b0
        assert b0["group_id"] == group_id and b0["active"] is True and b0["mismatch"] is False, b0
        sm = {m["name"]: m for m in state["maps"]}
        assert sm["Server2"]["rcon"]["ready"] is True and sm["Server2"]["rcon"]["port"] == rcon.port, sm["Server2"]
        assert sm["Server2"]["rcon"]["source"] == "manual"
        assert "tasks" in state and state["tasks"]["next_run"] is None and "plugin" in state, state.get("tasks")
        print("[ok] bot 启动、OneBot 已连接并自动识别 QQ 号、RCON 状态就绪、Web 面板可访问")

        # 1.5 自动开服监控（可选）：检测到 Server3 已停止 → 自动调用面板开启接口
        state = await wait_state(
            session, base + "/api/state",
            lambda s: (s.get("auto_start") or {}).get("last_action") is not None
            and s["auto_start"]["last_action"].get("ok") is True
            and s["auto_start"]["last_action"].get("name") == "Server3",
            timeout=10.0,
        )
        as_state = state["auto_start"]
        assert as_state["enabled"] is True and as_state["running"] is True, as_state
        assert panel.start_calls == [{"id": "p2", "key": "testkey"}], panel.start_calls
        assert as_state["last_error"] == "" and as_state["summary"]["running"] == 1, as_state
        assert as_state["summary"]["stopped"] == 1 and as_state["summary"]["other"] == 0, as_state
        assert as_state["summary"]["stopped_names"] == ["Server3"], as_state
        assert {x["name"]: x["status"] for x in as_state["servers"]} == {
            "Server2": "Running", "Server3": "Stopped"}, as_state["servers"]
        assert "自动点击「开启服务器」" in as_state["last_action"]["message"], as_state["last_action"]

        # 冷却期内再次「已停止」：立即检测不会重复点击
        panel.set_status("p2", "Stopped", "已停止")
        calls_before = len(panel.start_calls)
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert res["result"]["started"] == [], res["result"]
        assert res["result"]["summary"]["stopped"] == 1 and res["result"]["summary"]["stopped_names"] == ["Server3"], res["result"]
        assert len(panel.start_calls) == calls_before, panel.start_calls

        # 把检测间隔改大（避免后台循环干扰）、冷却改 0：再检测一轮就会再次自动开启
        panel.set_status("p2", "Running", "运行中")
        new_cfg = res["state"]["config"]
        new_cfg["auto_start"]["interval_sec"] = 3600
        new_cfg["auto_start"]["start_cooldown_sec"] = 0
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res
        await asyncio.sleep(0.5)  # 等后台循环被唤醒完成当轮检测（此时 p2 为运行中，不会开服）
        panel.set_status("p2", "Stopped", "已停止")
        calls_before = len(panel.start_calls)
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert res["result"]["started"] == ["Server3"], res["result"]
        assert len(panel.start_calls) == calls_before + 1 and panel.start_calls[-1]["id"] == "p2", panel.start_calls
        assert res["state"]["auto_start"]["last_action"]["ok"] is True

        # only_names 只监控指定服务器：Server3 不在名单里就不处理
        new_cfg = res["state"]["config"]
        new_cfg["auto_start"]["only_names"] = ["Server2"]
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        await asyncio.sleep(0.3)
        panel.set_status("p2", "Stopped", "已停止")
        calls_before = len(panel.start_calls)
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert res["result"]["started"] == [] and len(panel.start_calls) == calls_before, (res["result"], panel.start_calls)
        assert res["result"]["summary"]["running"] == 1 and res["result"]["summary"]["stopped"] == 0, res["result"]

        # 面板 key 错误（401）：状态里给出明确报错，恢复 key 后恢复正常
        new_cfg = res["state"]["config"]
        new_cfg["auto_start"]["only_names"] = []
        new_cfg["auto_start"]["key"] = "wrong-key"
        panel.set_status("p2", "Running", "运行中")
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
        assert code == 200 and res.get("ok") is False and "401" in res.get("error", ""), (code, res)
        assert "401" in res["state"]["auto_start"]["last_error"], res["state"]["auto_start"]
        new_cfg = res["state"]["config"]
        new_cfg["auto_start"]["key"] = "testkey"
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
        assert code == 200 and res.get("ok") is True and res["state"]["auto_start"]["last_error"] == "", (code, res)

        # 立即检测用「当前填写的临时设置」：不保存就能测试网页面板地址/密码，且只检测不自动开服
        panel.set_status("p2", "Stopped", "已停止")
        calls_before = len(panel.start_calls)
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {
            "auto_start": {"mode": "panel", "base_url": "", "key": "testkey"},
        })
        assert code == 400 and res.get("ok") is False and "小灰灰" in res.get("error", ""), (code, res)
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {
            "auto_start": {"mode": "panel", "base_url": panel.url, "key": "wrong-key"},
        })
        assert code == 200 and res.get("ok") is False and "401" in res.get("error", ""), (code, res)
        code, res = await http_json(session, "POST", base + "/api/auto_start/check", {
            "auto_start": {"mode": "panel", "base_url": panel.url, "key": "testkey"},
        })
        assert code == 200 and res.get("ok") is True and res.get("dry_run") is True, (code, res)
        assert res["result"]["summary"]["stopped_names"] == ["Server3"], res["result"]
        assert res["result"]["started"] == [] and len(panel.start_calls) == calls_before, (res["result"], panel.start_calls)
        # 临时检测不改已保存的配置
        saved_cfg = res["state"]["config"]["auto_start"]
        assert saved_cfg["base_url"] == panel.url and saved_cfg["key"] == "testkey", saved_cfg
        panel.set_status("p2", "Running", "运行中")
        print("[ok] 自动开服监控：检测到已停止自动开启 / 冷却期不重复 / only_names 过滤 / key 错误(401)提示 / 未保存设置测试均正常")

        # 1.6 本机检测（开服器绿/黄/红）：ArkAscendedServer.exe 进程 + 实例日志
        local_exe_src = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "ping.exe")
        if os.name == "nt" and os.path.isfile(local_exe_src):
            srv_root = tmp / "local_servers"
            prev_root = res["state"]["config"].get("servers_root") or ""
            inst_dir = srv_root / "ServerL"
            bin_dir = inst_dir / "ShooterGame" / "Binaries" / "Win64"
            logs_dir = inst_dir / "ShooterGame" / "Saved" / "Logs"
            bin_dir.mkdir(parents=True)
            logs_dir.mkdir(parents=True)
            fake_exe = bin_dir / "ArkAscendedServer.exe"
            shutil.copyfile(local_exe_src, fake_exe)
            inst_log = logs_dir / "ShooterGame.log"
            inst_log.write_text(
                "[2026.12.26-15.38.11:616][  0]Log file open, 12/26/26 23:38:11\n"
                "[2026.12.26-15.38.17:412][  9]Server: \"本机测试服\" has successfully started!\n"
                "[2026.12.26-15.40.37:427][237]Server has completed startup and is now advertising for join. (17.05GB Mem)\n",
                encoding="utf-8",
            )
            fake_proc = subprocess.Popen([str(fake_exe), "-n", "180", "127.0.0.1"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                new_cfg = res["state"]["config"]
                new_cfg["servers_root"] = str(srv_root)
                new_cfg["auto_start"].update({
                    "mode": "local", "base_url": "", "key": "", "interval_sec": 3600,
                    "notify_group": True, "only_names": [], "enabled": True,
                })
                code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
                assert code == 200 and res.get("ok") is True, (code, res)
                # 进程在 + 日志已 advertising → 绿（运行中）
                code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
                assert code == 200 and res.get("ok") is True, (code, res)
                as_state = res["state"]["auto_start"]
                assert res["result"]["source"] == "local" and as_state["source"] == "local", as_state
                assert as_state["mode"] == "local" and as_state["panel_note"] == "", as_state
                assert {x["name"]: x["status"] for x in as_state["servers"]} == {"ServerL": "Running"}, as_state["servers"]
                assert as_state["summary"]["running"] == 1 and as_state["summary"]["stopped"] == 0, as_state["summary"]
                # 日志还没出现 advertising → 黄（正在开服中）
                inst_log.write_text(
                    "[2026.12.26-15.38.11:616][  0]Log file open, 12/26/26 23:38:11\n"
                    "[2026.12.26-15.38.12:000][  1]LogMemory: Platform Memory Stats for WindowsServer\n",
                    encoding="utf-8",
                )
                code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
                st_local = {x["name"]: x["status"] for x in res["state"]["auto_start"]["servers"]}
                assert st_local == {"ServerL": "Initializing"}, st_local
                assert res["state"]["auto_start"]["summary"]["other"] == 1, res["state"]["auto_start"]["summary"]
                # 日志末尾出现关闭标记 → 黄（正在关闭中）
                with open(inst_log, "a", encoding="utf-8") as fh:
                    fh.write("[2026.12.26-16.40.00:000][900]LogExit: Executing StaticShutdown\n")
                code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
                st_local = {x["name"]: x["status"] for x in res["state"]["auto_start"]["servers"]}
                assert st_local == {"ServerL": "Stopping"}, st_local
                # 进程退出（没开服 / 炸服）→ 红（已停止）→ QQ 群收到停服提醒
                fake_proc.terminate()
                try:
                    fake_proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    fake_proc.kill()
                code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
                assert code == 200 and res.get("ok") is True, (code, res)
                as_state = res["state"]["auto_start"]
                assert {x["name"]: x["status"] for x in as_state["servers"]} == {"ServerL": "Stopped"}, as_state["servers"]
                assert as_state["summary"]["stopped_names"] == ["ServerL"], as_state["summary"]
                assert as_state["last_error"] == "", as_state
                down_msg = await mock.wait_group("服务器已停止运行")
                assert down_msg == "[[ServerL]] 服务器已停止运行（可能炸服了），请尽快处理！", down_msg
                # 再检测一次（仍是已停止）：不重复发群提醒
                code, res = await http_json(session, "POST", base + "/api/auto_start/check", {})
                assert code == 200 and res.get("ok") is True, (code, res)
                await asyncio.sleep(0.3)
                assert not any("服务器已停止运行" in m for m in mock.group_messages()), mock.group_messages()
                # 恢复为网页面板检测（供后续断言配置持久化用）
                new_cfg = res["state"]["config"]
                new_cfg["auto_start"].update({
                    "mode": "panel", "base_url": panel.url, "key": "testkey",
                    "notify_group": False, "enabled": True, "interval_sec": 3600,
                })
                new_cfg["auto_start"]["only_names"] = []
                new_cfg["servers_root"] = prev_root
                panel.set_status("p2", "Running", "运行中")
                code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
                assert code == 200 and res.get("ok") is True, (code, res)
                await asyncio.sleep(0.3)
                print("[ok] 本机检测：绿(进程+advertising) / 黄(启动中·关闭中) / 红(进程退出→停服提醒且不重复刷屏) 均正常")
            finally:
                if fake_proc.poll() is None:
                    fake_proc.kill()
                    fake_proc.wait(timeout=5)
        else:
            print("[skip] 本机检测 e2e（需要 Windows ping.exe 作为假 ArkAscendedServer.exe）")

        async with session.get(base + "/") as resp:
            html = await resp.text()
            assert resp.status == 200 and "CrossChat" in html
            for keyword in ("跨服聊天颜色", "QQ 机器人账号绑定", "定时清野", "自动开服监控",
                            "autostart-check-btn", "开服提醒", "CrossChat.dll 一键部署", "运行日志", "RCON",
                            "task-target", "CrossChatAutoSaves", "自动删除旧存档备份", "fill-asm-names",
                            "订阅 ARK 官方更新公告", "ark-update-check-btn", "discord_token",
                            "使用服务器上已登录好的 QQ 机器人框架", "nc-mode", "检测本机已登录的 QQ 机器人",
                            "资源分布 / 龙刷新密度图", "maps-card", "maps-map-list", "maps-gen-res", "maps-gen-spawn",
                            "maps-cache", "maps-send", "maps-logs", "maps-note",
                            'data-path="resource_map.group_ids"', 'data-path="ark_update.group_ids"',
                            'data-path="hanhua_update.group_ids"', 'data-path="hanhua_update.interval_sec"',
                            "hanhua-card", "hanhua-update-check-btn", "hanhua-update-test-btn", "民间汉化补丁更新监控",
                            "更新公告推送群号", "资源分布 / 龙刷新 专用群号", "挂机掉线自动恢复", 'data-path="napcat.auto_recover"'):
                assert keyword in html, f"面板缺少新功能界面: {keyword}"
            st0 = (await http_json(session, "GET", base + "/api/state"))[1]
            assert st0["ark_update"]["enabled"] is False and st0["napcat"]["mode"] == "builtin", (st0["ark_update"], st0["napcat"])
            assert st0["resource_map"]["enabled"] is True and st0["resource_map"]["group_ids"] == [], st0["resource_map"]
            assert st0["resource_map"]["available"] is True and st0["resource_map"]["maps"] == 10, st0["resource_map"]
            assert st0["hanhua_update"]["enabled"] is False and st0["config"]["hanhua_update"]["group_ids"] == [], st0["hanhua_update"]
        print("[ok] 管理面板首页可访问（含颜色/多机器人/定时清野/插件部署/运行日志界面）")

        # 2. 两个地图插件接入
        await plugin_a.connect(hub_port)
        await plugin_b.connect(hub_port)
        state = await wait_state(session, base + "/api/state", lambda s: sum(1 for m in s["maps"] if m["plugin_online"]) == 2)
        online_maps = {m["name"]: m for m in state["maps"]}
        assert online_maps["Server2"]["plugin_online"] and online_maps["Server3"]["plugin_online"]
        assert online_maps["Server2"]["display"] == "龙域"
        print("[ok] 两个地图插件接入成功，自动识别 Server3")

        # 3. 游戏聊天 -> QQ（纯文本）+ 跨地图（带 RichColor 彩色 + 部落）
        await plugin_a.chat("小明", "你好 {} 跨服", eos=XM_EOS, profile=XM_PROFILE)
        msg = await mock.wait_group("[[龙域]] 小明: 你好 {} 跨服")
        assert msg == "[[龙域]] 小明: 你好 {} 跨服", msg
        body = cross_body("你好 {} 跨服")
        got = await plugin_b.expect_chat(DEFAULT_SENDER_XM, body)
        assert got == {"type": "chat", "sender": DEFAULT_SENDER_XM, "text": body}, got
        # 回归：发言人里不能带 RichColor 标签（发送端一定是纯文本，颜色只在正文）
        assert "<" not in got["sender"] and got["sender"] == "小明", got
        assert got["text"].startswith(COL_TRIBE) and "[龙域]" in got["text"], got
        await plugin_a.expect_silence(0.6)
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        assert st["players"]["profiles"] >= 1, st["players"]
        print("[ok] 游戏聊天 -> QQ 群 & 跨地图转发（发言人纯文本玩家名，地图/部落/消息在正文上色，发送地图不回显）")

        # 4. QQ 群消息 -> 所有地图（玩家名上色，不回发 QQ）
        await mock.push({
            "post_type": "message", "message_type": "group", "group_id": group_id, "user_id": 10001, "self_id": 99999,
            "sender": {"nickname": "阿强", "card": ""},
            "message": [{"type": "text", "data": {"text": "群里好"}}], "raw_message": "群里好",
        })
        qq_sender = "QQ群"
        qq_text = f"{col_player('阿强')}: {col_msg('群里好')}"
        await plugin_a.expect_chat(qq_sender, qq_text)
        await plugin_b.expect_chat(qq_sender, qq_text)
        assert mock.pop_action("群里好") is None, "QQ 消息不应被回发到 QQ"
        print("[ok] QQ 群消息 -> 全部地图（颜色同样生效）")

        # 5. 非目标群、前缀消息不转发进游戏；"/帮助" 由机器人直接回复
        await mock.push({
            "post_type": "message", "message_type": "group", "group_id": 111222, "user_id": 10001,
            "sender": {"nickname": "路人"}, "message": "别的群", "raw_message": "别的群",
        })
        await mock.push(group_event(group_id, 10001, "阿强", "/帮助"))
        help_msg = await mock.wait_group("【更好的聊天互通】")
        assert "我的信息" in help_msg and "下线" in help_msg and "/bdqq" in help_msg, help_msg
        assert "别的群" not in "".join(mock.group_messages())
        await plugin_a.expect_silence(0.6)
        print("[ok] 非目标群 / 指令前缀消息被正确过滤，/帮助 返回新指令说明")

        # 6. /状态 指令
        await mock.push(group_event(group_id, 10002, "服主", "/状态"))
        status_msg = await mock.wait_group("【跨服状态】")
        assert "龙域" in status_msg and "已连接" in status_msg and "11111" in status_msg, status_msg
        print("[ok] /状态 指令返回地图连接状态与机器人识别到的 QQ 号")

        # 6.5 资源分布 / 龙刷新密度图：单独的群号窗口（只有设置好的群才能用），个人 QQ 号直接回图
        def image_segs(action: dict) -> list[dict]:
            msg = (action.get("params") or {}).get("message")
            if not isinstance(msg, list):
                return []
            return [s for s in msg if isinstance(s, dict) and s.get("type") == "image"]

        # 还没设置资源分布群号：任何群发 /分布 都不响应
        n_before = len(mock.actions)
        await mock.push(group_event(group_id, 10003, "群友甲", "/分布 畸变 聚合物"))
        await asyncio.sleep(0.7)
        assert not [a for a in mock.actions[n_before:] if a.get("action") == "send_group_msg"], mock.actions[n_before:]

        # 保存：打开资源分布开关，并把资源分布单独群号设置为一个「不是机器人绑定群」的群
        rm_group, rm_group2 = 888777666, 777666555
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        new_cfg = st["config"]
        new_cfg["features"]["resource_map"] = True
        new_cfg["resource_map"] = {"group_ids": [rm_group, rm_group2]}
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res
        assert res["state"]["config"]["resource_map"]["group_ids"] == [rm_group, rm_group2]
        assert res["state"]["resource_map"]["enabled"] is True
        assert res["state"]["resource_map"]["group_ids"] == [rm_group, rm_group2]

        # 资源分布群里发 /分布 畸变 聚合物 → 机器人以「文字说明 + 图片(base64)」发回同一个群
        await mock.push(group_event(rm_group, 20001, "资源党", "/分布 畸变 聚合物"))
        act = await mock.wait_group_action("【畸变 · 聚合物】", timeout=15.0)
        assert int(act["params"]["group_id"]) == rm_group, act["params"]["group_id"]
        assert act["params"].get("message_type") in (None, "group"), act["params"]
        segs = act["params"]["message"]
        assert isinstance(segs, list), type(segs)
        caps = "".join(s["data"].get("text", "") for s in segs if s.get("type") == "text")
        assert caps.strip().startswith("【畸变 · 聚合物】") and "\n" not in caps.strip() and "换图" not in caps, caps   # 只发一行摘要，不附换图命令
        img_seg = image_segs(act)[0]
        fdata = img_seg["data"]["file"]
        assert fdata.startswith("base64://") and len(fdata) > 20000, len(fdata)
        async with session.get(base + "/api/maps/state") as r:
            ms = await r.json()
        assert ms["available"] is True and len(ms["maps"]) == 10, ms.get("stats")
        assert ms["enabled"] is True and ms["group_ids"] == [rm_group, rm_group2]
        assert ms["onebot_connected"] is True and ms["active_qq"] == 11111, ms.get("active_qq")
        entry = next(c for c in ms["cache"] if c["title"] == "畸变 · 聚合物")
        assert entry["count"] > 1000 and entry["kind"] == "res", entry
        assert ms["logs"] and ms["logs"][0]["title"] == "畸变 · 聚合物" and ms["logs"][0]["via"] == "group", ms["logs"][:2]
        assert ms["logs"][0]["ok"] is True and ms["logs"][0]["groups"] == [rm_group], ms["logs"][0]
        async with session.get(base + "/api/maps/image/" + entry["id"]) as r:
            jpg = await r.read()
            assert r.status == 200 and jpg[:2] == b"\xff\xd8" and len(jpg) > 20000, (r.status, len(jpg))
        # 解码校验 base64 图片确实是 JPEG
        raw = base64.b64decode(fdata[len("base64://"):])
        assert raw[:2] == b"\xff\xd8" and raw[-2:] == b"\xff\xd9", (raw[:4], raw[-4:])

        # 非资源分布群（包括机器人绑定群）发 /分布 不响应；资源群里普通聊天不转发游戏；无前缀的「地图」不抢话
        n_before = len(mock.actions)
        await mock.push(group_event(group_id, 20002, "绑定群群友", "/分布 畸变 聚合物"))
        await mock.push(group_event(111222, 20003, "其它群群友", "/分布 畸变 聚合物"))
        await mock.push(group_event(rm_group, 20004, "资源党", "地图"))
        await mock.push(group_event(rm_group, 20004, "资源党", "今天天气不错"))
        await asyncio.sleep(0.8)
        assert not [a for a in mock.actions[n_before:] if a.get("action") == "send_group_msg"], mock.actions[n_before:]
        await plugin_a.expect_silence(0.5)

        # 龙刷新密度图：统一用 /分布（不再用 /刷龙）→ 红/橙/绿三档统计 + 图
        await mock.push(group_event(rm_group, 20005, "资源党", "/分布 畸变 岩龙"))
        act = await mock.wait_group_action("【畸变 · 岩龙】", timeout=15.0)
        assert int(act["params"]["group_id"]) == rm_group
        scaps = "".join(s["data"].get("text", "") for s in act["params"]["message"] if s.get("type") == "text")
        assert scaps.startswith("【畸变 · 岩龙】刷新密度：红") and "（最多）" in scaps and "（中等）" in scaps and "（少量）" in scaps, scaps
        assert "换图" not in scaps and "/刷龙" not in scaps and "ARK Wiki" not in scaps, scaps
        assert image_segs(act), "龙刷新图应带图片"

        # 英文名也认（/分布 aberration rock drake 命中同一只龙）
        await mock.push(group_event(rm_group, 20005, "资源党", "/分布 aberration rock drake"))
        act = await mock.wait_group_action("【畸变 · 岩龙】", timeout=15.0)
        assert image_segs(act)

        # 玩家习惯：分布 龙国 白珍珠（白珍珠 = 硅珍珠，别认成黑珍珠）
        await mock.push(group_event(rm_group, 20005, "资源党", "分布 龙国 白珍珠"))
        act = await mock.wait_group_action("【龙之国度 · 硅珍珠】", timeout=15.0)
        wcaps = "".join(s["data"].get("text", "") for s in act["params"]["message"] if s.get("type") == "text")
        assert wcaps.strip().startswith("【龙之国度 · 硅珍珠】") and "黑珍珠" not in wcaps, wcaps
        assert image_segs(act)

        # 树脂：龙之国度 · 树脂（不是红树液）
        await mock.push(group_event(rm_group, 20005, "资源党", "分布 龙国 树脂"))
        act = await mock.wait_group_action("【龙之国度 · 树脂】", timeout=15.0)
        assert image_segs(act)

        # 地图简称 / 官方名：瓦尔盖罗（瓦而/瓦儿/瓦盖）、失落之地、gd/jt/mj
        await mock.push(group_event(rm_group, 20005, "资源党", "/分布 瓦儿 聚合物"))
        act = await mock.wait_group_action("【瓦尔盖罗 · 聚合物】", timeout=15.0)
        assert image_segs(act)
        await mock.push(group_event(rm_group, 20005, "资源党", "/分布 失落 水晶"))
        act = await mock.wait_group_action("【失落之地 · 水晶】", timeout=15.0)
        assert image_segs(act)

        # 新地图与玩家俗称端到端：星耀（繁星）、南巨/南方、马纳/玛娜/跳跳 -> 玛纳迦尔姆
        await mock.push(group_event(rm_group, 20005, "资源党", "/分布 繁星 水晶"))
        act = await mock.wait_group_action("【星耀 · 水晶】", timeout=15.0)
        assert image_segs(act) and int(act["params"]["group_id"]) == rm_group
        for nick_q, nick_cap in (("南巨", "【灭绝 · 南方巨兽龙】"), ("南方", "【灭绝 · 南方巨兽龙】"),
                                 ("马纳", "【灭绝 · 玛纳迦尔姆】"), ("跳跳", "【灭绝 · 玛纳迦尔姆】")):
            await mock.push(group_event(rm_group, 20005, "资源党", f"/分布 灭绝 {nick_q}"))
            act_n = await mock.wait_group_action(nick_cap, timeout=15.0)
            assert image_segs(act_n), act_n

        # @机器人 直接说「龙国 水晶」：不用打「分布」两个字，机器人直接回对应图
        await mock.push({
            "post_type": "message", "message_type": "group", "group_id": rm_group, "user_id": 20007,
            "sender": {"nickname": "资源党", "card": ""},
            "message": [{"type": "at", "data": {"qq": "11111"}}, {"type": "text", "data": {"text": " 龙国 水晶"}}],
            "raw_message": "[CQ:at,qq=11111] 龙国 水晶",
        })
        act = await mock.wait_group_action("【龙之国度 · 水晶】", timeout=15.0)
        assert image_segs(act)

        # @机器人 旧刷龙指令：提示合并到 /分布，不再出图
        await mock.push({
            "post_type": "message", "message_type": "group", "group_id": rm_group, "user_id": 20007,
            "sender": {"nickname": "资源党", "card": ""},
            "message": [{"type": "at", "data": {"qq": "11111"}}, {"type": "text", "data": {"text": " 刷龙 畸变 岩龙"}}],
            "raw_message": "[CQ:at,qq=11111] 刷龙 畸变 岩龙",
        })
        hint = await mock.wait_group("刷龙指令已经合并到「/分布」")
        assert "/分布" in hint, hint

        # /地图（文字）与 @机器人（指令菜单）
        await mock.push(group_event(rm_group, 20006, "资源党", "/地图"))
        maptxt = await mock.wait_group("已收录 10 张地图")
        assert "畸变" in maptxt and "瓦尔盖罗" in maptxt and "失落之地" in maptxt, maptxt
        assert "水晶岛" not in maptxt and "峡湾" not in maptxt, maptxt
        # @机器人（不说话）→ 统一返回主帮助说明（v1.8.6 起不再发方舟助手长菜单）
        await mock.push({
            "post_type": "message", "message_type": "group", "group_id": rm_group, "user_id": 20007,
            "sender": {"nickname": "资源党", "card": ""},
            "message": [{"type": "at", "data": {"qq": "11111"}}, {"type": "text", "data": {"text": " "}}],
            "raw_message": "[CQ:at,qq=11111] ",
        })
        menu = await mock.wait_group("【更好的聊天互通】")
        assert "/分布 地图 资源或龙名" in menu and "/分布 地图 龙名" not in menu and "刷龙" not in menu, menu
        assert "我可以查方舟资源分布" not in menu, menu

        # 绑定群里 /帮助 也会列出资源分布指令（开关打开时）
        await mock.push(group_event(group_id, 20008, "群友乙", "/帮助"))
        help_msg2 = await mock.wait_group("【更好的聊天互通】")
        assert "/分布 地图 资源或龙名 查看资源或龙的分布图" in help_msg2 and "/分布 地图 龙名" not in help_msg2 and "/刷龙" not in help_msg2, help_msg2
        assert "特殊点位" not in help_msg2 and "不会转发到游戏" not in help_msg2, help_msg2
        assert "/状态" not in help_msg2 and "/地图" not in help_msg2 and "不用打「分布」" not in help_msg2, help_msg2
        assert "bdqq+你的QQ号 可绑定角色\n/bdqq 解绑 可解除绑定" in help_msg2 and "123456789 都行" not in help_msg2, help_msg2

        # 民间汉化补丁监控：面板 API 检查（本地模拟飞书页）、基线不发群、草稿立即检测不推送、测试推送只发指定群
        hh_group, hh_group2 = 666111222, 666333444
        fixture_html = (ROOT / "tests" / "fixtures" / "feishu_hanhua_sample.html").read_text(encoding="utf-8")
        hh_page = {"html": fixture_html}

        async def _serve_hh(req):
            return web.Response(text=hh_page["html"], content_type="text/html", charset="utf-8")

        hh_app = web.Application()
        hh_app.router.add_get("/wiki/log", _serve_hh)
        hh_runner = web.AppRunner(hh_app)
        await hh_runner.setup()
        hh_port = free_port()
        hh_site = web.TCPSite(hh_runner, "127.0.0.1", hh_port)
        await hh_site.start()
        try:
            st_h = (await http_json(session, "GET", base + "/api/state"))[1]
            cfg_h = st_h["config"]
            cfg_h["hanhua_update"] = {
                "enabled": False, "interval_sec": 120,
                "log_url": f"http://127.0.0.1:{hh_port}/wiki/log",
                "file_url": "https://my.feishu.cn/wiki/ZipZwbSwZipThMkiFrHcibeCn6e",
                "group_ids": [hh_group],
            }
            code, res = await http_json(session, "POST", base + "/api/config", cfg_h)
            assert code == 200 and res["state"]["config"]["hanhua_update"]["group_ids"] == [hh_group], res

            # 立即检测（正式保存配置，enabled=False 所以只记基线不推送）
            code, chk = await http_json(session, "POST", base + "/api/hanhua_update/check", {})
            assert code == 200 and chk["ok"] and chk["result"]["baseline"] is True and not chk["result"]["pushed"], chk
            assert chk["result"]["message"].startswith("汉化补丁文件更新日志：V10.3.1  2038年12月2日\n"), chk["result"]["message"]
            assert chk["state"]["hanhua_update"]["current_version"] == "V10.3.1"

            # 带草稿（新版本 + 草稿群号）的立即检测：dry_run 不推送、不改基线
            hh_page["html"] = fixture_html.replace("V10.3.1", "V10.3.2")
            code, chk2 = await http_json(session, "POST", base + "/api/hanhua_update/check", {
                "hanhua_update": {"group_ids": [hh_group2], "interval_sec": 10}})
            assert code == 200 and chk2["dry_run"] is True and chk2["result"]["changed"] is True and not chk2["result"]["pushed"], chk2
            assert chk2["state"]["hanhua_update"]["current_version"] == "V10.3.1"

            # 测试推送：用草稿里的 hh_group2 发送当前最新版本公告（V10.3.2），只发到 hh_group2
            code, tn = await http_json(session, "POST", base + "/api/hanhua_update/test_notify", {
                "hanhua_update": {"group_ids": [hh_group2]}})
            assert code == 200 and tn["ok"] is True and tn["sent"] == [hh_group2], tn
            act_h = await mock.wait_group_action("汉化补丁文件更新日志：V10.3.2  2038年12月2日", timeout=10.0)
            assert int(act_h["params"]["group_id"]) == hh_group2, act_h["params"]
            t_h = flatten_msg(act_h["params"]["message"])
            assert "- 新增: 龙族部分技能名称的翻译。" in t_h and t_h.endswith("更新文件：https://my.feishu.cn/wiki/ZipZwbSwZipThMkiFrHcibeCn6e"), t_h
            # 测试推送不改基线
            st_h2 = (await http_json(session, "GET", base + "/api/state"))[1]
            assert st_h2["hanhua_update"]["current_version"] == "V10.3.1"

            # 恢复关闭汉化监控，避免后台循环干扰后续测试
            cfg_h["hanhua_update"]["enabled"] = False
            await http_json(session, "POST", base + "/api/config", cfg_h)
        finally:
            await hh_runner.cleanup()
        print("[ok] 民间汉化补丁监控 API：独立开关/间隔/群号、首次基线、草稿检测不推送、测试推送只发草稿群且不改基线 均正常")

        # 面板 API：render（资源 / 龙刷新 / 错误参数）、send（发到已设置的两个群 / 拒绝未授权群 / 缓存发送）
        async with session.get(base + "/api/maps/render", params={"kind": "res", "map_id": "aberration", "res": "black-pearl"}) as r:
            jr = await r.json()
            assert r.status == 200 and jr["ok"] is True and jr["meta"]["title"] == "畸变 · 黑珍珠", jr
            assert "黑珍珠" in jr["caption"] and jr["image_url"].startswith("/api/maps/image/")
        async with session.get(base + "/api/maps/render", params={"kind": "spawn", "map_id": "valguero", "target": "岩龙"}) as r:
            jr2 = await r.json()
            assert r.status == 200 and jr2["meta"]["kind"] == "spawn" and "岩龙" in jr2["meta"]["title"], jr2
        async with session.get(base + "/api/maps/render", params={"kind": "res", "map_id": "no-such-map", "res": "polymer"}) as r:
            assert r.status == 400 and (await r.json()).get("ok") is False
        async with session.get(base + "/api/maps/render", params={"kind": "res", "map_id": "aberration"}) as r:
            assert r.status == 400

        code, sent = await http_json(session, "POST", base + "/api/maps/send", {
            "kind": "res", "map_id": "aberration", "res": "polymer", "note": "面板备注·今晚采集"})
        assert code == 200 and sent.get("ok") is True, sent
        assert sorted(sent["sent"]) == sorted([rm_group, rm_group2]) and sent["failed"] == [], sent
        a1 = await mock.wait_group_action("面板备注·今晚采集", timeout=10.0)
        a2 = await mock.wait_group_action("面板备注·今晚采集", timeout=10.0)
        assert sorted([int(a1["params"]["group_id"]), int(a2["params"]["group_id"])]) == sorted([rm_group, rm_group2])
        assert image_segs(a1) and image_segs(a2)
        # 只能发到已设置的资源分布群
        code, badg = await http_json(session, "POST", base + "/api/maps/send", {
            "kind": "res", "map_id": "aberration", "res": "polymer", "groups": [999888777]})
        assert code == 400 and "只能发送到" in badg.get("error", ""), (code, badg)
        # 用缓存 id 再发（不再重新画图）
        code, c_sent = await http_json(session, "POST", base + "/api/maps/send", {"cache_id": entry["id"]})
        assert code == 200 and c_sent.get("ok") is True and sorted(c_sent["sent"]) == sorted([rm_group, rm_group2]), c_sent
        await mock.wait_group_action("【畸变 · 聚合物】", timeout=10.0)
        await mock.wait_group_action("【畸变 · 聚合物】", timeout=10.0)
        # 发送记录里会累计（群指令 + 面板发送）
        ms2 = (await http_json(session, "GET", base + "/api/maps/state"))[1]
        vias = [l["via"] for l in ms2["logs"][:6]]
        assert "panel" in vias and "group" in vias, vias
        assert any(l["note"] == "面板备注·今晚采集" for l in ms2["logs"]), [l.get("note") for l in ms2["logs"][:8]]
        print("[ok] 资源分布 / 龙刷新图：独立群号窗口（仅设置的群响应，绑定群/其它群不响应）、/分布 统一查资源和龙、@机器人省指令词、地图简称/俗名、面板生成/发送/缓存接口均正常")

        # 7. 日志事件 -> QQ
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(JOIN_LINE)
            f.write(TAME_RICH)
            f.write(TAME_PLAIN)
            f.write(TAME_CN_RICH)
            f.write(TAME_CN_PLAIN)
            f.write(DEATH_RICH)
            f.write(DEATH_PLAIN)
            f.write(DINO_KILLED)
            f.write(FREEZE)
            f.write(OWN_DINO_RICH_1)
            f.write(OWN_DINO_RICH_2)
            f.write(OWN_DINO_PLAIN)
            f.write(TRIBEMATE_DEATH_RICH)
            f.write(LEAVE_LINE)

        assert await mock.wait_group("[[龙域]] yakumo_ran 进入了游戏") == "[[龙域]] yakumo_ran 进入了游戏"
        tame_msg = await mock.wait_group("驯服了")
        assert tame_msg == "[[龙域]] Bobette 驯服了 X-披毛犀 - Lvl 87", tame_msg
        death_msg = await mock.wait_group("被 三相狱犬")
        assert death_msg == "[[龙域]] Avocado - Lvl 245 被 三相狱犬 - Lvl 45 击杀了", death_msg
        dino_msg = await mock.wait_group("无齿翼龙 - Lvl 284 被 迅猛龙")
        assert dino_msg == "[[龙域]] 摸鱼联盟部落的无齿翼龙 - Lvl 284 被 迅猛龙 - Lvl 95 击杀了", dino_msg
        freeze_msg = await mock.wait_group("冰冻了 熔焰龙")
        assert freeze_msg == "[[龙域]] 屠步 冰冻了 熔焰龙 - Lvl 280", freeze_msg
        tame_cn_msg = await mock.wait_group("Human 驯服了")
        assert tame_cn_msg == "[[龙域]] Human 驯服了 巨蟹 - Lvl 7", tame_cn_msg
        gacha_msg = await mock.wait_group("慧慧 - Lvl 61")
        assert gacha_msg == "[[龙域]] 慧慧 - Lvl 61 被 圣诞嘎查 - Lvl 145 击杀了", gacha_msg
        leave_msg = await mock.wait_group("cawqn 离开了游戏")
        assert leave_msg == "[[龙域]] cawqn 离开了游戏", leave_msg

        await asyncio.sleep(0.8)
        assert mock.pop_action("驯服了") is None, "驯服事件出现重复（RichColor 行未被去重/过滤）"
        assert mock.pop_action("被 Cerberax") is None, "玩家死亡事件出现重复"
        assert mock.pop_action("- Lvl 87 被 Bobette") is None, "同一击杀的 RichColor / 汇总行重复发群"
        assert mock.pop_action("被 Bobette") is None, "同部落玩家击杀己方恐龙默认不应播报（dino_killed_by_tribe=false）"
        print("[ok] 日志事件（上线/驯服含中文部落名/玩家被龙击杀/己方龙被野龙击杀/冰冻/下线）解析并转发，去重正常，自己人杀自己龙默认不播")

        # 7.1 默认生物名称语言为中文，检查事件里的龙名翻译；上线/下线进入玩家档案
        assert "Juvenile X-Woolly Rhino" not in tame_msg and "X-披毛犀" in tame_msg, tame_msg
        assert "三相狱犬" in death_msg and "Cerberax" not in death_msg, death_msg
        assert "无齿翼龙" in dino_msg and "迅猛龙" in dino_msg and "Raptor" not in dino_msg, dino_msg
        assert "熔焰龙" in freeze_msg and "Pyraxus" not in freeze_msg, freeze_msg
        assert "巨蟹" in tame_cn_msg and "Karkinos" not in tame_cn_msg, tame_cn_msg
        state = (await http_json(session, "GET", base + "/api/state"))[1]
        assert state["dinosaur_names"]["language"] == "zh" and state["dinosaur_names"]["count"] >= 300, state["dinosaur_names"]
        print("[ok] 龙名默认中文显示（X-披毛犀 / 三相狱犬 / 无齿翼龙←迅猛龙 / 熔焰龙 / 圣诞嘎查）")

        # 7.1b 同部落玩家击杀己方恐龙（自己人杀自己龙）：单独开关，开启后才播报并显示「<部落>部落的龙」
        assert state["config"]["features"]["dino_killed_by_tribe"] is False
        cfg_now = state["config"]
        cfg_now["features"]["dino_killed_by_tribe"] = True
        code, res = await http_json(session, "POST", base + "/api/config", cfg_now)
        assert code == 200 and res.get("ok") is True, res
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(SELF_KILL_BY_PLAYER)
        self_msg = await mock.wait_group("无敌测试部落的闪电飞龙")
        assert self_msg == "[[龙域]] 无敌测试部落的闪电飞龙 - Lvl 7 被 Human - Lvl 1 击杀了", self_msg
        cfg_now = res["state"]["config"]
        cfg_now["features"]["dino_killed_by_tribe"] = False
        code, res = await http_json(session, "POST", base + "/api/config", cfg_now)
        assert code == 200 and res.get("ok") is True, res
        print("[ok] 自己人杀自己龙：默认不播报、开关可单独开启，文案为「<部落>部落的<龙>」")

        # 7.1c 驯服通知显示部落名：默认关闭，开启后为「<部落>部落的<玩家> 驯服了 <龙>」（不再带地图前缀外的重复部落）
        cfg_now = res["state"]["config"]
        assert cfg_now["features"]["tame_show_tribe"] is False
        cfg_now["features"]["tame_show_tribe"] = True
        code, res = await http_json(session, "POST", base + "/api/config", cfg_now)
        assert code == 200 and res.get("ok") is True, res
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(TAME_TRIBE_DEMO)
        self_tame = await mock.wait_group("星辰远征军部落的迪亚波罗 驯服了")
        assert self_tame == "[[龙域]] 星辰远征军部落的迪亚波罗 驯服了 熔焰龙 - Lvl 217", self_tame
        cfg_now = res["state"]["config"]
        cfg_now["features"]["tame_show_tribe"] = False
        code, res = await http_json(session, "POST", base + "/api/config", cfg_now)
        assert code == 200 and res.get("ok") is True, res
        print("[ok] 驯服通知显示部落名：默认关闭，开启后「<部落>部落的<玩家> 驯服了 <龙>」")

        # 7.2 开服提醒：日志出现「Server has completed startup and is now advertising for join」→ QQ 群
        old_line = ark_log_line(time.time() - 7200, "Server has completed startup and is now advertising for join. (17.05GB Mem)")
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(old_line)
        await asyncio.sleep(0.9)
        assert mock.pop_action("服务器已开服") is None, "旧时间戳的开服日志不应触发开服提醒"

        # 模拟开服器重启：旧日志改名备份 + 新建 ShooterGame.log（日志监听应切换到新文件并从头读）
        backup_log = log_file.with_name("ShooterGame-backup-test.log")
        os.replace(log_file, backup_log)
        now_utc = time.time()
        log_file.write_text(
            ark_log_line(now_utc, 'Server: "333测试" has successfully started!') +
            ark_log_line(now_utc + 1, "Server has completed startup and is now advertising for join. (17.05GB Mem)"),
            encoding="utf-8",
        )
        start_msg = await mock.wait_group("服务器已开服，可以进服啦", timeout=8.0)
        assert start_msg == "[[龙域]] 服务器已开服，可以进服啦", start_msg
        # 同一轮启动重复写入广播行（60 秒内）不重复发
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(ark_log_line(time.time(), "Server has completed startup and is now advertising for join. (17.05GB Mem)"))
        await asyncio.sleep(0.9)
        assert mock.pop_action("服务器已开服") is None, "开服提醒出现重复"
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        assert st["config"]["features"]["server_started"] is True
        assert any("服务器已开服，可以进服啦" in str(e.get("text") or "") for e in st["events"]), "运行动态里应有开服提醒"
        print("[ok] 开服提醒：日志启动完成标记 → [[龙域]] 服务器已开服，可以进服啦（旧日志/重复行不重发，日志重建后可继续监听）")

        # 8. 配置热更新：关闭 game_chat_to_qq + 生物名称切英文
        new_cfg = state["config"]
        new_cfg["features"]["game_chat_to_qq"] = False
        new_cfg["features"]["dinosaur_language"] = "en"
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res
        assert res["state"]["dinosaur_names"]["language"] == "en", res["state"]["dinosaur_names"]
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved["features"]["game_chat_to_qq"] is False
        assert saved["features"]["dinosaur_language"] == "en"
        await asyncio.sleep(0.2)

        with open(log_file, "a", encoding="utf-8") as f:
            f.write(TAME_EN)
            f.write(DEATH_EN)
        tame_en = await mock.wait_group("Alice 驯服了 Cerberax")
        assert tame_en == "[[龙域]] Alice 驯服了 Cerberax - Lvl 50", tame_en
        death_en = await mock.wait_group("Bob - Lvl 100")
        assert death_en == "[[龙域]] Bob - Lvl 100 被 Raptor - Lvl 30 击杀了", death_en
        print("[ok] 生物名称切换为英文生效（Cerberax / Raptor）")

        await plugin_a.chat("小明", "这条不应进QQ", eos=XM_EOS, profile=XM_PROFILE)
        got = await plugin_b.expect_chat(DEFAULT_SENDER_XM, cross_body("这条不应进QQ"))
        assert got["text"] == cross_body("这条不应进QQ")
        await asyncio.sleep(0.5)
        assert mock.pop_action("这条不应进QQ") is None, "关闭 game_chat_to_qq 后仍发到了 QQ"
        print("[ok] 配置热更新生效（关闭游戏→QQ 后跨地图仍正常）")

        # 8.1 再切到中英双语
        state = (await http_json(session, "GET", base + "/api/state"))[1]
        new_cfg = state["config"]
        new_cfg["features"]["dinosaur_language"] = "both"
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res
        await asyncio.sleep(0.2)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(TAME_BOTH)
        tame_both = await mock.wait_group("Carol 驯服了 熔焰龙(Pyraxus)")
        assert tame_both == "[[龙域]] Carol 驯服了 熔焰龙(Pyraxus) - Lvl 60", tame_both
        print("[ok] 生物名称切换为双语生效（熔焰龙(Pyraxus)）")

        # 9. 测试消息按钮
        code, res = await http_json(session, "POST", base + "/api/test", {"text": "【测试】面板测试消息"})
        assert code == 200 and res.get("ok") is True
        assert await mock.wait_group("【测试】面板测试消息") == "【测试】面板测试消息"
        print("[ok] 测试消息发送正常")

        # 9.1 跨服聊天颜色：自定义四色 / 关闭自定义颜色 / 恢复默认
        state = (await http_json(session, "GET", base + "/api/state"))[1]
        new_cfg = state["config"]
        new_cfg["features"]["game_chat_to_qq"] = True
        new_cfg["chat_colors"] = {"enabled": True, "map": "0,255,0,1", "player": "255,128,0,1",
                                  "tribe": "0,0,255,0.5", "message": "255,0,255,1"}
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res
        await plugin_a.chat("小明", "颜色测试", eos=XM_EOS, profile=XM_PROFILE)
        assert await mock.wait_group("[[龙域]] 小明: 颜色测试") == "[[龙域]] 小明: 颜色测试"
        custom_sender = "小明"
        custom_text = ('<RichColor Color="0,0,1,0.5">[摸鱼联盟]</><RichColor Color="0,1,0,1">[龙域]</>'
                       ': <RichColor Color="1,0,1,1">颜色测试</>')
        got = await plugin_b.expect_chat(custom_sender, custom_text)
        assert got["text"] == custom_text and got["sender"] == custom_sender, got

        new_cfg = res["state"]["config"]
        new_cfg["chat_colors"]["enabled"] = False
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        await plugin_a.chat("小明", "无颜色测试", eos=XM_EOS, profile=XM_PROFILE)
        await mock.wait_group("[[龙域]] 小明: 无颜色测试")
        got = await plugin_b.expect_chat("小明", "[摸鱼联盟][龙域]: 无颜色测试")
        assert got["text"] == "[摸鱼联盟][龙域]: 无颜色测试" and got["sender"] == "小明", got

        new_cfg = res["state"]["config"]
        new_cfg["chat_colors"] = {"enabled": True, "map": "255,255,0,1", "player": "255,255,255,1",
                                  "tribe": "255,0,0,1", "message": "0,128,255,1"}
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res["state"]["config"]["chat_colors"]["map"] == "255,255,0,1", res
        print("[ok] 跨服聊天颜色可配置（地图/玩家/部落/消息四色 + 可关闭 + 恢复默认），QQ 群仍为纯文本")

        # 9.2 多 QQ 机器人绑定：自动识别登录 QQ、各发各绑定的群、绑定 QQ 不一致自动暂停、停用不连接
        mock2 = MockOneBot(qq=22222, nickname="二号机")
        await mock2.start(ob2_port)
        mock3 = MockOneBot(qq=6666, nickname="三号机")
        await mock3.start(ob3_port)
        new_cfg = res["state"]["config"]
        new_cfg["onebot"]["bindings"] = [
            {"id": "b1", "name": "机器人一", "enabled": True, "ws_url": f"ws://127.0.0.1:{ob_port}",
             "access_token": "", "bot_qq": 0, "group_id": group_id},
            {"id": "b2", "name": "机器人二", "enabled": True, "ws_url": f"ws://127.0.0.1:{ob2_port}",
             "access_token": "", "bot_qq": 22222, "group_id": group2},
            {"id": "b3", "name": "机器人三", "enabled": True, "ws_url": f"ws://127.0.0.1:{ob3_port}",
             "access_token": "", "bot_qq": 77777, "group_id": group3},
            {"id": "b4", "name": "停用的", "enabled": False, "ws_url": f"ws://127.0.0.1:{ob3_port}",
             "access_token": "", "bot_qq": 0, "group_id": 444444},
        ]
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res

        def bindings_ready(s: dict) -> bool:
            bs = s.get("onebot_bindings") or []
            if len(bs) != 4:
                return False
            return bool(bs[0].get("active") and bs[0].get("detected_qq") == 11111
                        and bs[1].get("active") and bs[1].get("detected_qq") == 22222
                        and bs[2].get("mismatch") and bs[2].get("detected_qq") == 6666
                        and bs[3].get("enabled") is False and not bs[3].get("connected"))

        state = await wait_state(session, base + "/api/state", bindings_ready, timeout=15.0)
        bs = state["onebot_bindings"]
        assert bs[0]["nickname"] == "一号机" and bs[1]["nickname"] == "二号机", bs
        assert bs[0]["group_id"] == group_id and bs[1]["group_id"] == group2 and bs[2]["group_id"] == group3
        assert bs[2]["bot_qq"] == 77777 and bs[2]["active"] is False and bs[2]["connected"] is True
        assert "不一致" in (bs[2].get("last_error") or ""), bs[2]
        assert state["onebot"]["connected"] is True and state["onebot"]["bindings_count"] == 4
        assert [a.get("action") for a in mock3.actions].count("get_login_info") == 1, mock3.actions

        # 游戏聊天 -> 两个已连接机器人各自发到自己的群；不一致 / 停用的不发
        await plugin_a.chat("小明", "多机器人测试", eos=XM_EOS, profile=XM_PROFILE)
        assert await mock.wait_group("[[龙域]] 小明: 多机器人测试") == "[[龙域]] 小明: 多机器人测试"
        act2 = await mock2.wait_group_action("[[龙域]] 小明: 多机器人测试")
        assert (act2.get("params") or {}).get("group_id") == group2, act2
        await plugin_b.expect_chat(DEFAULT_SENDER_XM, cross_body("多机器人测试"))
        await asyncio.sleep(0.4)
        assert not [a for a in mock3.actions if a.get("action") == "send_group_msg"], "登录 QQ 不一致的机器人不应发群"

        # 第二个群里的消息 -> 转发进游戏
        await mock2.push(group_event(group2, 50002, "二号群友", "来自二号群"))
        text2 = f"{col_player('二号群友')}: {col_msg('来自二号群')}"
        await plugin_a.expect_chat("QQ群", text2)
        await plugin_b.expect_chat("QQ群", text2)

        # 不一致机器人的群消息 -> 直接忽略（不转发、不回复）
        await mock3.push(group_event(group3, 50003, "三号群友", "/状态"))
        await plugin_a.expect_silence(0.6)
        assert not [a for a in mock3.actions if a.get("action") == "send_group_msg"], mock3.actions

        # 恢复单绑定，停掉多余 mock
        b_list = state["config"]["onebot"]["bindings"]
        new_cfg = state["config"]
        new_cfg["onebot"]["bindings"] = [b_list[0]]
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res
        await wait_state(session, base + "/api/state",
                         lambda s: len(s.get("onebot_bindings") or []) == 1 and s["onebot_bindings"][0].get("active"), timeout=15.0)
        await mock2.stop()
        mock2 = None
        await mock3.stop()
        mock3 = None
        await asyncio.sleep(0.3)
        print("[ok] 多 QQ 机器人绑定：自动识别登录 QQ、各发各自绑定的群、不一致自动暂停并告警、停用不连接")

        # 9.3 游戏内绑定（宽松指令）+ 群里「我的信息」「下线」+ 解绑
        # 未绑定 -> 我的信息 提示先绑定（@发送者）
        await mock.push(group_event(group_id, 123456789, "群友A", "我的信息"))
        act = await mock.wait_group_action("你还没有绑定游戏角色")
        segs = act["params"]["message"]
        assert isinstance(segs, list) and segs[0] == {"type": "at", "data": {"qq": "123456789"}}, segs
        assert "/bdqq 123456789" in flatten_msg(segs), flatten_msg(segs)

        usage = ("绑定格式：发 bdqq+你的QQ号 即可（如 /bdqq 123456789、bdqq123456789、绑定123456789，带不带 / 和空格都行）\n"
                 "如需解绑请发送：/bdqq 解绑")
        # 格式错误 -> 只私聊回执，不广播、不进群
        await plugin_a.chat("小明", "/bdqq abc", eos=XM_EOS, profile=XM_PROFILE)
        reply = await plugin_a.expect_chat("系统", usage)
        assert reply.get("target_eos") == XM_EOS, reply
        await plugin_b.expect_silence(0.5)
        assert mock.pop_action("/bdqq abc") is None, "绑定指令不应发到 QQ 群"

        # 不带 / 也不带空格：bdqq123456789 -> 同样绑定成功，私聊回执（target_eos 只给本人）
        await plugin_a.chat("小明", "bdqq123456789", eos=XM_EOS, profile=XM_PROFILE)
        reply = await plugin_a.expect_chat(
            "系统",
            "绑定成功！角色「小明」已绑定 QQ 123456789。\n在群里发送「我的信息」查看角色信息；发送「下线」可把自己踢下线。",
        )
        assert reply.get("target_eos") == XM_EOS, reply
        await plugin_b.expect_silence(0.5)
        assert mock.pop_action("绑定成功") is None and mock.pop_action("bdqq123456789") is None
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        assert st["players"]["bindings"] == 1 and st["players"]["profiles"] >= 1, st["players"]

        # 群里「我的信息」-> @发送者 + 角色卡片：默认只显示基础信息，附加字段不显示
        await mock.push(group_event(group_id, 123456789, "群友A", "我的信息"))
        act = await mock.wait_group_action("[角色名字] 小明")
        segs = act["params"]["message"]
        assert isinstance(segs, list) and segs[0] == {"type": "at", "data": {"qq": "123456789"}}, segs
        card = flatten_msg(segs)
        for expect in ("[角色名字] 小明", "[角色等级] 120", "[部落名称] 摸鱼联盟", "[所在地图] [龙域] (在线)",
                       "[角色ID] 11", "[累计在线]", "[最后上线]"):
            assert expect in card, (expect, card)
        for hidden in ("[部落ID]", "[SteamID]", "[绑定方式]", "[绑定时间]", "[归属地]"):
            assert hidden not in card, (hidden, card)
        # 这些信息仍然保存在本地 player_bindings.json（只是默认不在群里显示）
        saved_players = json.loads((tmp / "player_bindings.json").read_text(encoding="utf-8"))
        brec = saved_players["bindings"]["123456789"]
        bprof = saved_players["profiles"][brec["eos"]]
        assert brec.get("eos") == XM_EOS and brec.get("bound_at") and brec.get("method") == "游戏内绑定", brec
        assert int(bprof.get("tribe_id") or 0) == 22, bprof

        # 管理员在面板功能开关里打开「我的信息卡片显示内容」后，附加字段才显示
        _code, _st = await http_json(session, "GET", base + "/api/state")
        cfg2 = _st["config"]
        myinfo_keys = ("my_info_show_tribe_id", "my_info_show_steam_id", "my_info_show_bind_method",
                       "my_info_show_bind_time", "my_info_show_location")
        for k in myinfo_keys:
            cfg2["features"][k] = True
        code, res = await http_json(session, "POST", base + "/api/config", cfg2)
        assert code == 200, res
        await mock.push(group_event(group_id, 123456789, "群友A", "我的信息"))
        act = await mock.wait_group_action("[部落ID] 22")
        card_full = flatten_msg(act["params"]["message"])
        for expect in ("[部落ID] 22", f"[SteamID] {XM_EOS}", "[绑定方式] 游戏内绑定", "[绑定时间]", "[归属地] —"):
            assert expect in card_full, (expect, card_full)
        for k in myinfo_keys:
            cfg2["features"][k] = False
        code, res = await http_json(session, "POST", base + "/api/config", cfg2)
        assert code == 200, res

        # 群里「下线」-> 通过 RCON KickPlayer 踢下线
        rcon.commands.clear()
        await mock.push(group_event(group_id, 123456789, "群友A", "下线"))
        kicked = await mock.wait_group("下线成功")
        assert kicked.startswith("@123456789"), kicked
        assert f"KickPlayer {XM_EOS}" in rcon.commands, rcon.commands
        await mock.push(group_event(group_id, 123456789, "群友A", "我的信息"))
        act = await mock.wait_group_action("离线")
        assert "[所在地图] [龙域] (离线)" in flatten_msg(act["params"]["message"]), flatten_msg(act["params"]["message"])
        # 没绑定的 QQ 发「下线」-> 提示先绑定
        await mock.push(group_event(group_id, 424242, "路人乙", "下线"))
        await mock.wait_group("你还没有绑定游戏角色，无法下线")

        # 回归：「@机器人 下线」不能被资源查询拦截，要走和「下线」相同的踢人代码（含同时是资源群的群）
        def at_bot_event(gid: int, uid: int, nick: str, cmd: str) -> dict:
            ev = group_event(gid, uid, nick, "")
            ev["self_id"] = 11111
            ev["message"] = [
                {"type": "at", "data": {"qq": "11111"}},
                {"type": "text", "data": {"text": " " + cmd}},
            ]
            ev["raw_message"] = f"[CQ:at,qq=11111] {cmd}"
            return ev

        # 仅在绑定群（未加入资源群）时 @机器人 下线
        await mock.push(at_bot_event(group_id, 123456789, "群友A", "下线"))
        offline_kick = await mock.wait_group("你当前不在线（角色：小明）")
        assert offline_kick.startswith("@123456789"), offline_kick

        # 临时把绑定群也加入「资源分布」群号列表（复现用户截图里的场景）
        _c, _st = await http_json(session, "GET", base + "/api/state")
        cfg_rm_at = _st["config"]
        orig_rm_groups = list(cfg_rm_at["resource_map"].get("group_ids") or [])
        try:
            cfg_rm_at["resource_map"]["group_ids"] = orig_rm_groups + [group_id]
            _code, _res = await http_json(session, "POST", base + "/api/config", cfg_rm_at)
            assert _code == 200, _res

            # 未绑定 QQ：@机器人 下线 -> 提示绑定，而不是「没有认出来『下线』这个资源或龙」
            mock.pop_action("没有认出来")
            await mock.push(at_bot_event(group_id, 424242, "路人乙", "下线"))
            await mock.wait_group("你还没有绑定游戏角色，无法下线")
            assert mock.pop_action("没有认出来") is None, mock.group_messages()

            # 已绑定且在线的另一个玩家：@机器人 下线 -> RCON KickPlayer 真正踢下线
            hex_eos = "0000abcd1234abcd1234abcd1234abcd"
            join_hex = f"[2026.12.26-09.10.01:100][1]2026.12.26_09.10.01: 测试乙 [UniqueNetId:{hex_eos} Platform:None] joined this ARK!\n"
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(join_hex)
            await mock.wait_group("测试乙 进入了游戏")
            await plugin_a.chat("测试乙", f"/bdqq 424243", eos=hex_eos, profile={"level": 80})
            await plugin_a.expect_chat("系统", f"绑定成功！角色「测试乙」已绑定 QQ 424243。\n在群里发送「我的信息」查看角色信息；发送「下线」可把自己踢下线。")
            rcon.commands.clear()
            await mock.push(at_bot_event(group_id, 424243, "群友乙", "下线"))
            at_kicked = await mock.wait_group("下线成功")
            assert at_kicked.startswith("@424243"), at_kicked
            assert f"KickPlayer {hex_eos}" in rcon.commands, rcon.commands
            assert mock.pop_action("没有认出来") is None, mock.group_messages()

            # @机器人 资源查询在资源群里依然正常工作（不受指令白名单影响）
            await mock.push(at_bot_event(group_id, 424243, "群友乙", "畸变 黑珍珠"))
            at_map_act = await mock.wait_group_action("【畸变 · 黑珍珠】", timeout=15.0)
            assert image_segs(at_map_act), at_map_act

            # 清理测试乙的绑定
            await plugin_a.chat("测试乙", "/bdqq 解绑", eos=hex_eos)
            await plugin_a.expect_chat("系统", "已解除当前角色的 QQ 绑定。")
        finally:
            cfg_rm_at["resource_map"]["group_ids"] = orig_rm_groups
            _code, _res = await http_json(session, "POST", base + "/api/config", cfg_rm_at)
            assert _code == 200, _res

        # /bdqq 解绑
        await plugin_a.chat("小明", "/bdqq 解绑", eos=XM_EOS, profile=XM_PROFILE)
        reply = await plugin_a.expect_chat("系统", "已解除当前角色的 QQ 绑定。")
        assert reply.get("target_eos") == XM_EOS, reply
        await mock.push(group_event(group_id, 123456789, "群友A", "我的信息"))
        await mock.wait_group("你还没有绑定游戏角色")

        # 其它宽松写法：/bd 123456789、绑定 123456789、/绑定123456789、绑定解绑
        bind_ok = "绑定成功！角色「小明」已绑定 QQ 123456789。\n在群里发送「我的信息」查看角色信息；发送「下线」可把自己踢下线。"
        for idx, txt in enumerate(("/bd 123456789", "绑定 123456789", "/绑定123456789")):
            if idx:
                await plugin_a.chat("小明", "/bdqq 解绑", eos=XM_EOS, profile=XM_PROFILE)
                await plugin_a.expect_chat("系统", "已解除当前角色的 QQ 绑定。")
            await plugin_a.chat("小明", txt, eos=XM_EOS, profile=XM_PROFILE)
            r = await plugin_a.expect_chat("系统", bind_ok)
            assert r.get("target_eos") == XM_EOS, (txt, r)
        await plugin_a.chat("小明", "绑定解绑", eos=XM_EOS, profile=XM_PROFILE)
        reply = await plugin_a.expect_chat("系统", "已解除当前角色的 QQ 绑定。")
        assert reply.get("target_eos") == XM_EOS, reply
        await mock.push(group_event(group_id, 123456789, "群友A", "我的信息"))
        await mock.wait_group("你还没有绑定游戏角色")
        await plugin_b.expect_silence(0.4)
        print("[ok] 宽松绑定指令/解绑、群里「我的信息」卡片（附加字段默认隐藏且可开关）、群里「下线」RCON 踢人 均正常")

        # 9.4 定时清野 / 存档：立即执行接口 + 失败原因 + 下次执行时间
        rcon.commands.clear()
        code, res = await http_json(session, "POST", base + "/api/tasks/run", {"kind": "wipe"})
        assert code == 200 and res.get("ok") is True, (code, res)
        rr = res["result"]
        assert rr["kind"] == "wipe" and rr["scheduled"] is False and rr["ok"] is True, rr
        assert rr["results"][0]["map"] == "Server2" and rr["results"][0]["ok"] is True, rr
        assert rr["results"][0]["reply"] == "OK", rr
        assert rcon.commands == ["DestroyWildDinos"], rcon.commands
        # 清理野生龙结束后自动在 QQ 群提醒（本用例里 Server2 成功、Server3 未配置 RCON → 部分成功提醒）
        wmsg = await mock.wait_group("清理野生龙")
        assert wmsg == "清理野生龙完成：1 张成功，1 张失败（Server3）", wmsg
        code, res = await http_json(session, "POST", base + "/api/tasks/run", {"kind": "save"})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert rcon.commands == ["DestroyWildDinos", "SaveWorld"], rcon.commands
        st = res["state"]
        assert st["tasks"]["last_result"]["kind"] == "save" and st["tasks"]["last_result"]["ok"] is True, st["tasks"]
        code, res = await http_json(session, "POST", base + "/api/tasks/run", {"kind": "bad"})
        assert code == 400 and res.get("ok") is False, (code, res)

        new_cfg = st["config"]
        new_cfg["tasks"]["target"] = "NoSuchMap"
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        rcon.commands.clear()
        code, res = await http_json(session, "POST", base + "/api/tasks/run", {"kind": "wipe"})
        assert code == 200 and res.get("ok") is False, (code, res)
        bad = res["result"]["results"][0]
        assert bad["ok"] is False and "GameUserSettings.ini" in bad["message"], bad
        assert rcon.commands == []

        new_cfg = res["state"]["config"]
        new_cfg["tasks"].update({"wipe_enabled": True, "save_enabled": True, "mode": "daily",
                                 "daily_times": ["04:00", "16:00"], "target": "all", "announce": True,
                                 "announce_minutes": [10, 5, 1]})
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        tk_state = res["state"]["tasks"]
        assert tk_state["next_run"] is not None and tk_state["next_run_text"], tk_state
        assert ("04:00" in tk_state["next_run_text"]) or ("16:00" in tk_state["next_run_text"]), tk_state["next_run_text"]
        # 测完关掉定时，避免测试期间刚好到点
        new_cfg = res["state"]["config"]
        new_cfg["tasks"].update({"wipe_enabled": False, "save_enabled": False})
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        await wait_state(session, base + "/api/state", lambda s: s["tasks"]["next_run"] is None, timeout=5.0)
        print("[ok] 定时清野/存档：立即执行（DestroyWildDinos / SaveWorld）、失败原因提示、下次执行时间均正常")

        # 9.4b 存档备份（自定义位置）+ 自动删除旧备份（只删本程序 CrossChatAutoSaves 里匹配命名的过期文件）
        bak_root = tmp / "backup_saves"
        inst_bak = tmp / "backup_instances" / "Server2"
        arks = inst_bak / "ShooterGame" / "Saved" / "SavedArks" / "Astraeos_WP"
        arks.mkdir(parents=True, exist_ok=True)
        src_ark = arks / "Astraeos_WP.ark"
        src_ark.write_bytes(b"ARK-SAVE-DATA" * 100)
        # 游戏自己轮转出来的历史备份快照（点一次「立即存档」时不应该被一起复制）+ 目录里另一张图的主存档
        snap1 = arks / "Astraeos_WP_26.12.2026_16.23.18.ark"
        snap2 = arks / "Astraeos_WP_20261228-010203.ark"
        snap1.write_bytes(b"ARK-OLD-SNAPSHOT-1" * 50)
        snap2.write_bytes(b"ARK-OLD-SNAPSHOT-2" * 50)
        other_main = arks / "TheIsland_WP.ark"
        other_main.write_bytes(b"OTHER-MAP-SAVE" * 50)
        old_ts = time.time() - 3600
        os.utime(snap1, (old_ts - 20, old_ts - 20))
        os.utime(snap2, (old_ts - 10, old_ts - 10))
        os.utime(other_main, (old_ts, old_ts))   # 不是刚 SaveWorld 的那张图 → 不应备份
        auto_dir = bak_root / "CrossChatAutoSaves" / "Server2"
        auto_dir.mkdir(parents=True, exist_ok=True)
        old_stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - 3 * 86400))
        new_stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - 60))
        old_own = auto_dir / f"CrossChat_Astraeos_WP_{old_stamp}.ark"
        new_own = auto_dir / f"CrossChat_Astraeos_WP_{new_stamp}.ark"
        old_own.write_bytes(b"old")
        new_own.write_bytes(b"new")
        keep_names = ["Astraeos_WP.ark", "Astraeos_WP_26.12.2026_16.23.18.arkrbf",
                      f"OtherTool_{old_stamp}.ark", "readme.txt"]
        for nm in keep_names:
            (auto_dir / nm).write_bytes(b"other")
        new_cfg = res["state"]["config"]
        new_cfg["servers_root"] = str(tmp / "backup_instances")
        new_cfg["tasks"]["target"] = "Server2"
        new_cfg["save_backup"].update({"enabled": True, "dir": str(bak_root),
                                       "auto_delete_enabled": True, "keep_days": 1, "wait_seconds": 0})
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, (code, res)
        files_before_save = {p.name for p in auto_dir.iterdir()}
        rcon.commands.clear()
        code, res = await http_json(session, "POST", base + "/api/tasks/run", {"kind": "save"})
        assert code == 200 and res.get("ok") is True, (code, res)
        rr = res["result"]
        assert [x["map"] for x in rr["results"]] == ["Server2"], rr["results"]
        bk = rr["results"][0].get("backup") or {}
        # 点一次「立即存档」只会多出 1 份当前主存档；游戏自带的历史备份快照 / 其它地图主存档都不会被复制
        assert bk.get("enabled") is True and bk.get("ok") is True and len(bk.get("copied") or []) == 1, bk
        assert bk.get("skipped") == 2, bk
        files_after_save = {p.name for p in auto_dir.iterdir()}
        assert len(files_after_save - files_before_save) == 1, files_after_save - files_before_save
        copied = Path(bk["copied"][0])
        assert copied.is_file() and copied.read_bytes() == src_ark.read_bytes(), copied
        assert copied.parent == auto_dir and copied.name.startswith("CrossChat_Astraeos_WP_") and copied.name.endswith(".ark"), copied
        assert "已跳过游戏自带的 2 个历史备份快照" in bk.get("message", ""), bk.get("message")
        assert not old_own.exists(), "超过保留天数的本程序旧备份应被自动删除"
        assert new_own.exists(), "未超过保留天数的备份不应删除"
        for nm in keep_names:
            assert (auto_dir / nm).exists(), f"非本程序自动备份不应被删除: {nm}"
        assert src_ark.exists(), "游戏自身存档文件不应被删除/移动"
        snap = res["state"]["tasks"]["last_result"]["results"][0]
        assert snap["backup"]["ok"] is True and "已备份 1 个" in snap["backup"]["message"], snap
        # 备份目录填相对路径：备份失败并提示，但不影响 SaveWorld 本身
        new_cfg = res["state"]["config"]
        new_cfg["save_backup"]["dir"] = "relative_dir"
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        code, res = await http_json(session, "POST", base + "/api/tasks/run", {"kind": "save"})
        assert code == 200 and res.get("ok") is True, (code, res)
        bk2 = res["result"]["results"][0].get("backup") or {}
        assert bk2.get("ok") is False and "绝对路径" in bk2.get("message", ""), bk2
        # 恢复测试前设置（关闭备份、目标恢复 all、根目录清空）
        new_cfg = res["state"]["config"]
        new_cfg["save_backup"].update({"enabled": False, "dir": "", "auto_delete_enabled": False, "keep_days": 7})
        new_cfg["tasks"]["target"] = "all"
        new_cfg["servers_root"] = ""
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        print("[ok] 存档备份：SaveWorld 成功后复制 .ark 到自定义目录；自动删除只删本程序过期的 CrossChat_*.ark，游戏/开服器/其它软件文件不动")

        # 9.5 游戏插件 CrossChat.dll：上传 / 扫描实例 / 一键部署
        servers_root = tmp / "servers"
        for inst_name, with_ark in (("Server2", True), ("Server3", True), ("NoArk", False)):
            win64 = servers_root / inst_name / "ShooterGame" / "Binaries" / "Win64"
            win64.mkdir(parents=True, exist_ok=True)
            if with_ark:
                (win64 / "ArkApi").mkdir(exist_ok=True)
        # 开服器 profile（临时）：Server2 在开服器里叫 JB；状态接口应识别出 asm_name（ServerN ↔ 开服器名字）
        prof_dir = tmp / "Profiles"
        prof_dir.mkdir(parents=True, exist_ok=True)
        (prof_dir / "jb.profile").write_text(json.dumps({
            "ProfileID": "jb-id", "ProfileName": "JB",
            "InstallDirectory": str(servers_root / "Server2"), "ServerMap": "Astraeos_WP",
        }, ensure_ascii=False), encoding="utf-8")
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        new_cfg = st["config"]
        new_cfg["servers_root"] = str(servers_root)
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200, res
        st2 = (await http_json(session, "GET", base + "/api/state"))[1]
        map_s2 = {m["name"]: m for m in st2["maps"]}["Server2"]
        assert map_s2["asm_name"] == "JB" and map_s2["asm_folder"] == "Server2" and map_s2["asm_id"] == "jb-id", map_s2
        print("[ok] 开服器名字识别：Server2 → JB（state.maps[].asm_name，日志路径/实例目录匹配 Profiles/*.profile）")
        # 上传不是 DLL 的文件 -> 400，提示需要 MZ 头的 DLL
        async with session.post(base + "/api/plugin/upload", data=b"not a dll" * 400,
                                headers={"Content-Type": "application/octet-stream"}) as r:
            body = await r.json()
            assert r.status == 400 and body.get("ok") is False and "MZ" in body.get("error", ""), (r.status, body)
        fake_dll = b"MZ" + b"\x90" * 6000
        async with session.post(base + "/api/plugin/upload", data=fake_dll,
                                headers={"Content-Type": "application/octet-stream"}) as r:
            body = await r.json()
            assert r.status == 200 and body.get("ok") is True, (r.status, body)
            assert body["path"].endswith("CrossChat.dll") and body["size"] == len(fake_dll), body
            assert body["state"]["plugin"]["dll_found"] is True, body["state"]["plugin"]
        # 刷新扫描实例
        code, res = await http_json(session, "POST", base + "/api/plugin/refresh", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert sorted(x["name"] for x in res["plugin"]["instances"]) == ["NoArk", "Server2", "Server3"], res["plugin"]["instances"]
        # 一键部署
        code, res = await http_json(session, "POST", base + "/api/plugin/deploy", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        by_name = {x["name"]: x for x in res["result"]["results"]}
        assert by_name["Server2"]["ok"] and by_name["Server3"]["ok"], by_name
        assert by_name["NoArk"]["ok"] is False and "ArkApi" in by_name["NoArk"]["message"], by_name["NoArk"]
        for inst_name in ("Server2", "Server3"):
            pdir = servers_root / inst_name / "ShooterGame" / "Binaries" / "Win64" / "ArkApi" / "Plugins" / "CrossChat"
            assert (pdir / "CrossChat.dll").read_bytes() == fake_dll
            assert (pdir / "CrossChat.dll.arkapi").read_bytes() == fake_dll
            pinfo = json.loads((pdir / "PluginInfo.json").read_text(encoding="utf-8"))
            assert "FullName" in pinfo, pinfo
            pcfg = json.loads((pdir / "config.json").read_text(encoding="utf-8"))
            assert pcfg["MapName"] == inst_name and pcfg["HubPort"] == hub_port and pcfg["HubHost"] == "127.0.0.1", pcfg
            assert pcfg["ServerPort"] == 0 and pcfg["ForwardModes"] == [0] and pcfg["HeartbeatSeconds"] == 15, pcfg
        # 已有插件 config.json 不覆盖
        pdir = servers_root / "Server2" / "ShooterGame" / "Binaries" / "Win64" / "ArkApi" / "Plugins" / "CrossChat"
        (pdir / "config.json").write_text(json.dumps({"MapName": "自定义", "custom": 1}, ensure_ascii=False), encoding="utf-8")
        code, res = await http_json(session, "POST", base + "/api/plugin/deploy", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert json.loads((pdir / "config.json").read_text(encoding="utf-8"))["MapName"] == "自定义"
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        inst = {x["name"]: x for x in st["plugin"]["instances"]}
        assert inst["Server2"]["installed"] is True and inst["Server2"]["dll_size"] == len(fake_dll), inst["Server2"]
        assert inst["Server2"]["arkapi"] is True and inst["NoArk"]["arkapi"] is False
        print("[ok] 插件部署：上传校验 / 实例扫描 / 一键部署（.arkapi + PluginInfo + config.json，不覆盖已有配置）")

        # 9.5b 自动寻找服务器实例根目录（填错成开服器目录也能一键找到并部署）
        asm_data = tmp / "asmdata_discover"
        for inst_name, kind in (("MapA", "ark"), ("MapB", "exe")):
            idir = asm_data / "Servers" / inst_name / "ShooterGame"
            (idir / "Binaries" / "Win64").mkdir(parents=True, exist_ok=True)
            if kind == "ark":
                (idir / "Binaries" / "Win64" / "ArkApi").mkdir(exist_ok=True)
            else:
                (idir / "Binaries" / "Win64" / "ArkAscendedServer.exe").write_bytes(b"MZ")
        asm_profiles = asm_data / "Profiles"
        asm_profiles.mkdir(parents=True, exist_ok=True)
        extra_inst = tmp / "asm_extra" / "CustomMap"
        (extra_inst / "ShooterGame" / "Binaries" / "Win64" / "ArkApi").mkdir(parents=True, exist_ok=True)
        (asm_profiles / "CustomMap.profile").write_text(
            json.dumps({"InstallDirectory": str(extra_inst).replace("\\", "\\\\")}, ensure_ascii=False), encoding="utf-8")
        asm_prog = tmp / "方舟飞升开服器1.2版本"
        asm_prog.mkdir(parents=True, exist_ok=True)
        (asm_prog / "userconfig.json").write_text(
            json.dumps({"ConfigDirectory": str(asm_profiles), "DataDir": str(asm_data)}, ensure_ascii=False), encoding="utf-8")
        # 先把根目录清空，模拟用户没保存/填错路径
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        cfg0 = st["config"]
        cfg0["servers_root"] = ""
        code, res = await http_json(session, "POST", base + "/api/config", cfg0)
        assert code == 200, res
        # 自动寻找：提示路径填的是开服器程序目录（不是实例根目录）
        code, res = await http_json(session, "POST", base + "/api/plugin/discover", {"hint": str(asm_prog)})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert res["best"] == str(asm_data / "Servers"), res["best"]
        found_roots = {r["path"]: r for r in res["roots"]}
        assert found_roots[str(asm_data / "Servers")]["instances"] == ["MapA", "MapB"], found_roots
        assert found_roots[str(asm_data / "Servers")]["arkapi"] == 1
        assert str(extra_inst.parent) in found_roots, "profile 里的 InstallDirectory 也应被找到"
        assert sorted(x["name"] for x in res["instances"]) == ["CustomMap", "MapA", "MapB"], res["instances"]
        assert res["state"]["config"]["servers_root"] == str(asm_data / "Servers"), res["state"]["config"]["servers_root"]
        assert sorted(x["name"] for x in res["state"]["plugin"]["instances"]) == ["MapA", "MapB"], res["state"]["plugin"]["instances"]
        # 部署时把输入框里的错误路径（开服器目录）带上来：应自动改用发现到的根目录并部署成功
        code, res = await http_json(session, "POST", base + "/api/plugin/deploy", {"root": str(asm_prog)})
        assert code == 200 and res.get("ok") is True, (code, res)
        assert res["result"]["root"] == str(asm_data / "Servers"), res["result"].get("root")
        by_name = {x["name"]: x for x in res["result"]["results"]}
        assert by_name["MapA"]["ok"] is True and "MapB" in by_name and by_name["MapB"]["ok"] is False, by_name
        assert (asm_data / "Servers" / "MapA" / "ShooterGame" / "Binaries" / "Win64" / "ArkApi"
                / "Plugins" / "CrossChat" / "CrossChat.dll").read_bytes() == fake_dll
        assert res["state"]["config"]["servers_root"] == str(asm_data / "Servers")
        html_text = await (await session.get(base + "/")).text()
        assert "自动寻找服务器路径" in html_text and "plugin-discover-btn" in html_text
        # 恢复原来的 servers_root，供后面的退出保存断言使用
        st = (await http_json(session, "GET", base + "/api/state"))[1]
        cfg1 = st["config"]
        cfg1["servers_root"] = str(servers_root)
        code, res = await http_json(session, "POST", base + "/api/config", cfg1)
        assert code == 200 and res["state"]["config"]["servers_root"] == str(servers_root)
        print("[ok] 自动寻找服务器路径：开服器 userconfig.json / *.profile / 磁盘扫描、找不到时提示、部署自动纠正根目录")

        # 9.6 运行日志接口
        code, res = await http_json(session, "GET", base + "/api/logs?lines=2000")
        assert code == 200 and res.get("ok") is True and res.get("exists") is True, res.get("ok")
        assert "CrossChat Bot v" in res["text"] and res["lines"] > 0, res["text"][:200]
        assert "CrossChat.dll" in res["text"], "插件部署记录应写入运行日志"
        assert res["size"] > 0 and res["path"].endswith("crosschat.log"), res
        async with session.get(base + "/api/logs/download") as r:
            raw = await r.read()
            assert r.status == 200
            assert r.headers.get("Content-Disposition", "").startswith("attachment"), r.headers
            assert b"CrossChat" in raw and len(raw) > 0
        code, res = await http_json(session, "GET", base + "/api/logs?lines=abc")
        assert code == 200 and res.get("ok") is True
        print("[ok] 运行日志接口：查看尾部 / 下载日志文件 正常")

        # 9.7 NapCat 一键安装面板 API：未安装时启动报错 → 本地假 NapCat 启动 / 自动写入 OneBot 配置 / 停止
        # 先断开 mock OneBot，模拟“还没有 QQ 机器人登录”的状态
        await mock.stop()
        await wait_state(session, base + "/api/state", lambda s: s["onebot"]["connected"] is False, timeout=10.0)
        code, res = await http_json(session, "POST", base + "/api/napcat/launch", {})
        assert code == 400 and res.get("ok") is False and "安装" in res.get("error", ""), (code, res)
        state = (await http_json(session, "GET", base + "/api/state"))[1]
        assert state["napcat"]["phase"] == "idle" and state["napcat"]["installed"] is False, state["napcat"]

        nc_dir = tmp / "napcat"
        fake_shell = nc_dir / "NapCat.Fake.Shell"
        fake_cfg_dir = fake_shell / "versions" / "9.9.9-1" / "resources" / "app" / "napcat" / "config"
        fake_cfg_dir.mkdir(parents=True)
        (fake_cfg_dir / "webui.json").write_text(json.dumps({"host": "127.0.0.1", "port": 6099, "token": "webtok"}), encoding="utf-8")
        (fake_shell / "napcat.bat").write_text(
            "@echo off\r\n"
            "echo [info] [NapCat] [WebUi] WebUi User Panel Url: http://127.0.0.1:6099/webui?token=e2etoken\r\n"
            "ping -n 90 127.0.0.1 >nul\r\n",
            encoding="utf-8",
        )
        fake_qq = tmp / "QQ" / "QQ.exe"
        fake_qq.parent.mkdir(parents=True, exist_ok=True)
        fake_qq.write_bytes(b"MZ")
        new_cfg = state["config"]
        new_cfg["napcat"] = {"install_dir": str(nc_dir), "source": "auto", "qq_path": str(fake_qq)}
        code, res = await http_json(session, "POST", base + "/api/config", new_cfg)
        assert code == 200 and res.get("ok") is True, res
        assert json.loads(cfg_path.read_text(encoding="utf-8"))["napcat"]["install_dir"] == str(nc_dir)

        code, res = await http_json(session, "POST", base + "/api/napcat/launch", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        nc_state = await wait_state(
            session, base + "/api/state",
            lambda s: s["napcat"]["phase"] == "waiting_login" and s["napcat"]["running"] and "e2etoken" in s["napcat"]["webui_url"],
            timeout=15.0,
        )
        nc = nc_state["napcat"]
        assert nc["installed"] is True and nc["connected"] is False, nc
        assert nc["webui_url"] == "http://127.0.0.1:6099/webui?token=e2etoken", nc["webui_url"]
        onebot_cfg = json.loads((fake_cfg_dir / "onebot11.json").read_text(encoding="utf-8"))
        servers = onebot_cfg["network"]["websocketServers"]
        assert len(servers) == 1 and servers[0]["port"] == ob_port and servers[0]["enable"] is True, servers
        assert servers[0]["host"] == "127.0.0.1" and servers[0]["messagePostFormat"] == "array", servers[0]
        print("[ok] NapCat 面板 API：未安装拦截 / 启动 / 自动写入 OneBot 配置 / 识别 WebUI 地址")

        code, res = await http_json(session, "POST", base + "/api/napcat/stop", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        nc_stopped = await wait_state(
            session, base + "/api/state",
            lambda s: s["napcat"]["installed"] is True and s["napcat"]["running"] is False and s["napcat"]["phase"] == "installed",
            timeout=10.0,
        )
        assert nc_stopped["napcat"]["phase"] == "installed"
        print("[ok] NapCat 面板 API：停止后回到「已安装」状态")

        # 10. 面板「退出程序」：优雅退出；退出后确认配置已持久化（maps 自动合并 + 新字段仍生效）
        code, res = await http_json(session, "POST", base + "/api/shutdown", {})
        assert code == 200 and res.get("ok") is True, (code, res)
        for _ in range(50):
            if proc.poll() is not None:
                break
            await asyncio.sleep(0.2)
        assert proc.poll() is not None, "shutdown 后进程未退出"
        assert proc.poll() == 0, f"shutdown 后异常退出（退出码 {proc.poll()}，应为 0）"
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved["features"]["game_chat_to_qq"] is True
        assert any(m["name"] == "Server3" for m in saved["maps"]), saved["maps"]
        assert saved["servers_root"] == str(servers_root)
        assert saved["auto_start"]["base_url"] == panel.url and saved["auto_start"]["key"] == "testkey"
        assert saved["tasks"]["wipe_enabled"] is False and saved["tasks"]["target"] == "all"
        assert saved["tasks"]["daily_times"] == ["04:00", "16:00"] and saved["tasks"]["announce_minutes"] == [10, 5, 1]
        m2 = next(m for m in saved["maps"] if m["name"] == "Server2")
        assert m2["rcon_port"] == rcon.port and m2["rcon_password"] == "testpw", m2
        # 玩家的 QQ 绑定档案也已落盘
        bind_file = cfg_path.parent / "player_bindings.json"
        assert bind_file.is_file(), bind_file
        print("[ok] 面板退出程序接口正常（进程已优雅退出），配置持久化正常")

        print("\n全部端到端测试通过 ✅")
    finally:
        await plugin_a.close()
        await plugin_b.close()
        await session.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        out_file.close()
        await mock.stop()
        if mock2 is not None:
            await mock2.stop()
        if mock3 is not None:
            await mock3.stop()
        await rcon.stop()
        await panel.stop()
        try:
            if dll_backup is None:
                dll_path.unlink(missing_ok=True)
            else:
                dll_path.write_bytes(dll_backup)
        except OSError:
            pass
        print("bot 日志:", tmp / "bot.log")


def test_snowluma_unit() -> None:
    """SnowLuma 一键部署纯本地逻辑：模式规范化、WS 配置解析、本地离线包过滤 Lite、EULA 勾选与自动同步 Token。"""
    import zipfile

    tmp = Path(tempfile.mkdtemp(prefix="crosschat_sl_unit_"))
    try:
        assert botmod.normalize_config({"napcat": {"mode": "snowluma"}})["napcat"]["mode"] == "snowluma"
        assert botmod.normalize_config({"napcat": {"mode": "SL"}})["napcat"]["mode"] == "snowluma"
        ncfg = botmod.normalize_config({"snowluma": {"webui_port": "abc", "ws_port": 0}})
        assert ncfg["snowluma"]["webui_port"] == 5099 and ncfg["snowluma"]["ws_port"] == 3001
        assert ncfg["snowluma"]["mirrors"], "默认应带国内镜像源列表"

        sl_dir = tmp / "sl_install"
        (sl_dir / "config").mkdir(parents=True)
        (sl_dir / "config" / "onebot.json").write_text(json.dumps({
            "networks": {"wsServers": [
                {"name": "ws-default", "host": "127.0.0.1", "port": 3001, "path": "/", "accessToken": "tok_global"},
            ]},
        }), encoding="utf-8")
        (sl_dir / "config" / "onebot_123456.json").write_text(json.dumps({
            "networks": {"wsServers": [
                {"name": "ws-main", "host": "0.0.0.0", "port": 39123, "path": "onebot", "accessToken": "tok_uin"},
                {"name": "ws-off", "port": 39999, "accessToken": "x", "enabled": False},
                {"name": "ws-api", "port": 39998, "accessToken": "x", "role": "Api"},
            ]},
        }), encoding="utf-8")
        eps = botmod.read_snowluma_ws_endpoints(sl_dir)
        by_url = {e["ws_url"]: e for e in eps}
        assert by_url.get("ws://127.0.0.1:3001", {}).get("access_token") == "tok_global", eps
        assert by_url.get("ws://127.0.0.1:39123/onebot", {}).get("access_token") == "tok_uin", eps
        assert all(e["port"] not in (39999, 39998) for e in eps), eps

        # bundled_zip：跳过 Lite 包，只认带 node.exe/index.mjs/native 原生模块的完整包（放在 install_dir/downloads 下）
        dl_dir = sl_dir / "downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        lite_zip = dl_dir / "SnowLuma-v2.4.2-win-x64-lite.zip"
        with zipfile.ZipFile(lite_zip, "w") as z:
            z.writestr("index.mjs", "// fake")
        full_zip = dl_dir / "SnowLuma-v2.4.2-win-x64.zip"
        with zipfile.ZipFile(full_zip, "w") as z:
            z.writestr("index.mjs", "// fake")
            z.writestr("native/snowluma-win32-x64.node", b"fake-bin")
        # 解压目录结构也准备好，让 has_install 为 True（供 status 检查）
        (sl_dir / "index.mjs").write_text("// fake", encoding="utf-8")
        (sl_dir / "native").mkdir(exist_ok=True)
        (sl_dir / "native" / "snowluma-win32-x64.node").write_bytes(b"fake")

        cfg_path = tmp / "config.json"
        cfg = botmod.normalize_config({
            "napcat": {"mode": "snowluma"},
            "snowluma": {"install_dir": str(sl_dir), "webui_port": 15099},
            "onebot": {"ws_url": "ws://127.0.0.1:39123/onebot", "access_token": "stale_tok", "group_id": 987654321},
        })
        bridge = botmod.Bridge(cfg_path, cfg)
        slm = bridge.snowluma
        # node.exe 补齐到临时安装目录以便通过 find_root（不需要真运行）
        (sl_dir / "node.exe").write_bytes(b"MZ")
        got_zip = slm.bundled_zip()
        assert got_zip is not None and got_zip.name == "SnowLuma-v2.4.2-win-x64.zip", got_zip

        # 未勾选 EULA 时拒绝启动部署
        raised = False
        try:
            slm.start_deploy(force=False, accept_eula=False)
        except ValueError:
            raised = True
        assert raised, "未同意 EULA 时应拒绝自动部署"
        assert slm.task is None

        # 自动同步 OneBot 配置：把当前 ws_url 对应的 SnowLuma Token 同步进 bindings[0] 并保存，不破坏目标群号
        async def _noop_restart():
            return None
        bridge.onebot.restart = _noop_restart  # type: ignore[method-assign]
        asyncio.run(slm._sync_onebot_config())
        b0 = bridge.config["onebot"]["bindings"][0]
        assert b0["ws_url"] == "ws://127.0.0.1:3001" and b0["access_token"] == "tok_global", b0
        assert b0["group_id"] == 987654321, b0
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved["onebot"]["bindings"][0]["access_token"] == "tok_global", saved["onebot"]
        # 指定优先 ws_port 后会切到对应端点的 ws_url 与 Token
        bridge.config["snowluma"]["ws_port"] = 39123
        slm._last_sync_ts = 0.0
        asyncio.run(slm._sync_onebot_config())
        b0 = bridge.config["onebot"]["bindings"][0]
        assert b0["ws_url"] == "ws://127.0.0.1:39123/onebot" and b0["access_token"] == "tok_uin", b0

        st = slm.status()
        assert st["sl_mode"] == "snowluma" and "sl_mode" in st and isinstance(st["webui_password"], str) and len(st["webui_password"]) >= 10
        print("[ok] SnowLuma 一键部署本地配置/镜像/校验与自动同步单元测试通过")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_help_and_notice_cmds_unit() -> None:
    """v1.8.6：帮助文案精简、只@不说话显示帮助、单独感叹号静默、@机器人查询方舟更新/汉化补丁（未开启无视）。"""
    tmp = Path(tempfile.mkdtemp(prefix="crosschat_help_notice_"))
    try:
        gid = 100200
        bridge = botmod.Bridge(tmp / "config.json", botmod.normalize_config({
            "onebot": {"ws_url": "ws://127.0.0.1:59991", "group_id": gid},
            "features": {"resource_map": True},
            "resource_map": {"group_ids": [gid]},
            "ark_update": {"enabled": False, "group_ids": [999999]},
            "hanhua_update": {"enabled": False, "group_ids": [888888]},
        }))

        class FakeClient:
            def __init__(self):
                self.binding = {"group_id": gid}
                self.mismatch = False
                self.detected_qq = 11111
                self.sent = []

            async def send_to_group(self, group_id, text="", at_qq=None, image=None):
                self.sent.append((int(group_id), str(text)))
                return True

        fc = FakeClient()
        self_id = 11111

        def make_event(text_body, at=False):
            msg = []
            if at:
                msg.append({"type": "at", "data": {"qq": str(self_id)}})
            msg.append({"type": "text", "data": {"text": (" " if at and text_body else "") + text_body}})
            return {"post_type": "message", "message_type": "group", "group_id": gid,
                    "user_id": 10001, "self_id": self_id, "sender": {"nickname": "测试"},
                    "message": msg, "raw_message": ""}

        async def run_case(text_body, at=False):
            n = len(fc.sent)
            await bridge.on_qq_group_message(make_event(text_body, at), fc)
            await asyncio.sleep(0.05)
            return [t for g, t in fc.sent[n:] if g == gid]

        # 1. 帮助内容：删除 /状态、不用打分布、/地图，绑定说明只保留两句
        help_txt = asyncio.run(run_case("帮助", False))[0]
        assert help_txt == bridge.render_help()
        for gone in ("/状态", "不用打「分布」", "/地图 查看支持查询的全部地图", "123456789 都行",
                     "特殊点位", "不会转发到游戏", "/分布 地图 龙名"):
            assert gone not in help_txt, (gone, help_txt)
        assert "· /分布 地图 资源或龙名 查看资源或龙的分布图" in help_txt, help_txt
        assert "游戏里在公屏发送 bdqq+你的QQ号 可绑定角色\n/bdqq 解绑 可解除绑定" in help_txt, help_txt

        # 2. 只 @ 机器人不说话 → 帮助说明，不是方舟助手长菜单
        out = asyncio.run(run_case("", True))
        assert len(out) == 1 and out[0] == help_txt, out

        # 3. 单独发感叹号（不 @）→ 完全不回复；ark_maps.respond 直接返回 None
        assert asyncio.run(run_case("！", False)) == []
        assert asyncio.run(run_case("!", False)) == []
        am = botmod.ArkMaps(ROOT / "bridge" / "mapdata", tmp / "map_cache", None)
        assert am.respond("！") is None and am.respond("!") is None

        # 3b. 感叹号/斜杠后随便加字不再触发资源/龙查询：必须按提示词（/分布 等）或 @机器人 才触发
        for bad_q in ("！南巨", "!南巨", "！！野人", "！泰克南方巨兽龙", "！龙国 南巨",
                      "!分布 畸变 聚合物", "！分布 龙国 南巨", "/南巨", "！！你知道我家在那"):
            assert am.respond(bad_q) is None, bad_q
            assert asyncio.run(run_case(bad_q, False)) == [], bad_q
        for q in ("/分布 龙国 南巨", "分布 龙国 南巨", "/资源 黑珍珠"):
            r_ok = am.respond(q)
            assert r_ok is not None and r_ok.get("type") in ("image", "text"), (q, r_ok)
        r_at = am.respond("龙国 南巨", force_plain=True)
        assert r_at is not None and r_at.get("type") == "image", r_at

        # 4. @机器人 + ！→ 也显示帮助说明
        out = asyncio.run(run_case("！", True))
        assert len(out) == 1 and out[0] == help_txt, out

        # 5. 未开启方舟更新功能：@机器人 说 更新/方舟更新/更新日志 全部无视
        assert asyncio.run(run_case("方舟更新", True)) == []
        assert asyncio.run(run_case("更新", True)) == []
        assert asyncio.run(run_case("更新日志", True)) == []
        # 未 @ 机器人只说「更新」不触发公告
        assert asyncio.run(run_case("更新", False)) == []

        # 开启方舟更新（mock 抓取结果）：发送当前最新公告到来源群，标题不带「测试消息」
        bridge.config["ark_update"]["enabled"] = True

        async def fake_collect(cfg):
            return [{"source": "dinoindex", "ok": True, "key": "k10412", "version": "v104.12",
                     "kind": "Minor version for Servers", "date": "2026-12-24",
                     "bullets": ["修复了服务器崩溃问题", "调整了驯服数值"]}]
        bridge.ark_update._collect = fake_collect
        out = asyncio.run(run_case("方舟更新", True))
        assert len(out) == 1 and out[0].startswith("【方舟：生存飞升 · 更新公告】最新版本") and "v104.12" in out[0], out
        assert "测试消息" not in out[0] and "999999" not in str(fc.sent[-1][0]), out
        for kw in ("更新日志", "更新"):
            out = asyncio.run(run_case(kw, True))
            assert len(out) == 1 and "v104.12" in out[0], (kw, out)

        # 6. 未开启汉化功能：无视；开启后发送最新日志与下载链接
        bridge.config["hanhua_update"]["enabled"] = False
        bridge.hanhua_update._fetch_text = lambda url: None  # 若误调用会报错/异常
        assert asyncio.run(run_case("汉化补丁", True)) == []
        assert asyncio.run(run_case("补丁", True)) == []

        html_sample = (ROOT / "tests" / "fixtures" / "feishu_hanhua_sample.html").read_text(encoding="utf-8")

        async def fake_fetch(url):
            return html_sample
        bridge.hanhua_update._fetch_text = fake_fetch
        bridge.config["hanhua_update"]["enabled"] = True
        for kw in ("汉化补丁", "补丁", "汉化", "汉化更新", "补丁更新"):
            out = asyncio.run(run_case(kw, True))
            assert len(out) == 1 and "汉化补丁文件更新日志：V10.3.1" in out[0] and "更新文件：https://" in out[0], (kw, out)

        print("[ok] 帮助精简 / 只@发帮助 / 感叹号静默 / @查询方舟与汉化更新（未开启无视）单元测试通过")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_tame_tribe_dedupe_unit() -> None:
    """v1.8.7：同部落同种生物驯服防刷屏（默认关闭；开启后按部落+物种分别限流，不同种类各播一次）。"""
    cfg_def = botmod.normalize_config({})
    assert cfg_def["features"]["tame_tribe_dedupe"] is False
    assert cfg_def["features"]["tame_tribe_dedupe_minutes"] == 30
    assert botmod.normalize_config({"features": {"tame_tribe_dedupe_minutes": 0}})["features"]["tame_tribe_dedupe_minutes"] == 1
    assert botmod.normalize_config({"features": {"tame_tribe_dedupe_minutes": 999999}})["features"]["tame_tribe_dedupe_minutes"] == 10080
    assert botmod.normalize_config({"features": {"tame_tribe_dedupe": 1}})["features"]["tame_tribe_dedupe"] is True

    assert botmod.tame_species_name("Juvenile Dodo", "... Tamed a Juvenile Dodo - Lvl 10 (Dodo)!") == "dodo"
    assert botmod.tame_species_name("Juvenile Dodo", "") == "dodo"
    assert botmod.tame_species_name("Baby Sheep", "... Tamed a Baby Sheep - Lvl 5!") == "sheep"

    html = (ROOT / "bridge" / "web" / "index.html").read_text(encoding="utf-8")
    assert "tame_tribe_dedupe" in html and 'data-path="features.tame_tribe_dedupe_minutes"' in html

    def tline(player, tribe, dino, lvl, species=None):
        paren = f" ({species})" if species is not None else ""
        return f"[2026.12.28-07.00.00:000][1]2026.12.28_07.00.00: {player} of Tribe {tribe} Tamed a {dino} - Lvl {lvl}{paren}!\n"

    async def run():
        tmp = Path(tempfile.mkdtemp(prefix="crosschat_tame_dedupe_"))
        try:
            bridge = botmod.Bridge(tmp / "config.json", botmod.normalize_config({
                "features": {"tame": True, "dedupe_seconds": 0},
            }))
            sent = []
            async def fake_send(text, *a, **kw):
                sent.append(text)
            bridge.send_group = fake_send

            # 1) 默认关闭：同部落连驯 3 只渡渡鸟全部正常播报
            for i in range(3):
                await bridge.on_log_line("Server2", tline(f"P{i}", "888", "Dodo", 10 + i, "Dodo"))
            assert len(sent) == 3, sent

            # 2) 开启 30 分钟窗口：A 部落几百只渡渡鸟只播 1 条，同时几只绵羊另播 1 条，新种类（霸王龙）再各播 1 条
            sent.clear()
            bridge.config["features"]["tame_tribe_dedupe"] = True
            bridge.config["features"]["tame_tribe_dedupe_minutes"] = 30
            await bridge.on_log_line("Server2", tline("Alice", "888", "Dodo", 20, "Dodo"))
            for i in range(200):
                await bridge.on_log_line("Server2", tline(f"Member{i}", "888", "Juvenile Dodo", 30 + i, "Dodo"))
            await bridge.on_log_line("Server2", tline("Alice", "888", "Baby Dodo", 15))  # 无括号也能识别同种
            assert len(sent) == 1, sent

            await bridge.on_log_line("Server2", tline("Bob", "888", "Ovis", 12, "Sheep"))
            await bridge.on_log_line("Server2", tline("Carol", "888", "Sheep", 13, "Sheep"))
            assert len(sent) == 2, sent  # 1 渡渡鸟 + 1 绵羊

            await bridge.on_log_line("Server2", tline("Alice", "888", "Rex", 100, "Rex"))
            assert len(sent) == 3, sent  # 新种类正常播报

            # 其它部落不受 A 部落限制
            await bridge.on_log_line("Server2", tline("Dave", "999", "Dodo", 50, "Dodo"))
            assert len(sent) == 4, sent

            # 3) 显式时间验证：窗口从第一次播报计时（被拦截不顺延），到期恢复；改分钟数即时生效
            bridge._tame_tribe_dedupe.clear()
            ev_t = {"kind": "tame", "player": "X", "tribe": "T1", "dino": "Dodo"}
            line_t = tline("X", "T1", "Dodo", 10, "Dodo")
            t0 = 100000.0
            assert bridge._tame_spam_throttled(ev_t, line_t, now=t0) is False
            assert bridge._tame_spam_throttled(ev_t, line_t, now=t0 + 29 * 60) is True
            assert bridge._tame_spam_throttled(ev_t, line_t, now=t0 + 31 * 60) is False  # 距首次已过 31 分钟
            assert bridge._tame_spam_throttled(ev_t, line_t, now=t0 + 31 * 60 + 5 * 60) is True  # 新一轮内仍拦截

            bridge._tame_tribe_dedupe.clear()
            bridge.config["features"]["tame_tribe_dedupe_minutes"] = 1
            assert bridge._tame_spam_throttled(ev_t, line_t, now=t0) is False
            assert bridge._tame_spam_throttled(ev_t, line_t, now=t0 + 70) is False  # 超过 1 分钟

            # 关闭开关立即完全不限制
            bridge.config["features"]["tame_tribe_dedupe"] = False
            assert bridge._tame_spam_throttled(ev_t, line_t, now=t0 + 10) is False
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(run())
    print("[ok] 同部落同种生物驯服防刷屏：默认关闭/按种类分开限流/窗口计时与分钟数配置均正确")


def test_tame_batch_unit() -> None:
    """v1.9.0：全服驯服攒批播报（开关 + 满 N 只合并 + [HH:MM] 现实时间 + 超时/关闭兜底）。"""
    import re
    cfg_def = botmod.normalize_config({})
    assert cfg_def["features"]["tame_batch"] is False
    assert cfg_def["features"]["tame_batch_count"] == 5
    assert cfg_def["features"]["tame_batch_max_minutes"] == 10
    assert botmod.normalize_config({"features": {"tame_batch_count": 0}})["features"]["tame_batch_count"] == 1
    assert botmod.normalize_config({"features": {"tame_batch_count": 99999}})["features"]["tame_batch_count"] == 1000
    assert botmod.normalize_config({"features": {"tame_batch_max_minutes": -5}})["features"]["tame_batch_max_minutes"] == 0

    html = (ROOT / "bridge" / "web" / "index.html").read_text(encoding="utf-8")
    assert 'data-path="features.tame_batch_count"' in html and '"tame_batch"' in html

    def tline(player, tribe, dino, lvl):
        return f"[2026.12.28-23.59.00:000][1]2026.12.28_23.59.00: {player} of Tribe {tribe} Tamed a {dino} - Lvl {lvl} ({dino})!\n"

    async def run():
        tmp = Path(tempfile.mkdtemp(prefix="crosschat_tame_batch_"))
        try:
            bridge = botmod.Bridge(tmp / "config.json", botmod.normalize_config({
                "features": {
                    "tame": True, "dedupe_seconds": 0, "tame_show_tribe": False,
                    "tame_batch": True, "tame_batch_count": 5, "tame_batch_max_minutes": 10,
                },
            }))
            sent = []
            async def fake_send(text, *a, **kw):
                sent.append(text)
                return True
            bridge.send_group = fake_send

            # 1) 前 4 只不发，第 5 只一次性合并发出；每条带 [HH:MM] 现实时间（非日志 23:59）与部落名
            samples = [
                ("Bobette", "2233", "Dodo", 12),
                ("独宠", "独宠", "Sarco", 180),
                ("夜猫", "夜猫", "Stego", 217),
                ("小明", "战队", "Bear", 209),
            ]
            for p, t, d, lv in samples:
                await bridge.on_log_line("Server2", tline(p, t, d, lv))
            assert sent == [] and len(bridge._tame_batch_items) == 4, sent

            await bridge.on_log_line("Server2", tline("小红", "战队", "Rex", 145))
            assert len(sent) == 1 and bridge._tame_batch_items == [], sent
            msg = sent[0]
            lines = msg.splitlines()
            assert lines[0] == "【驯服播报】全服新驯服 5 只恐龙" and len(lines) == 6, msg
            for ln in lines[1:]:
                assert re.match(r"^\[\d{2}:\d{2}\] \[\[.+?\]\] .+部落的.+ 驯服了 .+ - Lvl \d+$", ln), ln
            assert "23:59" not in msg, msg  # 日志行写的是 23.59，不能取游戏/日志时间

            # 2) 剩余 2 只：关闭开关时兜底发出；超时到点也会自动发出
            await bridge.on_log_line("Server2", tline("A", "T1", "Dodo", 1))
            await bridge.on_log_line("Server2", tline("B", "T2", "Sheep", 2))
            assert len(sent) == 1 and len(bridge._tame_batch_items) == 2
            bridge.config["features"]["tame_batch"] = False
            await bridge._flush_tame_batch(force=False)
            assert len(sent) == 2 and "全服新驯服 2 只恐龙" in sent[1] and not bridge._tame_batch_items

            # 3) max_minutes=0 时严格凑满才发；超时正数时到点发；其它事件不受攒批影响
            bridge.config["features"]["tame_batch"] = True
            bridge.config["features"]["tame_batch_count"] = 3
            bridge.config["features"]["tame_batch_max_minutes"] = 0
            await bridge.on_log_line("Server2", tline("C", "T3", "Dodo", 3))
            bridge._tame_batch_started = time.monotonic() - 99999
            await bridge._flush_tame_batch(force=False)
            assert len(sent) == 2 and len(bridge._tame_batch_items) == 1

            bridge.config["features"]["tame_batch_max_minutes"] = 10
            bridge._tame_batch_started = time.monotonic() - 11 * 60
            await bridge._flush_tame_batch(force=False)
            assert len(sent) == 3 and "全服新驯服 1 只恐龙" in sent[2] and not bridge._tame_batch_items

            # 调小只数后 _drain 立即补齐（上面超时兜底已清空缓冲，这里再进 3 只）
            bridge.config["features"]["tame_batch_count"] = 3
            await bridge.on_log_line("Server2", tline("D", "T4", "Dodo", 4))
            await bridge.on_log_line("Server2", tline("E", "T5", "Dodo", 5))
            assert len(bridge._tame_batch_items) == 2
            await bridge._drain_tame_batches()
            assert len(bridge._tame_batch_items) == 2  # 不够 3 只不动
            await bridge.on_log_line("Server2", tline("F", "T6", "Rex", 60))
            assert bridge._tame_batch_items == [] and "全服新驯服 3 只恐龙" in sent[-1]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(run())
    print("[ok] 驯服攒批播报：满 N 合并/[HH:MM]现实时间/超时与关闭兜底/严格模式均通过")


def test_updater_and_mapdata_unit() -> None:
    """自更新清单解析/SHA-256 换源、地图数据包本地部署与热加载、更新器失败不破坏原 exe。"""
    assert botmod._ver_tuple("1.9.0") < botmod._ver_tuple("1.9.1")
    assert botmod._ver_tuple("v1.10.0") > botmod._ver_tuple("1.9.9")
    assert botmod._restart_arg_list(["--config", "D://a b//c.json", "--log-level", "DEBUG"]) == [
        "--config", "D://a b//c.json", "--log-level", "DEBUG", "--no-open"]

    # Discord 文本提取：正文 + embed + 转发快照
    txt = botmod._discord_message_text({
        "content": "",
        "embeds": [{"title": "v95.12 - Minor version for Servers", "description": "Fixed crash",
                    "fields": [{"name": "Map", "value": "The Island"}]}],
    })
    assert "v95.12" in txt and "Fixed crash" in txt and "The Island" in txt

    async def _run():
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            good_payload = b"MZ" + b"X" * 4096
            sha = botmod.hashlib.sha256(good_payload).hexdigest()

            async def _handle_good(req):
                return web.Response(body=good_payload, headers={"Content-Type": "application/octet-stream"})

            async def _handle_bad_mirror(req):
                # 镜像返回内容被篡改（sha 不符）
                return web.Response(body=b"MZ" + b"Y" * 4096)

            app = web.Application()
            app.router.add_get("/good", _handle_good)
            app.router.add_get("/proxy/{tail:.*}", _handle_bad_mirror)
            runner = web.AppRunner(app)
            await runner.setup()
            port = free_port()
            site = web.TCPSite(runner, "127.0.0.1", port)
            await site.start()
            sess = aiohttp.ClientSession()
            try:
                fake_bridge = type("FB", (), {})()
                fake_bridge.config = {"update": {"repo": "test/repo"}}
                fake_bridge.session = sess
                fake_bridge.log_event = lambda *a, **k: None
                upd = botmod.SelfUpdater(fake_bridge)
                upd.mirrors = lambda: [f"http://127.0.0.1:{port}/proxy/"]
                dest = tmp / "out.exe"
                got = await upd.download_asset(
                    {"url": f"http://127.0.0.1:{port}/good", "size": len(good_payload), "sha256": sha},
                    dest, "测试包")
                assert got.read_bytes() == good_payload
                # 清单里没 sha256 时必须拒绝下载
                try:
                    await upd.download_asset({"url": f"http://127.0.0.1:{port}/good"}, tmp / "no.exe", "无哈希")
                    raise AssertionError("缺少 sha256 应报错")
                except RuntimeError as e:
                    assert "SHA-256" in str(e)

                # _manifest_from_release_api 解析
                m = upd._manifest_from_release_api({
                    "tag_name": "v9.9.9", "body": "更新日志", "assets": [
                        {"id": 11, "name": "CrossChat-9.9.9.exe", "size": 123, "digest": "sha256:" + sha,
                         "browser_download_url": "https://github.com/x/y/releases/download/v9.9.9/CrossChat-9.9.9.exe"},
                        {"id": 12, "name": "CrossChat-mapdata-9.9.9.zip", "size": 456, "digest": "sha256:" + sha,
                         "browser_download_url": "https://github.com/x/y/releases/download/v9.9.9/CrossChat-mapdata-9.9.9.zip"},
                    ]})
                assert m["version"] == "9.9.9" and m["exe"]["asset_id"] == 11 and m["exe"]["sha256"] == sha
                assert m["mapdata"]["asset_id"] == 12 and m["notes"] == "更新日志"

                # MapDataManager：本地 zip 优先、热加载成功、写入 .pack_version、自动开启开关
                import zipfile
                zpath = tmp / "CrossChat-mapdata-1.9.0.zip"
                with zipfile.ZipFile(zpath, "w") as z:
                    z.writestr("mapdata/maps.json", json.dumps({"maps": [{"id": "test"}]}))
                    z.writestr("mapdata/base/test.png", b"fakepng")
                    z.writestr("mapdata/resources/test.json", "{}")

                old_base = botmod.BASE_DIR
                old_res = botmod.RESOURCE_DIR
                botmod.BASE_DIR = tmp
                botmod.RESOURCE_DIR = tmp / "no_bundled_res"
                try:
                    cfgp = tmp / "config.json"
                    cfg = botmod.normalize_config({"features": {"resource_map": False}})
                    cfg["features"]["resource_map"] = False
                    saved = {}

                    def _save(cp, c):
                        saved["cfg"] = c

                    real_save = botmod.save_config
                    botmod.save_config = _save
                    reload_calls = []

                    class _FakeArkMaps:
                        def __init__(self):
                            self.available = False
                            self.unavailable_reason = "未加载"
                        def reload_data(self, d):
                            reload_calls.append(Path(d))
                            self.available = (Path(d) / "maps.json").is_file()
                            self.unavailable_reason = ""

                    fb = type("FB2", (), {})()
                    fb.config = cfg
                    fb.config_path = cfgp
                    fb.updater = upd
                    fb.ark_maps = _FakeArkMaps()
                    fb.dinosaur_names = None
                    fb.log_event = lambda *a, **k: None
                    mm = botmod.MapDataManager(fb)
                    fb.mapdata = mm
                    # 让 find_local_zip 能找到放在 BASE_DIR 的 zip
                    assert mm.find_local_zip() is not None
                    assert mm.resolve_data_dir() == tmp / "mapdata"
                    await mm._deploy_task()
                    assert mm.phase == "done", mm.error
                    assert reload_calls and reload_calls[-1] == tmp / "mapdata"
                    assert (tmp / "mapdata" / ".pack_version").is_file()
                    assert saved["cfg"]["features"]["resource_map"] is True

                    # 更新器失败场景：new_exe 哈希不对 → 目标 exe 不被替换且状态文件记失败
                    botmod.save_config = real_save
                    target = tmp / "CrossChat.exe"
                    target.write_bytes(b"MZ-OLD-VERSION")
                    new_exe = tmp / "_update" / "CrossChat-9.9.9.exe"
                    new_exe.parent.mkdir(parents=True, exist_ok=True)
                    new_exe.write_bytes(b"MZ-NEW")
                    plan_p = tmp / "_update" / "plan.json"
                    plan_p.write_text(json.dumps({
                        "target_exe": str(target), "new_exe": str(new_exe), "work_dir": str(tmp),
                        "version": "9.9.9", "sha256": "0" * 64, "old_pid": 0, "args": ["--no-open"],
                    }), encoding="utf-8")
                    # 避免测试拉起真实进程
                    import unittest.mock as um
                    with um.patch.object(botmod.subprocess, "Popen", lambda *a, **k: None):
                        rc = botmod._run_apply_update_plan(plan_p)
                    assert rc == 1
                    assert target.read_bytes() == b"MZ-OLD-VERSION"
                    st = json.loads((tmp / "_update" / "last_update.json").read_text(encoding="utf-8"))
                    assert st["ok"] is False
                finally:
                    botmod.BASE_DIR = old_base
                    botmod.RESOURCE_DIR = old_res
                    botmod.save_config = real_save
            finally:
                await sess.close()
                await runner.cleanup()

    asyncio.run(_run())
    print("  ✔ 自更新/数据包/Discord 文本 单元测试通过")


def test_server_players_query_unit() -> None:
    """v1.9.5：@机器人 查询服务器人数（关键词扩充、跳过 0 人地图、RCON 失败兜底、仅群主/管理员选项）。"""
    cfg_def = botmod.normalize_config({})
    assert cfg_def["features"]["server_players"] is True
    assert cfg_def["features"]["server_players_admin_only"] is False
    assert botmod.parse_listplayers_count("") == 0
    assert botmod.parse_listplayers_count("No players online") == 0
    assert botmod.parse_listplayers_count("3 players") == 3
    assert botmod.parse_listplayers_count("0. Alice, 76561198001\n1. Bob (76561198002)\n") == 2

    html = (ROOT / "bridge" / "web" / "index.html").read_text(encoding="utf-8")
    assert "server_players_admin_only" in html and '"server_players"' in html

    tmp = Path(tempfile.mkdtemp(prefix="crosschat_players_query_"))
    real_rcon = botmod.rcon_command
    try:
        gid = 100201
        rmgid = 100202
        bridge = botmod.Bridge(tmp / "config.json", botmod.normalize_config({
            "onebot": {"ws_url": "ws://127.0.0.1:59991", "group_id": gid},
            "features": {"resource_map": True, "server_players": True},
            "resource_map": {"group_ids": [rmgid]},
            "maps": [
                {"name": "Server10", "alias": "孤岛", "enabled": True,
                 "rcon_host": "127.0.0.1", "rcon_port": 27020, "rcon_password": "pw"},
                {"name": "Server6", "alias": "畸变", "enabled": True,
                 "rcon_host": "127.0.0.1", "rcon_port": 27021, "rcon_password": "pw"},
                {"name": "Server99", "alias": "龙国", "enabled": True,
                 "rcon_host": "127.0.0.1", "rcon_port": 27022, "rcon_password": "pw"},
                {"name": "ServerStop", "alias": "停用图", "enabled": False,
                 "rcon_host": "127.0.0.1", "rcon_port": 27023, "rcon_password": "pw"},
                {"name": "ServerFail", "alias": "创世", "enabled": True,
                 "rcon_host": "127.0.0.1", "rcon_port": 27024, "rcon_password": "pw"},
            ],
        }))
        bridge.online["ServerFail"] = {"甲", "乙"}  # RCON 失败时本地在线名单兜底 = 2
        rcon_calls = []

        async def fake_rcon(host, port, password, command, timeout=4.0):
            rcon_calls.append((port, command))
            if port == 27020:
                return "0. A, 1\n1. B, 2\n2. C, 3"
            if port == 27021:
                return ""
            if port == 27022:
                return "5 players"
            if port == 27024:
                raise botmod.RconError("连接失败")
            raise AssertionError(f"不应查询的端口: {port}")
        botmod.rcon_command = fake_rcon

        class FakeClient:
            def __init__(self, bound_gid):
                self.binding = {"group_id": bound_gid}
                self.mismatch = False
                self.detected_qq = 11111
                self.sent = []

            async def send_to_group(self, group_id, text="", at_qq=None, image=None):
                self.sent.append((int(group_id), str(text)))
                return True

        fc = FakeClient(gid)
        self_id = 11111

        def make_event(text_body, at=True, role="member", group=gid):
            msg = []
            if at:
                msg.append({"type": "at", "data": {"qq": str(self_id)}})
            msg.append({"type": "text", "data": {"text": (" " if at and text_body else "") + text_body}})
            sender = {"nickname": "测试"}
            if role is not None:
                sender["role"] = role
            return {"post_type": "message", "message_type": "group", "group_id": group,
                    "user_id": 10001, "self_id": self_id, "sender": sender,
                    "message": msg, "raw_message": ""}

        async def run_case(text_body, at=True, role="member", group=gid):
            n = len(fc.sent)
            await bridge.on_qq_group_message(make_event(text_body, at, role, group), fc)
            await asyncio.sleep(0.02)
            return [t for _g, t in fc.sent[n:] if _g == group]

        async def run():
            # 1. 参考关键词 + 扩充关键词全部可触发；0 人地图和停用地图不列出；失败地图走兜底
            for kw in ("服务器人数", "人数", "查询人数", "在线人数", "服务器数量",
                       "全服在线人数", "多少人在线", "人数？"):
                bridge._players_query_cache = None
                out = await run_case(kw)
                assert len(out) == 1, (kw, out)
                txt = out[0]
                assert "全服总人数：10 人" in txt, txt  # 3 + 5 + 2(兜底)
                assert "· 孤岛：3 人" in txt and "· 龙国：5 人" in txt and "· 创世：2 人" in txt, txt
                assert "畸变" not in txt and "停用图" not in txt, txt
            # 缓存生效期间不重复打 RCON
            n_calls = len(rcon_calls)
            out = await run_case("在线人数")
            assert len(out) == 1 and len(rcon_calls) == n_calls

            # 2. 未 @ 机器人不触发人数查询；功能关闭时 @ 也不触发且不走资源分布兜底
            assert all("【服务器在线人数】" not in t for t in await run_case("人数", at=False))
            bridge.config["features"]["server_players"] = False
            assert await run_case("人数", at=True) == []
            assert await run_case("人数", at=True, group=rmgid) == []
            bridge.config["features"]["server_players"] = True

            # 3. 仅群主/管理员选项：普通成员或缺失 role 拒绝并提示，owner / admin 正常查
            bridge.config["features"]["server_players_admin_only"] = True
            for bad_role in ("member", None, ""):
                out = await run_case("人数", role=bad_role)
                assert out == ["查询服务器人数仅限群主或群管理员使用"], (bad_role, out)
            for ok_role in ("owner", "admin"):
                out = await run_case("服务器人数", role=ok_role)
                assert len(out) == 1 and "全服总人数：10 人" in out[0], (ok_role, out)

            # 4. 资源分布群（非绑定群）也可 @ 查询；与方舟更新/汉化等关键词不冲突
            bridge.config["features"]["server_players_admin_only"] = False
            out = await run_case("在线人数", at=True, role="member", group=rmgid)
            assert len(out) == 1 and "全服总人数：10 人" in out[0], out
            assert "人数" in botmod.SERVER_PLAYERS_KEYWORDS
            assert not (botmod.SERVER_PLAYERS_KEYWORDS & {"更新", "更新日志", "汉化", "补丁", "信息", "状态"})

        asyncio.run(run())
        print("[ok] 服务器人数查询 / 权限限制 / 关键词扩充 单元测试通过")
    finally:
        botmod.rcon_command = real_rcon
        shutil.rmtree(tmp, ignore_errors=True)


def test_plugin_hot_deploy_unit() -> None:
    """插件部署：默认优先程序内置 DLL 不被旁边旧 DLL 挡住；运行中 CrossChat.dll 被锁定时自动写 .dll.ArkApi 热更新包并报成功。"""
    tmp = Path(tempfile.mkdtemp(prefix="crosschat_hotdep_"))
    orig_res, orig_base, orig_replace = botmod.RESOURCE_DIR, botmod.BASE_DIR, botmod.os.replace
    try:
        cfg = botmod.normalize_config({"ark_update": {"enabled": False}})
        bridge = botmod.Bridge(tmp / "config.json", cfg)
        bridge.config["hub"]["token"] = "t"
        res_dir = tmp / "meipass"
        res_dir.mkdir()
        base_dir = tmp / "app"
        base_dir.mkdir()
        builtin_bytes = b"MZ" + b"B" * 9000
        stale_bytes = b"MZ" + b"O" * 5000
        (res_dir / "CrossChat.dll").write_bytes(builtin_bytes)
        (base_dir / "CrossChat.dll").write_bytes(stale_bytes)
        botmod.RESOURCE_DIR, botmod.BASE_DIR = res_dir, base_dir

        dep = botmod.PluginDeployer(bridge)
        assert dep.search_dll() == (res_dir / "CrossChat.dll"), dep.search_dll()
        assert dep.status(force=True)["dll_source"] == "builtin"

        bridge.config["plugin_deploy_use_external"] = True
        dep._cache = None
        assert dep.search_dll() == (base_dir / "CrossChat.dll")
        bridge.config["plugin_deploy_use_external"] = False
        dep._cache = None

        win64 = tmp / "Servers" / "Server2" / "ShooterGame" / "Binaries" / "Win64"
        pdir = win64 / "ArkApi" / "Plugins" / "CrossChat"
        pdir.mkdir(parents=True)
        (pdir / "CrossChat.dll").write_bytes(stale_bytes)
        (pdir / "config.json").write_text('{"MapName": "龙国"}', encoding="utf-8")

        def locked_replace(src, dst):
            if Path(dst).name == "CrossChat.dll":
                raise PermissionError(32, "另一个程序正在使用此文件")
            return orig_replace(src, dst)
        botmod.os.replace = locked_replace

        res = dep.deploy(root_override=str(tmp / "Servers"))
        assert res["ok"] is True, res
        r0 = res["results"][0]
        assert r0["ok"] is True and r0.get("direct_ok") is False, r0
        assert (pdir / "CrossChat.dll").read_bytes() == stale_bytes
        assert (pdir / "CrossChat.dll.ArkApi").read_bytes() == builtin_bytes
        pinfo = json.loads((pdir / "PluginInfo.json").read_text(encoding="utf-8"))
        assert pinfo["PreventUnloading"] is False and "FullName" in pinfo
        assert json.loads((pdir / "config.json").read_text(encoding="utf-8"))["MapName"] == "龙国"
        assert dep.scan_instances(str(tmp / "Servers"))[0]["pending_hot_update"] is True

        # 模拟 AsaApi 热重载应用 .dll.ArkApi：覆盖 dll 并删除 .ArkApi
        (pdir / "CrossChat.dll").write_bytes((pdir / "CrossChat.dll.ArkApi").read_bytes())
        (pdir / "CrossChat.dll.ArkApi").unlink()
        inst_after = dep.scan_instances(str(tmp / "Servers"))[0]
        assert inst_after["pending_hot_update"] is False and inst_after["dll_size"] == len(builtin_bytes)
        print("[ok] 插件部署修复单测（内置优先 / DLL 占用自动转 .dll.ArkApi 热更新 / 标记状态）通过")
    finally:
        botmod.RESOURCE_DIR, botmod.BASE_DIR, botmod.os.replace = orig_res, orig_base, orig_replace
        shutil.rmtree(tmp, ignore_errors=True)


def test_player_card_real_id_unit() -> None:
    """「我的信息」角色ID修复：绑定即保存 PlayerDataID；插件后台批量上报覆盖旧 289 并落盘；查询直接读缓存秒回不请求插件。"""
    tmp = Path(tempfile.mkdtemp(prefix="crosschat_pid_"))
    try:
        cfg = botmod.normalize_config({"ark_update": {"enabled": False}})
        bridge = botmod.Bridge(tmp / "config.json", cfg)
        qq, eos = 987654321, "0002abcdef0000000000000000000001"

        # 1) 绑定时的聊天包自带真实角色ID，bind 强写后落盘可读出
        bridge._update_profile_from_plugin(eos, "龙国", "yakumo_ran", {
            "level": 200, "tribe": "Tribe of ran", "player_id": 138282074, "tribe_id": 555,
        })
        bridge.players.bind(qq, eos, "游戏内绑定")
        reloaded = botmod.PlayerStore(bridge.players.path)
        assert str(reloaded.profiles[eos]["player_id"]) == "138282074"

        # 2) 旧存档残留引擎小序号 289（模拟未更新前历史数据）
        bridge.players.update_profile(eos, player_id=289)
        card_before = bridge._player_card(qq)
        assert card_before and "[角色ID] 289" in card_before, card_before

        # 3) 插件连接：插件连上后主动推送批量 profiles 覆盖旧小序号，机器人不额外下发查询指令
        bridge.clients = {}
        batch_profiles = {
            "type": "profiles", "map": "龙国", "port": 7777,
            "players": [
                {"eos": eos, "player": "yakumo_ran", "level": 200,
                 "player_id": 138282074, "tribe": "Tribe of ran", "tribe_id": 555},
                {"eos": "", "player": "无EOS忽略"}, None,
            ],
        }
        lines = [
            json.dumps({"type": "hello", "map": "龙国", "port": 7777, "version": "1.2.2"}).encode("utf-8") + b"\n",
            json.dumps(batch_profiles).encode("utf-8") + b"\n",
        ]

        class FakeReader:
            async def readline(self):
                return lines.pop(0) if lines else b""

        class FakeWriter:
            def __init__(self):
                self.sent = []
            def get_extra_info(self, k):
                return ("127.0.0.1", 23456)
            def write(self, data):
                self.sent.append(bytes(data))
            async def drain(self):
                return None
            def close(self):
                pass
            async def wait_closed(self):
                return None

        fw = FakeWriter()
        asyncio.run(bridge.handle_plugin(FakeReader(), fw))
        hub_sent_types = [json.loads(b.decode("utf-8")).get("type") for b in fw.sent]
        assert hub_sent_types == [], hub_sent_types
        pair = bridge.players.by_qq(qq)
        assert pair and str(pair[1].get("player_id")) == "138282074", pair
        bridge.players.save(force=True)
        assert str(botmod.PlayerStore(bridge.players.path).profiles[eos]["player_id"]) == "138282074"

        # 4) 查「我的信息」：直接读本地档案回复，不发任何插件请求、不 sleep 等待
        dw = FakeWriter()
        bridge.clients[dw] = botmod.PluginClient("龙国", 7777, dw, ("127.0.0.1", 23456))
        send_calls = []
        orig_send = bridge._send_to_plugin

        async def spy_send(client, payload):
            send_calls.append(payload)
            return await orig_send(client, payload)

        bridge._send_to_plugin = spy_send
        orig_sleep = asyncio.sleep

        async def forbidden_sleep(s):
            raise AssertionError("我的信息不应调用 sleep 等待插件回包")

        class FakeOb:
            def __init__(self):
                self.replies = []
            async def send_group(self, text, at_qq=None):
                self.replies.append((text, at_qq))

        fob = FakeOb()
        asyncio.sleep = forbidden_sleep
        try:
            asyncio.run(bridge._handle_qq_my_info(fob, qq, "yakumo_ran"))
        finally:
            asyncio.sleep = orig_sleep
            bridge._send_to_plugin = orig_send
        assert send_calls == [], send_calls
        assert dw.sent == [], dw.sent
        assert fob.replies and fob.replies[0][1] == qq
        assert "[角色ID] 138282074" in fob.replies[0][0] and "289" not in fob.replies[0][0], fob.replies
        print("[ok] 「我的信息」角色ID修复（绑定即落盘 / 后台 profiles 同步覆盖旧值 / 秒读不发查询）单测通过")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)



def test_player_death_tribe_unit() -> None:
    """v1.9.5：玩家被击杀通知显示部落名开关（默认关闭；开启后带部落前缀，无部落或 RichColor 空部落时不加）。"""
    assert botmod.normalize_config({})["features"]["player_death_show_tribe"] is False
    assert botmod.normalize_config({"features": {"player_death_show_tribe": 1}})["features"]["player_death_show_tribe"] is True
    html = (ROOT / "bridge" / "web" / "index.html").read_text(encoding="utf-8")
    assert '"player_death_show_tribe"' in html

    async def run():
        tmp = Path(tempfile.mkdtemp(prefix="crosschat_pd_tribe_"))
        try:
            bridge = botmod.Bridge(tmp / "config.json", botmod.normalize_config({
                "features": {"player_death": True, "dinosaur_language": "zh"},
            }))
            sent = []

            async def fake_send(text, *a, **kw):
                sent.append(text)
                return True
            bridge.send_group = fake_send
            ev = {"kind": "player_death", "player": "迪亚波罗", "level": "125",
                  "tribe": "星辰远征军", "killer": "剧毒飞龙", "killer_level": "85"}

            await bridge.on_game_event("Server10", ev)
            assert sent[-1] == "[[Server10]] 迪亚波罗 - Lvl 125 被 剧毒飞龙 - Lvl 85 击杀了", sent[-1]

            bridge.config["features"]["player_death_show_tribe"] = True
            await bridge.on_game_event("Server10", dict(ev, tribe="星辰远征军"))
            assert sent[-1] == "[[Server10]] 星辰远征军部落的迪亚波罗 - Lvl 125 被 剧毒飞龙 - Lvl 85 击杀了", sent[-1]

            # 部落名本身已带「部落」时不重复拼「部落部落」
            await bridge.on_game_event("Server10", dict(ev, tribe="摸鱼联盟部落"))
            assert "摸鱼联盟部落的迪亚波罗" in sent[-1] and "部落部落" not in sent[-1], sent[-1]

            # 无部落 / RichColor 行 tribe="" → 不加空前缀
            for t in ("", "  "):
                await bridge.on_game_event("Server10", dict(ev, tribe=t))
                assert sent[-1] == "[[Server10]] 迪亚波罗 - Lvl 125 被 剧毒飞龙 - Lvl 85 击杀了", sent[-1]

            # 完整走 on_log_line（纯文本击杀行）：开启开关后正确带部落
            bridge.online.clear()
            line = "[2026.12.29-12.33.46:607][266]2026.12.29_12.33.46: 迪亚波罗 - Lvl 125 (333方舟) was killed by a 剧毒飞龙 - Lvl 85 ()!\n"
            await bridge.on_log_line("Server10", line)
            assert any("333方舟部落的迪亚波罗" in s for s in sent), sent[-3:]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    asyncio.run(run())
    print("[ok] 玩家被击杀通知显示部落名开关单元测试通过")


def test_custom_nicknames_unit() -> None:
    """v1.9.7：外置 nicknames.txt 预填全部内置词，格式 正式名=词1，词2，修改/增删/迁移/热更新与接口。"""
    import time as _time
    tmp = Path(tempfile.mkdtemp(prefix="cc_alias_unit_"))
    try:
        names = botmod.DinosaurNames()
        alias_path = tmp / "nicknames.txt"
        import ark_maps as ammod
        am = ammod.ArkMaps(ROOT / "bridge" / "mapdata", tmp / "cache", names, alias_file=alias_path)
        assert am.available, am.unavailable_reason

        # 1) 首次启动自动生成带全量内置词的对照表（不是空白模板）
        assert alias_path.is_file()
        text0 = alias_path.read_text(encoding="utf-8-sig")
        assert ammod.ALIAS_FILE_FORMAT_MARK in text0
        assert "\n[龙]\n" in text0 and "\n[资源]\n" in text0 and "\n[地图]\n" in text0
        st0 = am.alias_status(check=False)
        assert st0["warnings"] == [] and st0["warnings_total"] == 0, st0
        assert st0["species_entries"] >= 300 and st0["resource_entries"] >= 40 and st0["map_entries"] == len(am.maps), st0
        assert st0["total"] > 1000, st0

        lines0 = {ln.split("=", 1)[0]: ln.split("=", 1)[1] for ln in text0.splitlines() if "=" in ln and not ln.startswith("#")}
        assert "南方巨兽龙" in lines0 and "南巨" in lines0["南方巨兽龙"] and "南方" in lines0["南方巨兽龙"]
        assert "霸王龙" in lines0 and "Rex" in lines0["霸王龙"]
        assert "硅珍珠" in lines0 and "黑珍珠" in lines0
        assert am.match_species("dragontopia", "南巨")["en"] == "Giganotosaurus"
        assert am.match_resource("黑珠") == "black-pearl"
        assert am.match_map("瓦尔")["id"] == "valguero"

        # 找一张同时有南巨和霸王龙的图
        both_maps = [m for m in am.maps
                     if am.match_species(m["id"], "Giganotosaurus") and am.match_species(m["id"], "Rex")]
        assert both_maps, "找不到同时有南巨和霸王龙的地图"
        target_map = both_maps[0]["id"]

        # 2) 用户核心场景：在右边末尾加词（中文逗号与英文逗号混用也支持）
        new_lines = []
        for ln in text0.splitlines():
            if ln.startswith("南方巨兽龙="):
                ln = ln + "，巨兽"
            elif ln.startswith("霸王龙="):
                ln = ln + ", 霸王, 霸霸"
            new_lines.append(ln)
        am.save_alias_text("\n".join(new_lines) + "\n")

        it_jushou = am.match_species(target_map, "巨兽")
        assert it_jushou and it_jushou["en"] == "Giganotosaurus", it_jushou
        assert am.match_species(target_map, "霸王")["en"] == "Rex", am.match_species(target_map, "霸王")
        assert am.match_species(target_map, "霸霸")["en"] == "Rex"

        r_lzg = am.respond("/分布 龙国 巨兽")
        # 龙国没有南巨数据时至少走物种匹配；用确定有南巨的地图名测出图
        assert r_lzg is not None, r_lzg
        m_name = am.get_map(target_map)["name"]
        r_img = am.respond(f"/分布 {m_name} 巨兽")
        assert r_img and r_img["type"] == "image" and r_img["meta"]["target"] == "Giganotosaurus", r_img.get("meta")
        r_bawang = am.respond(f"/分布 {m_name} 霸霸")
        assert r_bawang and r_bawang["type"] == "image" and r_bawang["meta"]["target"] == "Rex", r_bawang.get("meta")
        # 普通不带提示词、没地图的闲聊不触发
        assert am.respond("巨兽", force_plain=False) is None

        # 3) 从右边删掉一个词 -> 该词不再指向该目标（即使程序原本内置认识它）
        removed = "\n".join(
            ln.replace("，南巨", "") if ln.startswith("南方巨兽龙=") else ln for ln in new_lines
        ) + "\n"
        am.save_alias_text(removed)
        it_after_del = am.match_species(target_map, "南巨")
        assert not (it_after_del and it_after_del["en"] == "Giganotosaurus"), it_after_del
        # 其他未删的内置词不受影响
        assert am.match_species(target_map, "南方")["en"] == "Giganotosaurus"

        # 4) 把内置词改绑给另一种龙（写在靠后行生效，并带提示）+ 同一正式名分两行写自动合并
        merge_text_lines = []
        for ln in new_lines:
            merge_text_lines.append(ln)
            if ln.startswith("南方巨兽龙="):
                merge_text_lines.append("脊背龙 = 脊背龙，南巨")
            if ln.startswith("霸王龙="):
                merge_text_lines.append("霸王龙 = 二狗子\n错行没有等号")
        merge_text = "\n".join(merge_text_lines) + "\n"
        am.save_alias_text(merge_text)
        smid = [m["id"] for m in am.maps
                if am.match_species(m["id"], "Spino") and am.match_species(m["id"], "Giganotosaurus")][0]
        assert am.match_species(smid, "南巨")["en"] == "Spino", am.match_species(smid, "南巨")
        assert am.match_species(smid, "二狗子")["en"] == "Rex"
        assert am.match_species(smid, "霸王")["en"] == "Rex"  # 前面一行的词仍保留
        st_w = am.alias_status(check=False)
        assert any("南巨" in w for w in st_w["warnings"]) and any("缺少「=」" in w for w in st_w["warnings"]), st_w["warnings"]

        # 5) 放错分段 & 未知正式名 & 左边写多个词 都给出黄字提示且不生效
        bad_text = (ammod.ALIAS_FILE_FORMAT_MARK + "\n"
                    "[地图]\n玛纳迦尔姆=跳跳\n"
                    "[龙]\n不存在的龙XYZ=词1\n老鹰, 雄鹰=阿根廷巨鹰\n")
        am.save_alias_text(bad_text)
        warns_txt = "\n".join(am.alias_status(check=False)["warnings"])
        assert "放错分段" in warns_txt and "不存在的龙XYZ" in warns_txt and "只写一个正式名" in warns_txt, warns_txt
        assert am.match_species(smid, "跳跳") is None or am.match_species(smid, "跳跳")["en"] != "Managarmr"

        # 6) 热更新：外部直接写文件，下一次查询自动重载
        hot = text0.replace("霸王龙=霸王龙", "霸王龙=霸王龙，热更词", 1)
        alias_path.write_text(hot, encoding="utf-8")
        _time.sleep(0.05)
        am._alias_check_ts = 0.0
        am.respond(f"分布 {m_name} 热更词")
        assert am.match_species(target_map, "热更词")["en"] == "Rex"

        # 7) GBK 编码兼容（记事本 ANSI 保存）
        alias_path.write_bytes(("[龙]\n霸王龙=霸王龙，铁蛋\n[资源]\n聚合物=聚合物，嘎吱\n").encode("gbk"))
        am.reload_aliases()
        assert am.match_species(target_map, "铁蛋")["en"] == "Rex"
        assert am.match_resource("嘎吱") == "polymer"

        # 8) 旧版（v1.9.6 格式）文件自动迁移成全量词表：生成备份且旧自定义绑定不丢
        legacy_path = tmp / "legacy_dir" / "nicknames.txt"
        legacy_path.parent.mkdir(parents=True)
        legacy_path.write_text("老鹰 = 阿根廷巨鹰\n[资源]\n白珠 = 硅珍珠\n[地图]\n老家 = 孤岛\n", encoding="utf-8")
        am_legacy = ammod.ArkMaps(ROOT / "bridge" / "mapdata", tmp / "cache_legacy", names, alias_file=legacy_path)
        mig_text = legacy_path.read_text(encoding="utf-8-sig")
        assert ammod.ALIAS_FILE_FORMAT_MARK in mig_text and "老鹰" in mig_text and "南方巨兽龙=" in mig_text
        assert list(legacy_path.parent.glob("nicknames_旧版备份_*.txt")), "未生成旧版备份文件"
        assert am_legacy.match_species(target_map, "老鹰")["en"] == "Argentavis"
        assert am_legacy.match_resource("白珠") == "silica"
        assert am_legacy.match_map("老家")["id"] == "the-island"

        # 9) 恢复默认全量词表：自定义词清空、生成重置前备份
        reset_info = am.reset_aliases()
        assert "南方巨兽龙=" in reset_info["content"] and "热更词" not in reset_info["content"]
        it_reset = am.match_species(target_map, "热更词")
        assert not (it_reset and it_reset["en"] == "Rex"), it_reset
        assert list(tmp.glob("nicknames_重置前备份_*.txt")), "恢复默认未生成备份"

        # 9.5) 边界：文件被清空到没有任何有效绑定时不应把内置词全部禁用；先无地图包后装地图包自动补全词表
        am.save_alias_text("# 只剩注释没有有效行\n")
        assert am.match_species(target_map, "南巨")["en"] == "Giganotosaurus"
        assert am.match_resource("黑珠") == "black-pearl"

        late_dir = tmp / "late_mapdata_test"
        (tmp / "empty_md").mkdir()
        am_late = ammod.ArkMaps(tmp / "empty_md", tmp / "cache_late", names, alias_file=late_dir / "nicknames.txt")
        late_raw = (late_dir / "nicknames.txt").read_text(encoding="utf-8-sig")
        assert ammod.ALIAS_FILE_FORMAT_MARK in late_raw and ammod.ALIAS_FILE_READY_MARK not in late_raw
        # 模拟用户在地图包未装时先写了一条资源自定义行
        late_raw += "\n[资源]\n聚合物=聚合物，先写矿\n"
        (late_dir / "nicknames.txt").write_text(late_raw, encoding="utf-8")
        am_late.reload_data(ROOT / "bridge" / "mapdata")
        late_after = (late_dir / "nicknames.txt").read_text(encoding="utf-8-sig")
        assert ammod.ALIAS_FILE_READY_MARK in late_after
        assert any(ln.startswith("南方巨兽龙=") for ln in late_after.splitlines() if not ln.startswith("#"))
        assert am_late.match_species(target_map, "南巨")["en"] == "Giganotosaurus"
        assert am_late.match_resource("先写矿") == "polymer", "装包补全时应保留用户先前手写的自定义词"
        am.reset_aliases()

        # 10) 面板 HTTP 接口
        class FakeBridge:
            config = {"web": {"password": ""}}
            ark_maps = am
            _authorized = lambda self, req: True
            def log_event(self, *a, **kw):
                pass
        fb = FakeBridge()
        class Req:
            def __init__(self, body=None):
                self._body = body or {}
        async def fake_read_json(req):
            return req._body
        fb._read_json_body = lambda req: fake_read_json(req)
        BridgeCls = botmod.Bridge

        async def http_check():
            g = await BridgeCls._handle_maps_aliases_get(fb, Req())
            body = json.loads(g.text)
            assert body["ok"] and "南方巨兽龙=" in body["content"] and body["path"].endswith("nicknames.txt"), body.get("content", "")[:200]
            content_save = body["content"].replace("霸王龙=霸王龙", "霸王龙=霸王龙，接口测试词", 1)
            sv = await BridgeCls._handle_maps_aliases_save(fb, Req({"content": content_save}))
            b2 = json.loads(sv.text)
            assert b2["ok"] and am.match_species(target_map, "接口测试词")["en"] == "Rex", b2
            rl = await BridgeCls._handle_maps_aliases_reload(fb, Req())
            b3 = json.loads(rl.text)
            assert b3["ok"] and am.match_species(target_map, "接口测试词")["en"] == "Rex"
            rs = await BridgeCls._handle_maps_aliases_reset(fb, Req())
            b4 = json.loads(rs.text)
            assert b4["ok"] and "接口测试词" not in b4["content"] and "南方巨兽龙=" in b4["content"], b4
            # 未授权拒绝
            fb._authorized = lambda req: False
            g2 = await BridgeCls._handle_maps_aliases_get(fb, Req())
            assert g2.status == 401
        asyncio.run(http_check())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] 全量预填称呼对照 nicknames.txt（正式名=词列表）单元测试通过")


if __name__ == "__main__":
    test_custom_nicknames_unit()

    test_player_card_real_id_unit()
    test_plugin_hot_deploy_unit()
    test_player_death_tribe_unit()
    test_server_players_query_unit()
    test_updater_and_mapdata_unit()
    test_tame_batch_unit()
    test_tame_tribe_dedupe_unit()
    test_help_and_notice_cmds_unit()
    test_snowluma_unit()
    test_parse_log_line()
    test_dinosaur_names()
    test_napcat_helpers()
    test_colors_and_config()
    test_rcon_config()
    test_tasks_scheduler_unit()
    test_wipe_notify_unit()
    test_tasks_missed_grace_unit()
    test_wake_task_unit()
    test_discover_roots_unit()
    test_ark_update_unit()
    test_hanhua_update_unit()
    test_resource_maps_unit()
    test_poi_and_nicknames_unit()
    test_started_and_autostart_unit()
    asyncio.run(main())
