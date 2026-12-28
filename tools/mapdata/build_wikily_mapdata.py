#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 Wikily (https://wikily.gg/zh-cn/ark-survival-ascended) 构建 CrossChat 地图数据包。

数据源（开发期构建用，机器人运行时完全离线读本地 mapdata/）：
  - 底图：Wikily 瓦片 map-tiles/{z}/{x}/{y}.webp（z=-2 整幅 8×8 瓦片 = 2048×2048）
  - 资源：Wikily 图层接口 /api/ext/tiled-maps/maps/<mapId>/layers/resource/items
  - 刷龙：Wikily 图层接口 /api/ext/tiled-maps/maps/<mapId>/layers/creature/items
坐标约定（已与 Wikily 页面截图逐像素核对）：
  - x = lon（从左往右 0~100%），y = lat（从上往下 0~100%）
  - 矩形 x,y,x2,y2 直接对应屏幕百分比矩形，切勿交换 x/y！
刷龙存储：构建期把精确矩形按权重 c 预计算到 56×56 网格，只存非零稀疏格 [j, i, 量化强度]。

因 Wikily 有 Cloudflare 防护，脚本通过一个已过 CF 校验的本机 Edge/Chrome CDP 端口
在页面上下文里并发 fetch 接口（--cdp-port，默认 19223）。
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import re
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiohttp
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
BRIDGE_DIR = ROOT / "bridge"
sys.path.insert(0, str(BRIDGE_DIR))
from bot import DinosaurNames  # noqa: E402

OUT_DIR = BRIDGE_DIR / "mapdata"
CACHE_DIR = Path(__file__).resolve().parent / "_cache_wikily"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 本程序支持的 10 张地图：内部 id、中文显示名、Wikily 页面 slug、地图缩写
MAP_DEFS = [
    dict(id="the-island", name="孤岛", en="The Island", page="the-island", key="theisland",
         aliases=["孤岛", "island", "the island"], codes=["gd"]),
    dict(id="scorched-earth", name="焦土", en="Scorched Earth", page="scorched-earth", key="scorchedearth",
         aliases=["焦土", "scorched earth", "scorched"], codes=["jt"]),
    dict(id="aberration", name="畸变", en="Aberration", page="aberration", key="aberration",
         aliases=["畸变", "aberration"], codes=["jb"]),
    dict(id="extinction", name="灭绝", en="Extinction", page="extinction", key="extinction",
         aliases=["灭绝", "extinction"], codes=["mj"]),
    dict(id="the-center", name="中心岛", en="The Center", page="the-center", key="thecenter",
         aliases=["中心岛", "center", "the center"], codes=["zxd"]),
    dict(id="ragnarok", name="仙境", en="Ragnarok", page="ragnarok", key="ragnarok",
         aliases=["仙境", "ragnarok"], codes=["xj"]),
    dict(id="valguero", name="瓦尔盖罗", en="Valguero", page="valguero", key="valguero",
         aliases=["瓦尔盖罗", "瓦盖罗", "瓦尔", "瓦而", "瓦儿", "瓦盖", "valguero", "val"], codes=["wgl", "wge"]),
    # 用户指定：失落之地 = https://wikily.gg/zh-cn/ark-survival-ascended/maps/lost-colony
    dict(id="lost-colony", name="失落之地", en="Lost Colony", page="lost-colony", key="lostcolony",
         aliases=["失落之地", "失落殖民地", "失落岛", "失落之岛", "失落", "lost colony", "lost island"], codes=["sld"]),
    dict(id="dragontopia", name="龙之国度", en="Dragontopia", page="dragontopia", key="dragontopia",
         aliases=["龙之国度", "龙国", "dragontopia"], codes=["lzg"]),
    # 用户指定新增：星耀 = Astraeos，也叫繁星
    dict(id="astraeos", name="星耀", en="Astraeos", page="astraeos", key="astraeos",
         aliases=["星耀", "繁星", "astraeos"], codes=["xy", "fx"]),
]

# Wikily 资源组 key -> RESOURCE_CATALOG 规范资源 id（None/缺省表示非资源项，跳过）
RES_GROUP_MAP = {
    "Black Pearls": "black-pearl",
    "Metal": "metal",
    "Rich Metal": "metal-rich",
    "Crystal": "crystal",
    "Obsidian": "obsidian",
    "Oil": "oil",
    "Oil Vein": "oil-vein",
    "Silica Pearls": "silica",
    "Sulfur": "sulfur",
    "Gem Bio": "gem-blue",
    "Gem": "gem-green",
    "Gem Light": "gem-green",
    "Gem Element": "gem-red",
    "Silk": "silk",
    "Honey": "honey",
    "Cactus": "cactus-sap",
    "Cactus Sap": "cactus-sap",
    "Rare Flowers": "rare-flower",
    "Carrots": "rockarrot",
    "Citronal": "citronal",
    "Clay": "clay",
    "Raw Salt": "salt",
    "Polymer": "polymer",
    "Organic Polymer": "polymer",
    "Element Ore": "element-ore",
    "Gas Vein": "gas-vein",
    "Water Vein": "water-vein",
    "Mushrooms": "mushroom",
    "Rare Mushrooms": "mushroom",
    "Plant Species X": "plant-x",
    # 树脂/树脂树：统一归入树脂 red-sap，保证各地图问「树脂」都能查到采树脂点
    "Sap": "red-sap",
    "Sap Trees": "red-sap",
    "Fungal Wood": "fungal-wood",
    "Grass Alchemy Crystal": "alchemy-grass",
    "Glacier Alchemy Crystal": "alchemy-glacial",
    "Electric Alchemy Crystal": "alchemy-electric",
    "Volcano Alchemy Crystal": "alchemy-volcanic",
    "Volcanic Alchemy Crystal": "alchemy-volcanic",
    "Element Alchemy Crystal": "alchemy-element",
}

GRID_N = 56


class BrowserFetcher:
    """通过 CDP 在已打开 wikily.gg 标签页中执行 fetch（继承 Cookie / CF 通过状态）。"""

    def __init__(self, port: int):
        self.port = port
        self._msg_id = 0

    def _ws_url(self) -> str:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=10) as r:
            targets = json.loads(r.read())
        pages = [t for t in targets if t.get("type") == "page" and "wikily.gg" in t.get("url", "")]
        if not pages:
            raise RuntimeError(f"在端口 {self.port} 的浏览器里找不到 wikily.gg 标签页，请先打开一次 https://wikily.gg/ 并过验证")
        return pages[0]["webSocketDebuggerUrl"]

    async def eval_js(self, expr: str, timeout: int = 180):
        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(self._ws_url(), max_msg_size=512 * 1024 * 1024) as ws:
                self._msg_id += 1
                mid = self._msg_id
                await ws.send_json({
                    "id": mid, "method": "Runtime.evaluate",
                    "params": {"expression": expr, "awaitPromise": True, "returnByValue": True},
                })
                end = time.time() + timeout
                while time.time() < end:
                    msg = await asyncio.wait_for(ws.receive(), timeout=max(1, end - time.time()))
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        raise RuntimeError(f"CDP WebSocket 非文本消息: {msg.type}")
                    data = json.loads(msg.data)
                    if data.get("id") == mid:
                        res = data.get("result", {}).get("result", {})
                        if "value" not in res:
                            raise RuntimeError(f"JS 执行异常: {str(data)[:500]}")
                        return res["value"]
                raise TimeoutError("CDP evaluate timeout")

    async def fetch_texts(self, urls: list[str], conc: int = 20, cache_subdir: str = "api",
                          cache_only: bool = False) -> dict[str, str]:
        """并发拉一批 URL，返回 {url: text}；带本地磁盘缓存与失败重试。"""
        cdir = CACHE_DIR / cache_subdir
        cdir.mkdir(parents=True, exist_ok=True)
        out: dict[str, str] = {}
        todo: list[tuple[str, Path]] = []
        import hashlib
        for u in urls:
            h = hashlib.md5(u.encode("utf-8")).hexdigest()
            fp = cdir / f"{h}.txt"
            if fp.is_file() and fp.stat().st_size > 0:
                out[u] = fp.read_text(encoding="utf-8")
            elif not cache_only:
                todo.append((u, fp))
        for i in range(0, len(todo), conc):
            chunk = todo[i:i + conc]
            url_list = [u for u, _ in chunk]
            expr = f"""
(async () => {{
  const urls = {json.dumps(url_list, ensure_ascii=False)};
  const results = [];
  const part = urls;
  const got = await Promise.all(part.map(async u => {{
    for (let attempt = 0; attempt < 3; attempt++) {{
      try {{
        const r = await fetch(u, {{credentials: 'include', signal: AbortSignal.timeout(15000)}});
        if (r.status === 200) return {{u, text: await r.text()}};
        if (r.status === 404) return {{u, text: ''}};
      }} catch (e) {{}}
      await new Promise(r => setTimeout(r, 500 * (attempt + 1)));
    }}
    return {{u, text: null}};
  }}));
  results.push(...got);
  return JSON.stringify(results);
}})()
"""
            arr = None
            for attempt in range(4):
                try:
                    raw = await self.eval_js(expr, timeout=90)
                    arr = json.loads(raw)
                    break
                except Exception as exc:  # noqa: BLE001
                    print(f"  [warn] chunk {i} 第 {attempt+1} 次失败：{exc}，重新连接重试", flush=True)
                    await asyncio.sleep(3)
            if arr is None:
                raise RuntimeError(f"chunk {i} 多次重试仍失败")
            by_u = {x["u"]: x["text"] for x in arr}
            for u, fp in chunk:
                t = by_u.get(u)
                if t is not None:
                    fp.write_text(t, encoding="utf-8")
                    out[u] = t
            print(f"  fetched {min(i + len(chunk), len(todo))}/{len(todo)} urls (cache {len(urls) - len(todo)} cached)", flush=True)
        return out

    async def get_json(self, urls: list[str], conc: int = 20, cache_subdir: str = "api",
                       cache_only: bool = False) -> dict[str, dict]:
        texts = await self.fetch_texts(urls, conc=conc, cache_subdir=cache_subdir, cache_only=cache_only)
        out = {}
        for u, t in texts.items():
            if t:
                try:
                    out[u] = json.loads(t)
                except Exception as exc:  # noqa: BLE001
                    print(f"  [warn] JSON 解析失败 {u}: {exc}", flush=True)
        return out


def decode_rsc(html: str) -> str:
    out = []
    for m in re.finditer(r"self\.__next_f\.push\(\s*(\[.*?\])\s*\)", html, re.S):
        try:
            arr = json.loads(m.group(1))
            if isinstance(arr, list) and len(arr) > 1 and isinstance(arr[1], str):
                out.append(arr[1])
        except Exception:  # noqa: BLE001
            pass
    return "".join(out)


def fetch_tile(tpl: str, z: int, x: int, y: int) -> tuple[int, int, bytes | None]:
    import hashlib
    url = tpl.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
    tdir = CACHE_DIR / "tiles"
    tdir.mkdir(parents=True, exist_ok=True)
    fp = tdir / f"{hashlib.md5(url.encode('utf-8')).hexdigest()}.webp"
    if fp.is_file() and fp.stat().st_size > 100:
        return x, y, fp.read_bytes()
    for _ in range(3):
        p = subprocess.run(["curl", "-s", "-f", "--max-time", "30", "--retry", "2", "-A", UA, url],
                           capture_output=True)
        if p.returncode == 0 and len(p.stdout) > 100:
            try:
                Image.open(io.BytesIO(p.stdout)).verify()
                fp.write_bytes(p.stdout)
                return x, y, p.stdout
            except Exception:  # noqa: BLE001
                pass
    return x, y, None


def build_base_image(tpl: str, out_path: Path) -> None:
    """下载 z=-2 完整 8×8 瓦片（x=0..7, y=-8..-1，y=-8 为 lat=0 最顶行）拼成 2048×2048 正方形底图。"""
    tasks = [(-2, x, y) for x in range(0, 8) for y in range(-8, 0)]
    with ThreadPoolExecutor(max_workers=16) as ex:
        results = list(ex.map(lambda t: fetch_tile(tpl, *t), tasks))
    tiles = {(x, y): d for x, y, d in results if d}
    if not tiles:
        raise RuntimeError("没有下载到任何底图瓦片")
    minx, maxx, miny, maxy = 0, 7, -8, -1
    canvas = Image.new("RGB", (8 * 256, 8 * 256), (18, 22, 28))
    for (x, y), data in tiles.items():
        im = Image.open(io.BytesIO(data)).convert("RGB")
        canvas.paste(im, ((x - minx) * 256, (y - miny) * 256))
    # 正方形部分为 0..100 坐标区；若非标准 8×8 会打印警告便于人工检查
    canvas = canvas.resize((1400, 1400), Image.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=85, optimize=True, progressive=True)
    print(f"  base image: tiles={len(tiles)} bbox x[{minx}..{maxx}] y[{miny}..{maxy}] -> {canvas.size} "
          f"({out_path.stat().st_size // 1024} KB)", flush=True)


def compute_grid(rects: list[tuple[float, float, float, float, float]], n: int = GRID_N) -> list[list]:
    """rects: [(x1, y1, x2, y2, weight)] -> 稀疏 [[j, i, iv], ...]（j=行/y 索引，i=列/x 索引），iv 为 1..100000 整数。"""
    sc = [[0.0] * n for _ in range(n)]
    for x1, y1, x2, y2, f in rects:
        if f <= 0:
            continue
        x1, x2 = max(0.0, min(100.0, min(x1, x2))), max(0.0, min(100.0, max(x1, x2)))
        y1, y2 = max(0.0, min(100.0, min(y1, y2))), max(0.0, min(100.0, max(y1, y2)))
        if x2 <= x1 or y2 <= y1:
            continue
        gx1, gx2 = x1 / 100.0 * n, x2 / 100.0 * n
        gy1, gy2 = y1 / 100.0 * n, y2 / 100.0 * n
        for j in range(max(0, int(math.floor(gy1))), min(n, int(math.ceil(gy2)))):
            oy = max(0.0, min(gy2, j + 1) - max(gy1, j))
            if oy <= 0:
                continue
            row = sc[j]
            for i in range(max(0, int(math.floor(gx1))), min(n, int(math.ceil(gx2)))):
                ox = max(0.0, min(gx2, i + 1) - max(gx1, i))
                if ox > 0:
                    row[i] += f * ox * oy
    pos = [v for row in sc for v in row if v > 0]
    if not pos:
        return []
    mx = max(pos)
    cells = []
    for j in range(n):
        for i in range(n):
            v = sc[j][i]
            if v > 0:
                cells.append([j, i, max(1, int(round(v / mx * 100000)))])
    return cells


def build_slug_table(dn: DinosaurNames) -> dict[str, str]:
    """slug（如 spino / managarmr / carcharodontosaurus）-> 规范英文键（如 Spino / Managarmr）。"""
    cand: dict[str, list[tuple[int, int, str]]] = {}
    for en in dn.canonical.values():
        slug = re.sub(r"[^a-z0-9]+", "-", en.lower()).strip("-")
        is_var = 1 if re.match(r"^(x-|r-|alpha|aberrant|corrupted|tek|skeletal|boss|mega|tiny)", slug) else 0
        cand.setdefault(slug, []).append((is_var, len(en), en))
    out = {}
    for slug, arr in cand.items():
        arr.sort()
        out[slug] = arr[0][2]
    # 常用同义英文名补充
    out.setdefault("spinosaurus", "Spino")
    out.setdefault("spino", "Spino")
    return out


_EXTRA_PREFIX_ZH = (
    ("Corrupted ", "腐化"), ("Alpha ", "精英"), ("Aberrant ", "畸变"), ("Bloated ", "肿胀"),
    ("Hulking ", "巨躯"), ("Revenant ", "亡魂"), ("Skeletal ", "骨架"), ("Tek ", "泰克"),
    ("Surface ", "地表"), ("Enraged ", "狂暴"), ("Juvenile ", "幼年"), ("Baby ", "幼崽"),
)
_EXTRA_EXACT_ZH = {
    "Light Bug": "光虫",
    "Thanatos": "塔纳托斯",
    "Surface Reaper King": "地表死神国王",
    "Reaper King": "死神国王",
    "Reaper Queen": "死神女王",
    "Corrupted Wyvern": "腐化飞龙",
    "Revenant": "亡魂",
    "Alpha Hulking Revenant": "精英巨躯亡魂",
    "Hulking Revenant": "巨躯亡魂",
    "Bloated Revenant": "肿胀亡魂",
    "Thrall Gunslinger": "奴仆枪手",
    "Thrall Marauder": "奴仆劫掠者",
    "Thrall Warden": "奴仆守卫",
    "Stone Juggernaut": "巨石魔像",
    "Stone Sentinel": "石像哨兵",
    "Cave Minotaur": "洞穴米诺陶",
    "Pirate Fleet Admiral Trireme": "海盗舰队提督旗舰",
    "Pirate Trireme": "海盗三桨战舰",
    "Rhyniognatha Drone": "莱尼颚虫工虫",
    "ScorpionKing": "蝎子王",
    "Skeleton Piercer": "骷髅穿刺者",
    "Skeleton Snarer": "骷髅陷阱手",
    "Skeleton Warden": "骷髅守卫",
}


def extra_zh_name(label: str) -> str:
    """把词库里没有的新变体英文名（如 Corrupted Giganotosaurus / Alpha Hulking Revenant）翻成中文。"""
    if label in _EXTRA_EXACT_ZH:
        return _EXTRA_EXACT_ZH[label]
    rest = label.strip()
    prefixes: list[str] = []
    changed = True
    while changed:
        changed = False
        for en_p, zh_p in _EXTRA_PREFIX_ZH:
            if rest.startswith(en_p) and len(rest) > len(en_p):
                prefixes.append(zh_p)
                rest = rest[len(en_p):]
                changed = True
                break
    base_zh = None
    # 惰性加载共享的 DinosaurNames 实例做基础龙名查询
    dn = getattr(extra_zh_name, "_dn", None)
    if dn is None:
        dn = DinosaurNames(BRIDGE_DIR / "dinosaur_names.json")
        extra_zh_name._dn = dn
    base_zh = dn.by_en.get(rest.lower())
    if not base_zh:
        wk = globals().get("_WIKILY_ZH_CACHE")
        if wk is None:
            wk_path = Path(__file__).resolve().parent / "wikily_dino_zh.json"
            wk = json.loads(wk_path.read_text(encoding="utf-8")) if wk_path.is_file() else {}
            globals()["_WIKILY_ZH_CACHE"] = wk
        slug = re.sub(r"[^a-z0-9]+", "-", rest.lower()).strip("-")
        base_zh = wk.get(slug)
    if base_zh:
        return "".join(prefixes) + base_zh
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cdp-port", type=int, default=19223)
    ap.add_argument("--conc", type=int, default=20)
    ap.add_argument("--maps", default="")
    ap.add_argument("--rebuild-maps", default="", help="强制重新下载指定地图数据（默认增量用缓存）")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for sub in ("resources", "spawns", "base"):
        (OUT_DIR / sub).mkdir(parents=True, exist_ok=True)

    fetcher = BrowserFetcher(args.cdp_port)
    dn = DinosaurNames(BRIDGE_DIR / "dinosaur_names.json")
    slug_to_canon = build_slug_table(dn)
    wikily_zh = json.loads((Path(__file__).resolve().parent / "wikily_dino_zh.json").read_text(encoding="utf-8")) \
        if (Path(__file__).resolve().parent / "wikily_dino_zh.json").is_file() else {}

    # 1) 拉取 10 张地图页面配置（mapId / 瓦片模板 / payloadUrl / 资源与生物分组）
    cfg_cache = CACHE_DIR / "map_configs.json"
    cfgs = None
    if cfg_cache.is_file():
        cfgs = json.loads(cfg_cache.read_text(encoding="utf-8"))
        if [c["id"] for c in cfgs] != [m["id"] for m in MAP_DEFS]:
            cfgs = None
    if cfgs is None:
        page_urls = [f"https://wikily.gg/zh-cn/ark-survival-ascended/maps/{m['page']}" for m in MAP_DEFS]
        pages = asyncio.run(fetcher.fetch_texts(page_urls, conc=5, cache_subdir="pages"))
        cfgs = []
        for m in MAP_DEFS:
            html = pages[f"https://wikily.gg/zh-cn/ark-survival-ascended/maps/{m['page']}"]
            rsc = decode_rsc(html)
            tile_tpl = None
            map_id = None
            for mm in re.finditer(r'"maps":\[', rsc):
                try:
                    arr, _ = json.JSONDecoder().raw_decode(rsc[mm.end() - 1:])
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(arr, list) and arr and isinstance(arr[0], dict) and "tileUrlTemplate" in arr[0]:
                    tile_tpl = arr[0]["tileUrlTemplate"]
                    map_id = arr[0].get("mapId")
                    break
            pm = re.search(r'"payloadUrl":"([^"]+)"', rsc)
            if not (tile_tpl and map_id and pm):
                raise RuntimeError(f"{m['id']} 页面未找到地图配置")
            payload_url = "https://wikily.gg" + pm.group(1)
            cfgs.append({"id": m["id"], "key": m["key"], "tileUrlTemplate": tile_tpl,
                         "mapId": map_id, "payloadUrl": payload_url})
        cfg_cache.parent.mkdir(parents=True, exist_ok=True)
        cfg_cache.write_text(json.dumps(cfgs, ensure_ascii=False, indent=1), encoding="utf-8")

    only = {s.strip() for s in args.maps.split(",") if s.strip()}
    old_idx_path = OUT_DIR / "maps.json"
    old_maps = {}
    if old_idx_path.is_file():
        old_maps = {m["id"]: m for m in json.loads(old_idx_path.read_text(encoding="utf-8")).get("maps", [])}

    # 2) 拉取所有 map 的 tabbed-payload（拿资源分组 key -> 中文 label、生物分组列表）
    payload_urls = [c["payloadUrl"] for c in cfgs]
    payloads = asyncio.run(fetcher.get_json(payload_urls, conc=4, cache_subdir="payloads"))

    # 3) 汇总全部需要下载的资源 items / 生物 items URL 并并发抓取
    res_jobs: dict[str, list[tuple[str, str]]] = {}
    sp_jobs: dict[str, list[tuple[str, str, str]]] = {}
    res_urls, sp_urls = [], []
    for cfg in cfgs:
        mid = cfg["id"]
        if only and mid not in only:
            continue
        m0 = (payloads.get(cfg["payloadUrl"]) or {}).get("maps", [{}])[0]
        base_api = f"https://wikily.gg/api/ext/tiled-maps/maps/{cfg['mapId']}/layers"
        rlist = []
        for g in m0.get("groups", {}).get("resource", []):
            gk = str(g.get("key") or "")
            rid = RES_GROUP_MAP.get(gk)
            if not rid:
                continue
            u = f"{base_api}/resource/items?group={urllib.parse.quote(gk)}&wiki=ark-survival-ascended"
            rlist.append((u, rid))
            res_urls.append(u)
        res_jobs[mid] = rlist
        slist = []
        for g in m0.get("groups", {}).get("creature", []):
            gk = str(g.get("key") or "")
            gl = str(g.get("label") or gk)
            u = f"{base_api}/creature/items?group={urllib.parse.quote(gk)}&wiki=ark-survival-ascended"
            slist.append((u, gk, gl))
            sp_urls.append(u)
        sp_jobs[mid] = slist

    print(f"开始并发拉取资源图层 {len(res_urls)} 个请求...", flush=True)
    res_data = asyncio.run(fetcher.get_json(res_urls, conc=args.conc, cache_subdir="res_items"))
    print(f"开始并发拉取生物图层 {len(sp_urls)} 个请求...", flush=True)
    sp_data = asyncio.run(fetcher.get_json(sp_urls, conc=args.conc, cache_subdir="sp_items", cache_only=True))

    # 3.1) 补齐因 items 接口限流(429)缺失的生物分组：改用 /api/ext/ark/spawn-zones?map=...&creature=...
    #      （同一 Wikily 数据源的精确刷怪矩形，lonMin/latMin/lonMax/latMax + chance，不同限流桶）
    sz_urls: list[str] = []
    sz_jobs: dict[str, tuple[str, str, str]] = {}  # sz_url -> (items_url, gk, map_key)
    for cfg in cfgs:
        mid = cfg["id"]
        if only and mid not in only:
            continue
        map_key = next((m["key"] for m in MAP_DEFS if m["id"] == mid), mid)
        for u, gk, gl in sp_jobs.get(mid, []):
            groups = (sp_data.get(u) or {}).get("groups")
            arr = (groups or {}).get(gk) if isinstance(groups, dict) else None
            if arr is None:
                arr = next(iter(groups.values()), None) if isinstance(groups, dict) and groups else None
            if not arr:
                su = (f"https://wikily.gg/api/ext/ark/spawn-zones?map={urllib.parse.quote(map_key)}"
                      f"&creature={urllib.parse.quote(gk)}&wiki=ark-survival-ascended")
                sz_urls.append(su)
                sz_jobs[su] = (u, gk, mid)
    if sz_urls:
        print(f"items 缺失 {len(sz_urls)} 个生物分组，改走 spawn-zones 补齐（并发 4）...", flush=True)
        sz_data = asyncio.run(fetcher.get_json(sz_urls, conc=4, cache_subdir="sz_items"))
        filled = 0
        for su, (iu, gk, mid) in sz_jobs.items():
            zones = (sz_data.get(su) or {}).get("zones")
            if not isinstance(zones, list):
                print(f"  [warn] spawn-zones 也未取到 {mid}/{gk}", flush=True)
                continue
            conv = []
            for z in zones:
                try:
                    conv.append({
                        "x": float(z["lonMin"]), "y": float(z["latMin"]),
                        "x2": float(z["lonMax"]), "y2": float(z["latMax"]),
                        "c": float(z.get("chance") or z.get("weight") or 0.0),
                        "m": str(z.get("creature") or gk),
                    })
                except (KeyError, TypeError, ValueError):
                    continue
            sp_data[iu] = {"groups": {gk: conv}}
            filled += 1
        print(f"spawn-zones 成功补齐 {filled}/{len(sz_urls)} 个分组", flush=True)

    def extract_list(d: dict | None, gkey: str) -> list:
        if not isinstance(d, dict):
            return []
        groups = d.get("groups")
        if isinstance(groups, dict):
            arr = groups.get(gkey)
            if isinstance(arr, list):
                return arr
            for v in groups.values():
                if isinstance(v, list):
                    return v
        for k in ("points", "items", "zones"):
            if isinstance(d.get(k), list):
                return d[k]
        return []

    results = []
    for m, cfg in zip(MAP_DEFS, cfgs):
        mid = m["id"]
        if only and mid not in only:
            if mid in old_maps:
                results.append(old_maps[mid])
            continue
        print(f"[build] {mid} ({m['name']}) ...", flush=True)
        # ---- 底图 ----
        build_base_image(cfg["tileUrlTemplate"], OUT_DIR / "base" / f"{mid}.jpg")

        # ---- 资源点位 ----
        pts_by_res: dict[str, dict[tuple[float, float], int]] = {}
        for u, rid in res_jobs.get(mid, []):
            # 找到该组原始 key 以提取数组
            arr = []
            d = res_data.get(u)
            if isinstance(d, dict) and isinstance(d.get("groups"), dict):
                for v in d["groups"].values():
                    if isinstance(v, list):
                        arr = v
                        break
            bucket = pts_by_res.setdefault(rid, {})
            for p in arr:
                try:
                    x = float(p["x"])
                    y = float(p["y"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not (0 <= x <= 100 and 0 <= y <= 100):
                    continue
                try:
                    n = int(p.get("s") or 1)
                except Exception:  # noqa: BLE001
                    n = 1
                n = max(0, n)
                key = (round(x, 2), round(y, 2))
                if key not in bucket or n > bucket[key]:
                    bucket[key] = n
        clean_res = {}
        for rid, dmap in sorted(pts_by_res.items()):
            if dmap:
                clean_res[rid] = [[x, y, n] for (x, y), n in sorted(dmap.items())]
        (OUT_DIR / "resources" / f"{mid}.json").write_text(
            json.dumps({"groups": clean_res}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        # ---- 刷龙：先按规范物种合并矩形，再预计算网格 ----
        sp_rects: dict[str, dict] = {}
        unmatched_labels = {}
        for u, gk, gl in sp_jobs.get(mid, []):
            arr = extract_list(sp_data.get(u), gk)
            if not arr:
                continue
            sample_m = str(arr[0].get("m") or arr[0].get("n") or gl)
            canon_en = None
            zh_dn = None
            # 优先 slug 命中非变体规范名（保证 Spino/Managarmr/Giganotosaurus 等别名精确对上）
            slug_hit = slug_to_canon.get(gk.lower())
            if slug_hit:
                canon_en = slug_hit
            got = dn._lookup(sample_m) or dn._lookup(gl)
            if canon_en is None and got:
                canon_en = got[0]
                zh_dn = got[1]
            elif got and got[0] == canon_en:
                zh_dn = got[1]
            if canon_en is None:
                canon_en = sample_m.strip() or gk
            # 中文显示名
            zh_wk = wikily_zh.get(gk.lower())
            zh = zh_dn or (dn.by_en.get(canon_en.lower())) or zh_wk or canon_en
            # 变体前缀的中文补齐（dn.by_en 已处理多数；兜底用 slug 中文名）
            if zh == canon_en and zh_wk:
                zh = zh_wk
            # 前缀变体 slug 的 zh：如果 cn 名没体现前缀，尝试用 dn 的解析结果
            if got and got[1] and got[0] == canon_en:
                zh = got[1]
            # 已存在同 canon_en 时保留中文非英文优先
            entry = sp_rects.setdefault(canon_en, {"zh": zh, "rects": []})
            if entry["zh"] == canon_en and zh != canon_en:
                entry["zh"] = zh
            for r in arr:
                try:
                    x1 = float(r.get("x", r.get("lonMin")))
                    y1 = float(r.get("y", r.get("latMin")))
                    if "x2" in r and "y2" in r:
                        x2, y2 = float(r["x2"]), float(r["y2"])
                    else:
                        x2 = float(r["lonMax"])
                        y2 = float(r["latMax"])
                    c = float(r.get("c", r.get("chance", 1.0)) or 0.0)
                except (TypeError, ValueError, KeyError):
                    continue
                entry["rects"].append((x1, y1, x2, y2, c))
            if canon_en not in (sample_m,) and sample_m:
                unmatched_labels[sample_m] = canon_en

        species_out = {}
        untranslated = []
        label_override = {"Acrocanthosaurus": "高棘龙", "Spino": "脊背龙"}
        for canon_en, entry in sorted(sp_rects.items()):
            cells = compute_grid(entry["rects"], GRID_N)
            if not cells:
                continue
            zh = label_override.get(canon_en) or entry["zh"] or canon_en
            if zh == canon_en:
                zh = extra_zh_name(canon_en) or zh
            if zh == canon_en and re.search(r"[A-Za-z]", canon_en):
                untranslated.append(canon_en)
            wsum = sum(r[4] for r in entry["rects"])
            species_out[canon_en] = {"zh": zh, "w": round(wsum, 4), "cells": cells}
        (OUT_DIR / "spawns" / f"{mid}.json").write_text(
            json.dumps({"grid": GRID_N, "species": species_out}, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8")

        res_stats = {cid: [len(v), sum(p[2] for p in v), sum(1 for p in v if p[2] > 0)]
                     for cid, v in sorted(clean_res.items(), key=lambda kv: -len(kv[1]))}
        sp_size_kb = (OUT_DIR / "spawns" / f"{mid}.json").stat().st_size // 1024
        print(f"  -> 资源 {len(res_stats)} 种 / {sum(s[0] for s in res_stats.values())} 点；"
              f"龙 {len(species_out)} 种，spawns JSON {sp_size_kb} KB；未翻译名 {len(untranslated)}: {untranslated[:8]}", flush=True)
        results.append({
            "id": mid, "name": m["name"], "en": m["en"], "aliases": m["aliases"],
            "codes": m["codes"], "base": f"base/{mid}.jpg",
            "resources": res_stats, "spawn_groups": 0, "spawn_species": len(species_out),
            "source_res": f"Wikily resources API (map={m['key']})",
            "source_spawn": f"Wikily creature layers API (map={m['key']})",
        })

    # 按 MAP_DEFS 顺序排序（增量构建时也保持完整顺序）
    results.sort(key=lambda x: [mm["id"] for mm in MAP_DEFS].index(x["id"]) if x["id"] in [mm["id"] for mm in MAP_DEFS] else 99)
    index = {
        "version": 2,
        "source": "Wikily ARK: Survival Ascended Wiki (https://wikily.gg/zh-cn/ark-survival-ascended)",
        "base_size": 1400,
        "maps": results,
    }
    old_idx_path.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    for sub in ("base", "resources", "spawns"):
        ext = ".jpg" if sub == "base" else ".json"
        stale = OUT_DIR / sub / f"lost-island{ext}"
        if stale.exists():
            stale.unlink()
    total_bytes = sum(p.stat().st_size for p in OUT_DIR.rglob("*") if p.is_file())
    print(f"[done] {len(results)} 张地图，mapdata 共 {total_bytes / 1048576:.2f} MB -> {OUT_DIR}", flush=True)


if __name__ == "__main__":
    main()
