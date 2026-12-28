#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 CrossChat 资源分布 / 刷龙密度图的数据包（开发时运行，运行时不联网）。

数据来源：ARK Wiki DataMaps（https://ark.wiki.gg，CC BY-SA 4.0）
  - 资源点位：Data:Maps/Resources/<Map>[/ASA]
  - 刷龙刷新组：Data:Spawn Map/<Map>[/ASA]
  - 底图：各资源页 background.image 字段（或下面的 BG 覆盖表）

输出到 bridge/mapdata/：
  maps.json                地图/资源/刷龙统计汇总
  resources/<map>.json     资源点位（按规范资源 id 合并）
  spawns/<map>.json        刷龙刷新组（精简后的原始结构）
  base/<map>.jpg           1400×1400 底图（JPEG）

用法：python tools/mapdata/build_mapdata.py [--maps aberration,ragnarok] [--no-fetch]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "bridge" / "mapdata"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CACHE_DIR = Path(__file__).resolve().parent / "_cache"

BASE_SIZE = 1400
BASE_QUALITY = 85

# 地图表：id / 中文名 / 英文名 / 别名 / 资源页 / 刷龙页 / 底图文件名
MAPS = [
    dict(id="the-island", name="孤岛", en="The Island",
         aliases=["孤岛", "island", "the island"], codes=["gd"],
         res="Data:Maps/Resources/The Island/ASA", spawn="Data:Spawn Map/The Island/ASA",
         bg="The Island map ASA.jpg"),
    dict(id="scorched-earth", name="焦土", en="Scorched Earth",
         aliases=["焦土", "scorched earth", "scorched"], codes=["jt"],
         res="Data:Maps/Resources/Scorched Earth/ASA", spawn="Data:Spawn Map/Scorched Earth/ASA",
         bg="Scorched Earth map ASA.jpg"),
    dict(id="aberration", name="畸变", en="Aberration",
         aliases=["畸变", "aberration"], codes=["jb"],
         res="Data:Maps/Resources/Aberration", spawn="Data:Spawn Map/Aberration/ASA",
         bg="Aberration map ASA.jpg"),
    dict(id="extinction", name="灭绝", en="Extinction",
         aliases=["灭绝", "extinction"], codes=["mj"],
         res="Data:Maps/Resources/Extinction", spawn="Data:Spawn Map/Extinction/ASA",
         bg="Extinction map ASA.jpg"),
    dict(id="the-center", name="中心岛", en="The Center",
         aliases=["中心岛", "center", "the center"], codes=["zxd"],
         res="Data:Maps/Resources/The Center", spawn="Data:Spawn Map/The Center/ASA",
         bg="The Center map ASA.jpg"),
    dict(id="ragnarok", name="仙境", en="Ragnarok",
         aliases=["仙境", "ragnarok"], codes=["xj"],
         res="Data:Maps/Resources/Ragnarok", spawn="Data:Spawn Map/Ragnarok/ASA",
         bg="Ragnarok map ASA.jpg"),
    dict(id="valguero", name="瓦尔盖罗", en="Valguero",
         aliases=["瓦尔盖罗", "瓦盖罗", "瓦尔", "瓦而", "瓦儿", "瓦盖", "valguero", "val"], codes=["wgl", "wge"],
         res="Data:Maps/Resources/Valguero", spawn="Data:Spawn Map/Valguero/ASA",
         bg="Valguero map ASA.jpg"),
    dict(id="lost-island", name="失落之地", en="Lost Island",
         aliases=["失落之地", "失落岛", "失落之岛", "失落", "lost island"], codes=["sld"],
         res="Data:Maps/Resources/Lost Island", spawn="Data:Spawn Map/Lost Island",
         bg="Lost Island Map.jpg"),
    dict(id="lost-colony", name="失落殖民地", en="Lost Colony",
         aliases=["失落殖民地", "殖民地", "lost colony"],
         res="Data:Maps/Resources/Lost Colony/ASA", spawn="Data:Spawn Map/Lost Colony",
         bg="Lost Colony Map ASA.jpg"),
    dict(id="dragontopia", name="龙之国度", en="Dragontopia",
         aliases=["龙之国度", "龙国", "dragontopia"], codes=["lzg"],
         res="Data:Maps/Resources/Dragontopia/ASA", spawn="Data:Spawn Map/Dragontopia",
         bg="Dragontopia map.png"),
]

# 资源分组 -> 规范资源 id（原始分组名先去掉 tier-N / cave 后缀再查表）
BASE_GROUP_MAP = {
    "organic-polymer": "polymer",
    "black-pearl": "black-pearl",
    "metal": "metal",
    "metal-rich": "metal-rich",
    "crystal": "crystal",
    "crystal-rich": "crystal",
    "obsidian": "obsidian",
    "oil": "oil",
    "oil-rock": "oil",
    "oil-vein": "oil-vein",
    "silica": "silica",
    "silica pearls": "silica",
    "sulfur": "sulfur",
    "gem-blue": "gem-blue",
    "gem-green": "gem-green",
    "gem-red": "gem-red",
    "silk": "silk",
    "honey": "honey",
    "cactus": "cactus-sap",
    "rare-flower": "rare-flower",
    "rockarrot": "rockarrot",
    "savoroot": "savoroot",
    "longrass": "longrass",
    "citronal": "citronal",
    "clay": "clay",
    "salt": "salt",
    "keratin": "keratin",
    "element-ore": "element-ore",
    "element-dust": "element-dust",
    "element-shard": "element-shard",
    "charge-node": "charge-node",
    "gas": "gas",
    "gas-vein": "gas-vein",
    "water-vein": "water-vein",
    "mushroom": "mushroom",
    "plant-r": "plant-r",
    "plant-y": "plant-y",
    "plant-x": "plant-x",
    "ambergris": "ambergris",
    "nameless-venom": "nameless-venom",
    "GrassAlchemycrystal": "alchemy-grass",
    "GlacialAlchemyCrystal": "alchemy-glacial",
    "ElectricAlchemycrystal": "alchemy-electric",
    "VolcanicAlchemyCrystal": "alchemy-volcanic",
    "ElementAlchemycrystal": "alchemy-element",
    "Red-Sap": "red-sap",
    "Blue-Sap": "blue-sap",
    "FungalWood": "fungal-wood",
}
# 这些分组不是资源点（地标/祭坛等），不参与资源图
SKIP_GROUPS = {"obelisk-blue", "obelisk-green", "obelisk-red", "obelisk-yellow"}


def canonical_group(raw: str) -> str | None:
    g = str(raw).strip()
    if not g or g in SKIP_GROUPS or g.startswith("obelisk"):
        return None
    base = re.sub(r"\s+tier-\d+$", "", g, flags=re.I)
    base = re.sub(r"\s+cave$", "", base, flags=re.I)
    # Silica Pearls 在原始数据里有 "silica pearls" 写法；做大小写不敏感匹配
    for k, v in BASE_GROUP_MAP.items():
        if k.lower() == base.lower():
            return v
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or None


def parse_wiki_json(text: str):
    """解析 wiki 的 JSON（允许 // 注释与尾逗号）。"""
    out = []
    i, n = 0, len(text)
    ins = esc = False
    while i < n:
        c = text[i]
        if ins:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                ins = False
            i += 1
            continue
        if c == '"':
            ins = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(c)
        i += 1
    s = "".join(out)
    s = re.sub(r",(\s*[}\]])", r"\1", s)
    return json.loads(s)


def curl(args: list[str]) -> bytes:
    proc = subprocess.run(["curl", "-s", "-L", "--max-time", "90", "-A", UA, *args],
                          capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"curl 失败: {args} -> {proc.stderr.decode('utf-8', 'replace')[:200]}")
    return proc.stdout


def fetch_raw(page: str, force: bool = False) -> str:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^A-Za-z0-9._-]+", "_", page)
    fp = CACHE_DIR / (key + ".txt")
    if fp.is_file() and not force:
        txt = fp.read_text(encoding="utf-8")
        if txt and not txt.startswith("#REDIRECT"):
            return txt
    url = "https://ark.wiki.gg/wiki/" + urllib.parse.quote(page.replace(" ", "_")) + "?action=raw"
    raw = curl([url]).decode("utf-8", "replace")
    m = re.match(r"\s*#REDIRECT\s*\[\[([^\]]+)\]\]", raw, re.I)
    if m:
        return fetch_raw(m.group(1).strip(), force)
    if raw.lstrip().startswith("<!DOCTYPE") or "<html" in raw[:400].lower():
        raise RuntimeError(f"抓取 {page} 得到 HTML（被拦截或页面不存在）")
    fp.write_text(raw, encoding="utf-8")
    return raw


def fetch_image_url(filename: str) -> str:
    api = ("https://ark.wiki.gg/api.php?action=query&prop=imageinfo&iiprop=url|size&format=json&titles="
           + urllib.parse.quote("File:" + filename))
    data = json.loads(curl([api]).decode("utf-8", "replace"))
    for p in (data.get("query", {}).get("pages") or {}).values():
        ii = p.get("imageinfo") or []
        if ii:
            return str(ii[0].get("url") or "")
    raise RuntimeError(f"找不到底图文件: {filename}")


def points_from_markers(markers: dict) -> dict:
    """原始 markers -> {canonical_id: [[x%, y%, nodes], ...]}"""
    out: dict[str, list] = {}
    for raw_group, arr in (markers or {}).items():
        cid = canonical_group(raw_group)
        if not cid or not isinstance(arr, list):
            continue
        bucket = out.setdefault(cid, [])
        for m in arr:
            if not isinstance(m, dict):
                continue
            if "x" in m and "y" in m:
                x, y = m.get("x"), m.get("y")
            elif "lon" in m and "lat" in m:
                x, y = m.get("lon"), m.get("lat")
            elif "longitude" in m and "latitude" in m:
                x, y = m.get("longitude"), m.get("latitude")
            else:
                continue
            try:
                x = float(x)
                y = float(y)
            except (TypeError, ValueError):
                continue
            if not (-2.0 <= x <= 102.0 and -2.0 <= y <= 102.0):
                continue
            x = min(100.0, max(0.0, x))
            y = min(100.0, max(0.0, y))
            nodes = 0
            name = str(m.get("name") or "")
            mm = re.search(r"(\d+)", name)
            if mm:
                nodes = int(mm.group(1))
            bucket.append([round(x, 2), round(y, 2), nodes])
    # 去重（同一坐标同一分组可能重复出现）
    cleaned = {}
    for cid, pts in out.items():
        seen = {}
        for x, y, n in pts:
            key = (x, y)
            if key in seen:
                if n > seen[key]:
                    seen[key] = n
            else:
                seen[key] = n
        if seen:
            cleaned[cid] = [[x, y, n] for (x, y), n in seen.items()]
    return cleaned


def trim_spawns(raw) -> list:
    """精简刷龙刷新组：只保留 权重/刷新矩形/刷新条目/物种占比。"""
    groups = []
    if not isinstance(raw, list):
        return groups
    for g in raw:
        if not isinstance(g, dict):
            continue
        entries = []
        for e in g.get("e") or []:
            if not isinstance(e, dict):
                continue
            species = []
            for s in e.get("s") or []:
                if not isinstance(s, dict):
                    continue
                nm = str(s.get("n") or "").strip()
                if not nm:
                    continue
                try:
                    c = float(s.get("c", 1.0))
                except (TypeError, ValueError):
                    c = 1.0
                species.append([nm, round(c, 4)])
            if species:
                try:
                    ec = float(e.get("c", 1.0))
                except (TypeError, ValueError):
                    ec = 1.0
                entries.append({"c": round(ec, 4), "s": species})
        spawners = []
        for sp in g.get("s") or []:
            if not isinstance(sp, dict):
                continue
            rects = []
            for r in sp.get("l") or []:
                if not isinstance(r, (list, tuple)) or len(r) < 4:
                    continue
                try:
                    a, b, c2, d = (float(v) for v in r[:4])
                except (TypeError, ValueError):
                    continue
                # [lat1, lon1, lat2, lon2] -> 规范化成 [lon1, lat1, lon2, lat2]
                rects.append([round(min(b, d), 2), round(min(a, c2), 2),
                              round(max(b, d), 2), round(max(a, c2), 2)])
            if not rects:
                continue
            try:
                f = float(sp.get("f", 1.0))
            except (TypeError, ValueError):
                f = 1.0
            spawners.append({"f": round(f, 4), "l": rects})
        if not entries or not spawners:
            continue
        groups.append({"n": str(g.get("n") or ""), "e": entries, "s": spawners})
    return groups


def build_map(m: dict, fetch_images: bool = True) -> dict:
    res_raw = fetch_raw(m["res"])
    res = parse_wiki_json(res_raw)
    bg_name = ""
    bg_field = res.get("background")
    if isinstance(bg_field, dict):
        bg_name = str(bg_field.get("image") or "")
    elif isinstance(bg_field, str):
        bg_name = bg_field
    bg_name = bg_name or m["bg"]
    pts = points_from_markers(res.get("markers") or {})

    spawn_raw = fetch_raw(m["spawn"])
    spawn_groups = trim_spawns(parse_wiki_json(spawn_raw))

    # ---- 底图 ----
    base_rel = f"base/{m['id']}.jpg"
    base_path = OUT_DIR / base_rel
    if fetch_images or not base_path.is_file():
        from PIL import Image
        import io
        url = fetch_image_url(bg_name)
        if not url:
            raise RuntimeError(f"{m['id']}: 底图 URL 为空")
        data = curl(["-e", "https://ark.wiki.gg/", url])
        im = Image.open(io.BytesIO(data)).convert("RGB")
        if im.width != im.height:
            side = min(im.width, im.height)
            left = (im.width - side) // 2
            top = (im.height - side) // 2
            im = im.crop((left, top, left + side, top + side))
        if im.width > BASE_SIZE:
            im = im.resize((BASE_SIZE, BASE_SIZE), Image.LANCZOS)
        base_path.parent.mkdir(parents=True, exist_ok=True)
        im.save(base_path, "JPEG", quality=BASE_QUALITY, optimize=True, progressive=True)

    # ---- 写资源点位 ----
    res_path = OUT_DIR / "resources" / f"{m['id']}.json"
    res_path.parent.mkdir(parents=True, exist_ok=True)
    res_path.write_text(json.dumps({"groups": pts}, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8")
    # ---- 写刷龙数据 ----
    sp_path = OUT_DIR / "spawns" / f"{m['id']}.json"
    sp_path.parent.mkdir(parents=True, exist_ok=True)
    sp_path.write_text(json.dumps({"groups": spawn_groups}, ensure_ascii=False, separators=(",", ":")),
                       encoding="utf-8")

    species = set()
    for g in spawn_groups:
        for e in g["e"]:
            for nm, _c in e["s"]:
                species.add(nm)
    res_stats = {cid: [len(v), sum(n for _, _, n in v), sum(1 for _, _, n in v if n > 0)]
                 for cid, v in sorted(pts.items(), key=lambda kv: -len(kv[1]))}
    print(f"[ok] {m['id']:14s} 资源 {len(res_stats):2d} 种/{sum(s[0] for s in res_stats.values()):5d} 点"
          f"  刷龙 {len(spawn_groups):3d} 组/{len(species):3d} 种  底图 {bg_name} "
          f"({base_path.stat().st_size // 1024} KB)", flush=True)
    return {
        "id": m["id"], "name": m["name"], "en": m["en"], "aliases": m["aliases"],
        **({"codes": m["codes"]} if m.get("codes") else {}),
        "base": base_rel,
        "resources": res_stats,
        "spawn_groups": len(spawn_groups),
        "spawn_species": len(species),
        "source_res": m["res"], "source_spawn": m["spawn"], "bg_file": bg_name,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--maps", default="", help="只构建指定地图 id（逗号分隔）")
    ap.add_argument("--no-fetch", action="store_true", help="不重新下载底图（仅重算数据）")
    ap.add_argument("--force", action="store_true", help="忽略本地缓存重新抓取 wiki")
    args = ap.parse_args()
    if args.force:
        for p in CACHE_DIR.glob("*.txt") if CACHE_DIR.is_dir() else []:
            p.unlink()
    only = {x.strip() for x in args.maps.split(",") if x.strip()}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    index_path = OUT_DIR / "maps.json"
    old = {}
    if index_path.is_file():
        try:
            old = {m["id"]: m for m in json.loads(index_path.read_text(encoding="utf-8")).get("maps", [])}
        except Exception:  # noqa: BLE001
            old = {}
    results = []
    for m in MAPS:
        if only and m["id"] not in only:
            if m["id"] in old:
                results.append(old[m["id"]])
            continue
        try:
            results.append(build_map(m, fetch_images=not args.no_fetch))
        except Exception as exc:  # noqa: BLE001
            print(f"[ERR] {m['id']}: {exc}", file=sys.stderr, flush=True)
            if m["id"] in old:
                results.append(old[m["id"]])
    results.sort(key=lambda x: [mm["id"] for mm in MAPS].index(x["id"]))
    index = {
        "version": 1,
        "source": "ARK Wiki DataMaps (https://ark.wiki.gg)",
        "license": "CC BY-SA 4.0",
        "base_size": BASE_SIZE,
        "maps": results,
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    total_bytes = sum(p.stat().st_size for p in OUT_DIR.rglob("*") if p.is_file())
    print(f"[done] {len(results)} 张地图，mapdata 共 {total_bytes / 1048576:.1f} MB -> {OUT_DIR}")


if __name__ == "__main__":
    main()
