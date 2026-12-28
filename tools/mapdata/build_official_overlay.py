#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用官方 ARK Wiki (ark.wiki.gg) DataMaps + 游戏解包对照数据校准/扩充本地地图数据。

本脚本在 build_wikily_mapdata.py 已产出的 mapdata/ 基础上执行（幂等，首次运行自动备份原文件到
tools/mapdata/_backup_pre_official/），处理：
1) 新增 POI 点位 -> bridge/mapdata/pois.json：
   - 龙国瞭望台（watchtower）：官方 Wiki 84 个点，按官方 5 个区域组分组（火山/森林(巨木林)/雪山(冰川)/雷电岛/元素岛）
   - 元素矿脉（element-vein）与轨道空投（orbital-drop）：
     · 灭绝：轨道空投=官方 38 处 OSD 点；元素矿脉=官方标注含 Element Node 的 41 处（3 纯矿脉 + 38 共用）
     · 星耀(繁星)：官方 7 处 Therokis 火山岛事件点（官方描述标注 7 处均含 OSD 与 Element Node）——剔除 Wikily 左下角假点
     · 龙国：元素矿脉=12 处解包点位（与 Wikily 错标为「轨道空投」的 12 个点一致）；龙国没有轨道空投
   - 神器（artifact）：官方 Wiki 神器名单（slug 集合）校准 + Wikily 洞内神器精确 GPS 坐标与中文名（8 张图有神器）
2) 补齐官方 ASA 探索图中有、但此前漏抓的矿脉类普通资源到 resources/<map>.json：
   - 畸变：气矿脉 gas-vein(169)、电荷节点 charge-node(76)
   - 仙境：油井 oil-vein(46)、水矿脉 water-vein(67)
   - 星耀：油井 oil-vein(61)、气矿脉 gas-vein(24)、水矿脉 water-vein(23)
3) 刷怪数据按官方 Wiki `Data:Spawn Map`（解包 DinoSpawnEntries）校准：
   - 龙国（与官方差距大）：同名物种采用官方刷怪网格，官方未列的 Wikily 物种保留
   - 其余 9 图（与官方差距小）：现有 Wikily 网格不动，仅补入官方有而现有缺失的物种（如 Alpha 精英龙等变体）
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BRIDGE_DIR = ROOT / "bridge"
MAPDATA = BRIDGE_DIR / "mapdata"
sys.path.insert(0, str(BRIDGE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_wikily_mapdata as bwk  # noqa: E402
from bot import DinosaurNames  # noqa: E402

CACHE_DIR = Path(__file__).resolve().parent / "_cache_official"
WIKI_CACHE = CACHE_DIR / "wiki_wt"
WIKI_CACHE.mkdir(parents=True, exist_ok=True)
BACKUP_DIR = Path(__file__).resolve().parent / "_backup_pre_official"

WIKILY_CACHE = Path(__file__).resolve().parent / "_cache_wikily"
GRID_N = 56

CURL_HEADERS = [
    "-A", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
    "-H", "Accept: application/json,text/html,application/xhtml+xml,*/*;q=0.8",
    "-H", "Accept-Language: en-US,en;q=0.9",
    "-H", "Sec-Fetch-Dest: empty",
    "-H", "Sec-Fetch-Mode: cors",
    "-H", "Sec-Fetch-Site: same-origin",
]


def fetch_curl(url: str) -> bytes:
    p = subprocess.run(["curl", "-sL", "--max-time", "60", "--retry", "3", *CURL_HEADERS, url], capture_output=True)
    if not p.stdout:
        raise RuntimeError(f"curl 无返回: {url}")
    return p.stdout


def get_wikitext(page_title: str) -> str:
    key = re.sub(r"[^A-Za-z0-9_-]+", "_", page_title.replace("Data:", ""))
    fp = WIKI_CACHE / f"{key}.json"
    if fp.is_file():
        return fp.read_text(encoding="utf-8")
    url = "https://ark.wiki.gg/api.php?" + urllib.parse.urlencode({
        "action": "parse", "page": page_title, "prop": "wikitext", "format": "json", "formatversion": "2",
    })
    raw = fetch_curl(url)
    data = json.loads(raw)
    wt = ((data.get("parse") or {}).get("wikitext")) or ""
    fp.write_text(wt, encoding="utf-8")
    return wt


def load_merged_map(page_title: str, depth: int = 0) -> dict:
    if depth > 4 or not page_title.startswith("Data:"):
        return {"markers": {}, "groups": {}}
    wt = get_wikitext(page_title)
    if not wt.strip():
        return {"markers": {}, "groups": {}}
    try:
        d = json.loads(wt)
    except Exception:
        return {"markers": {}, "groups": {}}
    merged: dict = {"markers": {}, "groups": {}}
    for inc in d.get("include") or []:
        sub = load_merged_map(inc, depth + 1)
        for k, v in (sub.get("markers") or {}).items():
            if isinstance(v, list):
                merged["markers"].setdefault(k, []).extend(v)
        merged["groups"].update(sub.get("groups") or {})
    for k, v in (d.get("markers") or {}).items():
        if isinstance(v, list):
            merged["markers"].setdefault(k, []).extend(v)
    merged["groups"].update(d.get("groups") or {})
    return merged


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(s or ""))).strip()


MAP_NAMES = {
    "the-island": "The Island", "scorched-earth": "Scorched Earth", "aberration": "Aberration",
    "extinction": "Extinction", "the-center": "The Center", "ragnarok": "Ragnarok",
    "valguero": "Valguero", "lost-colony": "Lost Colony", "dragontopia": "Dragontopia", "astraeos": "Astraeos",
}

OFF_RES_PAGE = {
    "the-island": "Data:Maps/Resources/The Island/ASA",
    "scorched-earth": "Data:Maps/Resources/Scorched Earth/ASA",
    "aberration": "Data:Maps/Resources/Aberration",
    "extinction": "Data:Maps/Resources/Extinction",
    "the-center": "Data:Maps/Resources/The Center",
    "ragnarok": "Data:Maps/Resources/Ragnarok",
    "valguero": "Data:Maps/Resources/Valguero",
    "lost-colony": "Data:Maps/Resources/Lost Colony/ASA",
    "dragontopia": "Data:Maps/Resources/Dragontopia/ASA",
    "astraeos": None,
}
OFF_EXP_PAGE = {
    "the-island": "Data:Maps/Exploration/The_Island/ASA",
    "scorched-earth": "Data:Maps/Exploration/Scorched Earth/ASA",
    "aberration": "Data:Maps/Exploration/Aberration/ASA",
    "extinction": "Data:Maps/Exploration/Extinction/ASA",
    "the-center": "Data:Maps/Exploration/The Center/ASA",
    "ragnarok": "Data:Maps/Exploration/Ragnarok/ASA",
    "valguero": "Data:Maps/Exploration/Valguero/ASA",
    "lost-colony": "Data:Maps/Exploration/Lost Colony/ASA",
    "dragontopia": "Data:Maps/Exploration/Dragontopia",
    "astraeos": "Data:Maps/Exploration/Astraeos/ASA",
}
OFF_SPAWN_PAGE = {
    "the-island": "Data:Spawn Map/The Island/ASA",
    "scorched-earth": "Data:Spawn Map/Scorched Earth/ASA",
    "aberration": "Data:Spawn Map/Aberration/ASA",
    "extinction": "Data:Spawn Map/Extinction/ASA",
    "the-center": "Data:Spawn Map/The Center/ASA",
    "ragnarok": "Data:Spawn Map/Ragnarok/ASA",
    "valguero": "Data:Spawn Map/Valguero/ASA",
    "lost-colony": "Data:Spawn Map/Lost Colony",
    "dragontopia": "Data:Spawn Map/Dragontopia",
    "astraeos": "Data:Spawn Map/Astraeos/ASA",
}

# 神器 slug -> (Wikily 中文全名 / 匹配键, 短名, 英文名)
ARTIFACT_SLUG_ZH = {
    "immune": ("上古神器之免疫", "免疫"),
    "cunning": ("上古神器之狡诈", "狡诈"),
    "hunter": ("上古神器之猎手", "猎手"),
    "brute": ("上古神器之残暴", "残暴"),
    "pack": ("上古神器之团结", "团结"),
    "massive": ("上古神器之稳重", "稳重"),
    "clever": ("上古神器之智慧", "智慧"),
    "skylord": ("上古神器之天主", "天主"),
    "devourer": ("上古神器之吞噬", "吞噬"),
    "strong": ("上古神器之强壮", "强壮"),
    "devious": ("上古神器之诡诈", "诡诈"),
    "destroyer": ("上古神器之灭世", "灭世"),
    "gatekeeper": ("上古神器之卫士", "卫士"),
    "crag": ("上古神器之岩壁", "岩壁"),
    "shadows": ("上古神器之暗影", "暗影"),
    "stalker": ("上古神器之潜行", "潜行"),
    "depths": ("上古神器之深渊", "深渊"),
    "growth": ("上古神器之增长", "增长"),
    "chaos": ("Artifact of Chaos", "混沌"),  # Wikily 里混了英文名，展示统一用「上古神器之混沌」
    "void": ("上古神器之虚空", "虚空"),
}

WATCH_GROUP_INFO = {
    "Watchtower: Volcano": ("volcano", "火山瞭望台", "#ff7043"),
    "Watchtower: Big Trees": ("forest", "森林瞭望台", "#43a047"),
    "Watchtower: Glacier": ("glacier", "雪山瞭望台", "#29b6f6"),
    "Watchtower: Electric Island": ("electric", "雷电岛瞭望台", "#ffd54f"),
    "Watchtower: Elemental Island": ("elemental", "元素岛瞭望台", "#ab47bc"),
}
WATCH_ORDER = ["volcano", "forest", "glacier", "electric", "elemental"]


def dec_col(col):
    if isinstance(col, dict) and "values" in col:
        vals, idx = col["values"], col.get("index")
        if isinstance(idx, list):
            return [vals[i] if isinstance(i, int) and 0 <= i < len(vals) else i for i in idx]
        return vals
    return col if isinstance(col, list) else []


def load_wikily_points(mid: str, map_key: str, cfgs_by_id: dict) -> list[dict]:
    u = cfgs_by_id[mid]["payloadUrl"]
    fp = WIKILY_CACHE / "payloads" / (hashlib.md5(u.encode()).hexdigest() + ".txt")
    m0 = json.loads(fp.read_text(encoding="utf-8"))["maps"][0]
    cols = {k: dec_col(v) for k, v in (m0.get("points") or {}).items()}
    n = max(len(cols[k]) for k in ("names", "x", "y") if k in cols)
    rows = [{k: (cols[k][i] if i < len(cols[k]) else None) for k in cols} for i in range(n)]
    # 逐图用带 GPS 的点位拟合纯线性换算（像素 x,y -> lon,lat），误差 <=0.05
    gps_re = re.compile(r"GPS[:：]\s*([0-9.]+)\s*[,，]\s*([0-9.]+)", re.I)
    pairs = []
    for p in rows:
        m = gps_re.search(str(p.get("descriptions") or ""))
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            if 0.05 <= lat <= 99.95 and 0.05 <= lon <= 99.95:
                pairs.append((p["x"], p["y"], lat, lon))
    nn = len(pairs)
    sy = sum(p[1] for p in pairs)
    slat = sum(p[2] for p in pairs)
    syy = sum(p[1] * p[1] for p in pairs)
    sylat = sum(p[1] * p[2] for p in pairs)
    ay = (nn * sylat - sy * slat) / (nn * syy - sy * sy)
    by = (slat - ay * sy) / nn
    sx = sum(p[0] for p in pairs)
    slon = sum(p[3] for p in pairs)
    sxx = sum(p[0] * p[0] for p in pairs)
    sxl = sum(p[0] * p[3] for p in pairs)
    cx = (nn * sxl - sx * slon) / (nn * sxx - sx * sx)
    dx = (slon - cx * sx) / nn
    for p in rows:
        m = gps_re.search(str(p.get("descriptions") or ""))
        if m:
            p["_lat"], p["_lon"] = float(m.group(1)), float(m.group(2))
        else:
            p["_lat"] = ay * p["y"] + by
            p["_lon"] = cx * p["x"] + dx
    return rows


def pt_ll(p: dict) -> tuple[float, float]:
    """返回 (lon=x, lat=y)。"""
    lat = p.get("lat", p.get("y"))
    lon = p.get("lon", p.get("x"))
    return round(float(lon), 2), round(float(lat), 2)


def make_zh_resolver(dn: DinosaurNames):
    bwk._EXTRA_PREFIX_ZH = tuple(list(bwk._EXTRA_PREFIX_ZH) + [
        ("Astral ", "星灵"), ("Lightning Infused ", "闪电灌注"),
    ])

    def resolve(raw_name: str):
        raw = str(raw_name or "").strip()
        got = dn._lookup(raw)
        if got:
            canon_en, zh = got[0], got[1]
        else:
            canon_en, zh = raw, ""
        if not zh:
            # 词库别名：Mosasaur -> Mosasaurus、T-Rex -> Rex
            alias_rest = canon_en.replace("Mosasaur", "Mosasaurus").replace("T-Rex", "Rex")
            zh = bwk.extra_zh_name(canon_en) or bwk.extra_zh_name(alias_rest)
        if not zh and canon_en.lower() in dn.by_en:
            zh = dn.by_en[canon_en.lower()]
        if not zh and canon_en.endswith(" Queen"):
            base_en = canon_en[:-6]
            base_alias = base_en.replace("Mosasaur", "Mosasaurus").replace("T-Rex", "Rex")
            got_b = dn._lookup(base_en)
            base_zh = (got_b[1] if got_b else "") or bwk.extra_zh_name(base_en) or bwk.extra_zh_name(base_alias)
            if base_zh and base_zh != base_en:
                zh = base_zh + "女王"
        return canon_en, zh
    return resolve


def main() -> None:
    MAPDATA.mkdir(parents=True, exist_ok=True)
    maps_idx_path = MAPDATA / "maps.json"

    # 首次备份原始 Wikily 产物（便于审计/回滚）；重跑前先从备份恢复，保证幂等
    if not BACKUP_DIR.exists():
        BACKUP_DIR.mkdir(parents=True)
        shutil.copytree(MAPDATA / "resources", BACKUP_DIR / "resources")
        shutil.copytree(MAPDATA / "spawns", BACKUP_DIR / "spawns")
        shutil.copy2(maps_idx_path, BACKUP_DIR / "maps.json")
        print(f"已备份原始 Wikily mapdata 到 {BACKUP_DIR}", flush=True)
    else:
        shutil.copytree(BACKUP_DIR / "resources", MAPDATA / "resources", dirs_exist_ok=True)
        shutil.copytree(BACKUP_DIR / "spawns", MAPDATA / "spawns", dirs_exist_ok=True)
        shutil.copy2(BACKUP_DIR / "maps.json", maps_idx_path)
        print(f"已从备份恢复原始 Wikily mapdata（幂等重跑）：{BACKUP_DIR}", flush=True)
    maps_idx = json.loads(maps_idx_path.read_text(encoding="utf-8"))

    # 并行拉取官方页面（含 include 递归在 load_merged_map 内部）
    print("拉取官方 Wiki DataMaps 页面...", flush=True)
    official_res: dict[str, dict] = {}
    official_exp: dict[str, dict] = {}
    official_sp: dict[str, list] = {}

    def _fetch_one(mid: str):
        exp = load_merged_map(OFF_EXP_PAGE[mid])
        res = load_merged_map(OFF_RES_PAGE[mid]) if OFF_RES_PAGE[mid] else {"markers": {}, "groups": {}}
        sp_wt = get_wikitext(OFF_SPAWN_PAGE[mid])
        sp = json.loads(sp_wt)
        return mid, res, exp, sp

    with ThreadPoolExecutor(max_workers=6) as ex:
        for mid, res, exp, sp in ex.map(_fetch_one, list(MAP_NAMES)):
            official_res[mid] = res
            official_exp[mid] = exp
            official_sp[mid] = sp
            print(f"  {mid}: res groups={len(res['markers'])}, exp groups={len(exp['markers'])}, spawn groups={len(sp)}", flush=True)

    # gamesomg 龙国解包元素矿脉（精确 2 位小数与难度）
    gm_fp = CACHE_DIR / "gamesomg_dragontopia.json"
    if gm_fp.is_file():
        gm_dt = json.loads(gm_fp.read_text(encoding="utf-8"))
    else:
        gm_dt = json.loads(fetch_curl("https://gamesomg.com/assets/data/ark-dragontopia-map.json"))
        gm_fp.write_text(json.dumps(gm_dt, ensure_ascii=False), encoding="utf-8")

    # Wikily 本地缓存 points（用于神器精确洞内 GPS 与龙国 12 矿脉交叉验证）
    cfgs = json.loads((WIKILY_CACHE / "map_configs.json").read_text(encoding="utf-8"))
    cfgs_by_id = {c["id"]: c for c in cfgs}
    map_key_by_id = {c["id"]: c["key"] for c in cfgs}
    wk_pts = {mid: load_wikily_points(mid, map_key_by_id[mid], cfgs_by_id) for mid in MAP_NAMES}

    pois_maps: dict[str, dict] = {}

    # ---------------- 1. 龙国瞭望台（官方 84 个） ----------------
    wt_markers = official_exp["dragontopia"]["markers"].get("watchtower") or []
    assert len(wt_markers) == 84, f"官方瞭望台数量异常: {len(wt_markers)}"
    wt_groups: dict[str, dict] = {}
    for m in wt_markers:
        raw_name = strip_tags(m.get("name"))  # 如 Watchtower: Big Trees #13
        gname = raw_name.split("#")[0].strip()
        key, label, color = WATCH_GROUP_INFO[gname]
        wt_groups.setdefault(key, {"key": key, "label": label, "color": color, "pts": []})["pts"].append(list(pt_ll(m)))
    wt_list = []
    for k in WATCH_ORDER:
        g = wt_groups[k]
        g["pts"].sort(key=lambda xy: (xy[1], xy[0]))
        assert len(g["pts"]) == (4 if k == "elemental" else 20), f"{k} 数量 {len(g['pts'])}"
        xs = [p[0] for p in g["pts"]]
        ys = [p[1] for p in g["pts"]]
        if k == "volcano":
            assert sum(xs) / len(xs) > 50 and sum(ys) / len(ys) > 50, "火山瞭望台应在右下"
        elif k == "forest":
            assert sum(xs) / len(xs) < 40 and sum(ys) / len(ys) > 50, "森林瞭望台应在左下"
        elif k == "glacier":
            assert sum(xs) / len(xs) < 40 and sum(ys) / len(ys) < 40, "雪山/冰川瞭望台应在左上"
        wt_list.append(g)
    pois_maps.setdefault("dragontopia", {})["watchtower"] = {"groups": wt_list}

    # ---------------- 2. 元素矿脉 & 轨道空投（灭绝、星耀、龙国） ----------------
    # 灭绝
    ext_exp_mk = official_exp["extinction"]["markers"]
    ext_osd_src = ext_exp_mk.get("orbital-supply-drops") or []
    ext_en_pure_src = ext_exp_mk.get("element-nodes") or []
    assert len(ext_osd_src) == 38 and len(ext_en_pure_src) == 3
    for p in ext_osd_src:
        desc = strip_tags(p.get("description"))
        assert "OSD" in desc and "Element Node" in desc
    for p in ext_en_pure_src:
        assert "Element Node" in strip_tags(p.get("description"))
    osd_pts = [list(pt_ll(p)) for p in ext_osd_src]
    en_pure = [list(pt_ll(p)) for p in ext_en_pure_src]
    en_shared = [list(pt_ll(p)) for p in ext_osd_src]
    pois_maps.setdefault("extinction", {})["orbital-drop"] = {
        "groups": [{"key": "all", "label": "轨道空投", "color": "#ffa726", "pts": sorted(osd_pts)}],
        "note": "官方 Wiki 收录 38 处轨道空投事件点（含与矿脉共用位置）",
    }
    pois_maps["extinction"]["element-vein"] = {
        "groups": [
            {"key": "pure", "label": "纯矿脉点", "color": "#ce93d8", "pts": sorted(en_pure)},
            {"key": "shared", "label": "矿脉/空投共用点", "color": "#8e24aa", "pts": sorted(en_shared)},
        ],
        "note": "官方 Wiki 标注 41 处可刷元素矿脉位置（38 处共用 + 3 处纯矿脉）",
    }

    # 星耀（官方 7 个 Therokis 事件点）
    ast_exp_mk = official_exp["astraeos"]["markers"]
    ast_osd_src = ast_exp_mk.get("orbital-supply-drops") or []
    assert len(ast_osd_src) == 7, f"星耀官方空投数 {len(ast_osd_src)}"
    for p in ast_osd_src:
        desc = strip_tags(p.get("description"))
        assert "OSD" in desc and "Element Node" in desc, f"星耀点描述缺事件: {desc}"
    ast_pts = sorted(list(pt_ll(p)) for p in ast_osd_src)
    for x, y in ast_pts:
        assert 45.0 <= x <= 76.0 and 50.0 <= y <= 75.0, f"星耀点不在 Therokis 火山岛: ({x},{y})"
    pois_maps.setdefault("astraeos", {})["orbital-drop"] = {
        "groups": [{"key": "all", "label": "轨道空投", "color": "#ffa726", "pts": ast_pts}],
        "note": "星耀轨道空投位于 Therokis 火山岛，共 7 处事件刷新点（已剔除第三方地图左下角假点）",
    }
    pois_maps["astraeos"]["element-vein"] = {
        "groups": [{"key": "all", "label": "元素矿脉", "color": "#ab47bc", "pts": ast_pts}],
        "note": "星耀元素矿脉与空投共用 Therokis 火山岛的 7 处事件刷新点",
    }

    # 龙国元素矿脉（12 个，交叉验证 Wikily 错标为 OSD 的 12 点）
    evein = gm_dt["evein"]
    assert len(evein) == 12
    wk_dt_osd = [(p["_lon"], p["_lat"]) for p in wk_pts["dragontopia"] if p["categories"] == "Orbital supply drops"]
    assert len(wk_dt_osd) == 12
    easy_pts, hard_pts = [], []
    for row in evein:
        lat, lon = round(float(row[0]), 2), round(float(row[1]), 2)
        title = str((row[3] or {}).get("t") or "")
        # 交叉验证：必须能找到 Wikily 那 12 个「伪 OSD」点之一在 0.2 格以内
        near = min(math.hypot(lon - wx, lat - wy) for wx, wy in wk_dt_osd)
        assert near <= 0.2, f"龙国矿脉 ({lon},{lat}) 与 Wikily 12 点对不上 (min dist {near:.2f})"
        if "Easy" in title:
            easy_pts.append([lon, lat])
        else:
            hard_pts.append([lon, lat])
    assert len(easy_pts) == 2 and len(hard_pts) == 10
    pois_maps["dragontopia"]["element-vein"] = {
        "groups": [
            {"key": "easy", "label": "简单矿脉", "color": "#66bb6a", "pts": sorted(easy_pts)},
            {"key": "hard", "label": "困难矿脉", "color": "#ab47bc", "pts": sorted(hard_pts)},
        ],
        "note": "龙国没有轨道空投；第三方 Wiki 标为「轨道空投」的 12 个点位经官方解包对照确认是元素矿脉（简单 2 + 困难 10）",
    }

    # ---------------- 3. 神器（官方名单 + Wikily 洞内坐标） ----------------
    for mid in MAP_NAMES:
        exp_mk = official_exp[mid]["markers"]
        slugs = sorted({k.split("cc:")[1].strip() for k in exp_mk if k.startswith("artifact cave cc:")})
        if not slugs:
            assert mid in ("lost-colony", "dragontopia"), f"{mid} 未识别到官方神器但预期应有"
            continue
        wk_arts = [p for p in wk_pts[mid] if p["categories"] == "Artifacts"]
        items = []
        used_wk = set()
        for slug in slugs:
            wk_zh_key, short = ARTIFACT_SLUG_ZH[slug]
            full_zh = f"上古神器之{short}"
            cands = [(idx, p) for idx, p in enumerate(wk_arts)
                     if str(p.get("names")) == wk_zh_key and idx not in used_wk]
            assert len(cands) == 1, f"{mid} 神器 {slug} ({wk_zh_key}) 在 Wikily 中匹配数={len(cands)}"
            idx, wp = cands[0]
            used_wk.add(idx)
            items.append({
                "key": slug, "name": full_zh, "short": short,
                "en": str(wp.get("names")) if wp.get("names") != "Artifact of Chaos" else "Artifact of Chaos",
                "x": round(wp["_lon"], 2), "y": round(wp["_lat"], 2),
            })
        items.sort(key=lambda it: it["key"])
        pois_maps.setdefault(mid, {})["artifact"] = {
            "items": items,
            "note": "神器名单按官方 ARK Wiki 校准（已剔除畸变多余假神器点），坐标为洞内神器位置",
        }

    (MAPDATA / "pois.json").write_text(json.dumps({
        "version": 1, "maps": pois_maps,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"pois.json 写入完成：{len(pois_maps)} 张图有 POI 数据，大小 {(MAPDATA / 'pois.json').stat().st_size // 1024} KB", flush=True)

    # ---------------- 4. 补齐普通矿脉资源（官方 ASA 探索图） ----------------
    extra_veins = {
        "aberration": {"gas-vein": "gas-vein", "charge-node": "charge-node"},
        "ragnarok": {"oil-vein": "oil-vein", "water-vein": "water-vein"},
        "astraeos": {"oil-vein": "oil-vein", "gas-vein": "gas-vein", "water-vein": "water-vein"},
    }
    m_by_id = {m["id"]: m for m in maps_idx["maps"]}
    for mid, rmap in extra_veins.items():
        exp_mk = official_exp[mid]["markers"]
        res_fp = MAPDATA / "resources" / f"{mid}.json"
        doc = json.loads(res_fp.read_text(encoding="utf-8"))
        groups = doc.setdefault("groups", {})
        for rid, ogk in rmap.items():
            assert not groups.get(rid), f"{mid} {rid} 已有 {len(groups[rid])} 点，不覆盖非空旧数据"
            pts = sorted({(round(x, 2), round(y, 2)) for x, y in (pt_ll(p) for p in exp_mk.get(ogk) or [])
                          if 0 <= x <= 100 and 0 <= y <= 100})
            groups[rid] = [[x, y, 0] for x, y in pts]
            if rid in m_by_id[mid].setdefault("resources", {}):
                pass
            m_by_id[mid]["resources"][rid] = [len(groups[rid]), 0, 0]
            print(f"  补资源 {mid}/{rid}: {len(groups[rid])} 点（官方 ASA 探索图）", flush=True)
        # 按资源名排序保持整齐
        doc["groups"] = dict(sorted(groups.items()))
        res_fp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # ---------------- 5. 刷怪校准（官方解包 DinoSpawnEntries） ----------------
    dn = DinosaurNames(BRIDGE_DIR / "dinosaur_names.json")
    resolve_zh = make_zh_resolver(dn)
    label_override = {"Acrocanthosaurus": "高棘龙", "Spino": "脊背龙", "Managarmr": "玛纳迦尔姆"}

    for mid in MAP_NAMES:
        groups = official_sp[mid]
        # 每个物种收集加权矩形 [(x1,y1,x2,y2,w)]
        sp_rects: dict[str, dict] = {}
        for g in groups:
            entries = g.get("e") or []
            ecs = [float(e.get("c") or 0) for e in entries]
            esum = sum(ecs) or 1.0
            for reg in g.get("s") or []:
                f = float(reg.get("f") or 0)
                if f <= 0:
                    continue
                rects_raw = reg.get("l") or []
                for e, ec in zip(entries, ecs):
                    if ec <= 0:
                        continue
                    sl = e.get("s") or []
                    ss = sum(float(s.get("c") or 0) if isinstance(s, dict) else float(s[1]) for s in sl) or 1.0
                    for s in sl:
                        raw_nm = s.get("n") if isinstance(s, dict) else s[0]
                        sc = float(s.get("c") or 0) if isinstance(s, dict) else float(s[1])
                        if not str(raw_nm or "").strip() or sc <= 0:
                            continue
                        canon_en, zh = resolve_zh(str(raw_nm))
                        w = f * (ec / esum) * (sc / ss)
                        ent = sp_rects.setdefault(canon_en, {"zh": zh or canon_en, "rects": []})
                        if ent["zh"] == canon_en and zh:
                            ent["zh"] = zh
                        for r in rects_raw:
                            if len(r) >= 4:
                                try:
                                    ent["rects"].append((float(r[0]), float(r[1]), float(r[2]), float(r[3]), w))
                                except (TypeError, ValueError):
                                    pass
        off_species_out: dict[str, dict] = {}
        for canon_en, ent in sp_rects.items():
            cells = bwk.compute_grid(ent["rects"], GRID_N)
            if not cells:
                continue
            zh = label_override.get(canon_en) or ent["zh"] or canon_en
            if zh == canon_en:
                zh = bwk.extra_zh_name(canon_en) or canon_en
            off_species_out[canon_en] = {"zh": zh, "w": round(sum(r[4] for r in ent["rects"]), 4), "cells": cells}

        sp_fp = MAPDATA / "spawns" / f"{mid}.json"
        doc = json.loads(sp_fp.read_text(encoding="utf-8"))
        cur_sp = doc["species"]
        added, replaced = 0, 0
        if mid == "dragontopia":
            # 龙国差距大：官方物种优先（用官方网格覆盖同名，保留原有非英文中文名）
            for canon_en, off in off_species_out.items():
                old_zh = str((cur_sp.get(canon_en) or {}).get("zh") or "")
                zh = label_override.get(canon_en) or (old_zh if old_zh and not old_zh.isascii() else "") or off["zh"]
                replaced += 1 if canon_en in cur_sp else 0
                added += 0 if canon_en in cur_sp else 1
                cur_sp[canon_en] = {"zh": zh, "w": off["w"], "cells": off["cells"]}
        else:
            # 其余图差距小：只补官方有而现有没有的物种（如精英 Alpha 龙）
            for canon_en, off in off_species_out.items():
                if canon_en not in cur_sp:
                    cur_sp[canon_en] = off
                    added += 1
        # 清理无 cells 项 & 检查英文名残留
        doc["species"] = {k: v for k, v in cur_sp.items() if v.get("cells")}
        untrans = [k for k, v in doc["species"].items() if v.get("zh") == k and re.search(r"[A-Za-z]", k)]
        m_by_id[mid]["spawn_species"] = len(doc["species"])
        sp_fp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"  刷怪 {mid}: 替换 {replaced} 种, 新增 {added} 种 -> 共 {len(doc['species'])} 种，英文残留名 {len(untrans)}: {untrans[:5]}", flush=True)

    maps_idx_path.write_text(json.dumps(maps_idx, ensure_ascii=False, indent=1), encoding="utf-8")
    total_bytes = sum(p.stat().st_size for p in MAPDATA.rglob("*") if p.is_file())
    print(f"[done] mapdata 共 {total_bytes / 1048576:.2f} MB（含新增 pois.json）", flush=True)


if __name__ == "__main__":
    main()
