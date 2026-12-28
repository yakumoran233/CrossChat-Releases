# -*- coding: utf-8 -*-
"""资源分布图 / 刷龙密度图（单文件机器人内置功能，运行时不联网）。

- 数据：bridge/mapdata/（由 tools/mapdata/build_wikily_mapdata.py 从 Wikily 构建）
  · 资源点位：Wikily 真实坐标（x=lon 左到右 %，y=lat 上到下 %）+ 节点数
  · 刷龙分布：Wikily 精确刷新矩形（chance 权重）预计算的 56×56 密度网格 → 红(多)/橙(中)/绿(少)
- 出图：Pillow 合成（1080×1080 JPEG），结果缓存到 BASE_DIR/map_cache/
- 指令：/分布、/刷龙、/地图（由 bot.py 调用 respond() 解析）
"""
from __future__ import annotations

import difflib
import hashlib
import io
import json
import math
import re
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:  # Pillow 只在真正出图时用到；缺失时给出明确提示而不是让机器人起不来
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
    PIL_ERROR = ""
except Exception as _exc:  # noqa: BLE001
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore
    PIL_AVAILABLE = False
    PIL_ERROR = str(_exc)

SIZE = 1080
SS = 2
W = SIZE * SS
JPEG_QUALITY = 80
MAX_CACHE_LIST = 60
MAX_SEND_LOG = 40

FONT_BOLD_CANDIDATES = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyhbd.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
)

SPAWN_GRID = 56
SPAWN_COLORS = {
    "high": (255, 55, 28, 232),   # 红：刷新最多
    "mid": (255, 148, 36, 226),   # 橙：中等
    "low": (72, 198, 86, 214),    # 绿：少量刷新
}

ATTRIBUTION = "数据：Wikily"
ATTRIBUTION_POI = "数据：官方 ARK Wiki"
ATTRIBUTION_MIXED = "坐标：Wikily · 名单：ARK Wiki"

# 图片/文案格式版本：改了标题、说明或地图清单时 +1，老缓存自动作废重画
CACHE_FORMAT = 4

# ---------------------------------------------------------------------------
#  资源目录：规范资源 id -> 中文名 / 英文名 / 显示颜色 / 别名
#  颜色取自 ARK Wiki DataMaps 分组配色；{zh}、{en} 会自动作为别名参与匹配
# ---------------------------------------------------------------------------
RESOURCE_CATALOG: "OrderedDict[str, Dict[str, Any]]" = OrderedDict([
    ("polymer", {"name": "聚合物", "en": "Organic Polymer", "color": "#76a38f",
                 "aliases": ["有机聚合物", "聚合物矿", "黑珍珠聚合物"]}),
    ("black-pearl", {"name": "黑珍珠", "en": "Black Pearl", "color": "#223459",
                     "aliases": ["黑珍珠矿", "黑珠"]}),
    ("metal", {"name": "金属矿", "en": "Metal", "color": "#6e7a7d",
               "aliases": ["金属", "铁矿", "铁"]}),
    ("metal-rich", {"name": "富金属矿", "en": "Metal (Rich Deposit)", "color": "#b8ac30",
                    "aliases": ["富金属", "富矿", "富金属矿床"]}),
    ("crystal", {"name": "水晶", "en": "Crystal", "color": "#80d1cc",
                 "aliases": ["水晶矿"]}),
    ("obsidian", {"name": "黑曜石", "en": "Obsidian", "color": "#741e94",
                  "aliases": ["黑曜"]}),
    ("oil", {"name": "石油", "en": "Oil", "color": "#4e4854",
             "aliases": ["油矿", "石油矿", "石油岩"]}),
    ("oil-vein", {"name": "油井", "en": "Oil Vein", "color": "#4e4854",
                  "aliases": ["石油井", "油脉"]}),
    ("silica", {"name": "硅珍珠", "en": "Silica Pearls", "color": "#c5c9c9",
                "aliases": ["含硅珍珠", "白珍珠", "珍珠", "硅石", "珍珠硅"]}),
    ("sulfur", {"name": "硫磺", "en": "Sulfur", "color": "#dba47f",
                "aliases": ["硫"]}),
    ("gem-blue", {"name": "蓝宝石", "en": "Blue Gem", "color": "#3a6bff",
                  "aliases": ["蓝晶", "蓝宝石矿"]}),
    ("gem-green", {"name": "绿宝石", "en": "Green Gem", "color": "#29994b",
                   "aliases": ["绿晶", "绿宝石矿"]}),
    ("gem-red", {"name": "红宝石", "en": "Red Gem", "color": "#d02a2a",
                 "aliases": ["红晶", "红宝石矿"]}),
    ("silk", {"name": "丝绸", "en": "Silk", "color": "#d7c7d9",
              "aliases": ["蚕丝", "蛛丝"]}),
    ("honey", {"name": "蜂蜜", "en": "Honey", "color": "#c48a2a",
               "aliases": ["蜂窝", "蜂蜜岩"]}),
    ("cactus-sap", {"name": "仙人掌汁", "en": "Cactus Sap", "color": "#35824e",
                    "aliases": ["仙人掌"]}),
    ("rare-flower", {"name": "稀有花", "en": "Rare Flower", "color": "#72dadb",
                     "aliases": ["稀有花朵"]}),
    ("rockarrot", {"name": "岩胡萝卜", "en": "Rockarrot", "color": "#c07a1e",
                   "aliases": ["胡萝卜"]}),
    ("savoroot", {"name": "调味根", "en": "Savoroot", "color": "#b0a97f",
                  "aliases": ["香根", "甜根"]}),
    ("longrass", {"name": "长草", "en": "Longrass", "color": "#9cab3e",
                  "aliases": ["长叶草"]}),
    ("citronal", {"name": "柠檬", "en": "Citronal", "color": "#cacf3e",
                  "aliases": ["柠檬果"]}),
    ("clay", {"name": "黏土", "en": "Clay", "color": "#a88f32",
              "aliases": ["粘土"]}),
    ("salt", {"name": "盐", "en": "Salt", "color": "#cfc8be",
              "aliases": ["盐矿", "生盐"]}),
    ("keratin", {"name": "角质", "en": "Keratin", "color": "#d8c9a3",
                 "aliases": ["角质骨", "角质矿", "角质素"]}),
    ("element-ore", {"name": "元素矿石", "en": "Element Ore", "color": "#9d4bb8",
                     "aliases": ["元素矿"]}),
    ("element-dust", {"name": "元素粉尘", "en": "Element Dust", "color": "#3aa6c9",
                      "aliases": ["元素尘", "元素粉尘矿"]}),
    ("element-shard", {"name": "元素碎片", "en": "Element Shard", "color": "#4485ad",
                       "aliases": ["元素碎", "元素碎片矿"]}),
    ("charge-node", {"name": "电荷节点", "en": "Charge Node", "color": "#f2c200",
                     "aliases": ["电荷", "充电节点", "电荷矿"]}),
    ("gas", {"name": "凝结气岩", "en": "Congealed Gas Rock", "color": "#bf32a3",
             "aliases": ["凝结天然气岩", "气岩"]}),
    ("gas-vein", {"name": "毒气矿脉", "en": "Gas Vein", "color": "#bf32a3",
                  "aliases": ["毒气", "天然气矿脉", "气矿脉", "气矿"]}),
    ("water-vein", {"name": "水矿脉", "en": "Water Vein", "color": "#3f9dff",
                    "aliases": ["水脉", "水源", "水井", "泉眼"]}),
    ("mushroom", {"name": "蘑菇", "en": "Mushroom", "color": "#a832a0",
                  "aliases": ["稀有蘑菇"]}),
    ("plant-x", {"name": "植物X", "en": "Plant Species X", "color": "#800080",
                 "aliases": ["物种X植物", "X植物", "食人花"]}),
    ("plant-y", {"name": "植物Y", "en": "Plant Species Y", "color": "#c9b03a",
                 "aliases": ["物种Y植物", "Y植物"]}),
    ("plant-r", {"name": "植物R", "en": "Plant Species R", "color": "#c0392b",
                 "aliases": ["物种R植物", "R植物"]}),
    ("ambergris", {"name": "龙涎香", "en": "Ambergris", "color": "#fcba03",
                   "aliases": ["龙涎"]}),
    ("nameless-venom", {"name": "无名怪毒液", "en": "Nameless Venom", "color": "#2ac225",
                        "aliases": ["无名毒液", "无名怪毒"]}),
    ("alchemy-grass", {"name": "草之炼金水晶", "en": "Grass Alchemy Crystal", "color": "#2EAD3A",
                       "aliases": ["草炼金水晶", "草元素水晶"]}),
    ("alchemy-glacial", {"name": "冰之炼金水晶", "en": "Glacial Alchemy Crystal", "color": "#7fc4f0",
                         "aliases": ["冰炼金水晶", "冰元素水晶"]}),
    ("alchemy-electric", {"name": "电之炼金水晶", "en": "Electric Alchemy Crystal", "color": "#FFD400",
                          "aliases": ["电炼金水晶", "电元素水晶"]}),
    ("alchemy-volcanic", {"name": "火山之炼金水晶", "en": "Volcanic Alchemy Crystal", "color": "#FF5A1F",
                          "aliases": ["火山炼金水晶", "火之炼金水晶", "火炼金水晶"]}),
    ("alchemy-element", {"name": "元素炼金水晶", "en": "Element Alchemy Crystal", "color": "#00E5FF",
                         "aliases": ["元素水晶", "炼金水晶"]}),
    ("red-sap", {"name": "树脂", "en": "Red Sap", "color": "#c0392b",
                 "aliases": ["红树液", "红树脂", "红浆", "红色结晶树液", "结晶树液", "树脂树", "树液"]}),
    ("blue-sap", {"name": "蓝树液", "en": "Blue Sap", "color": "#3a6bff",
                  "aliases": ["蓝树脂", "蓝浆", "蓝色结晶树液"]}),
    ("fungal-wood", {"name": "真菌木", "en": "Fungal Wood", "color": "#d8d2a8",
                     "aliases": ["菌木", "真菌木材"]}),
    # ---- 特殊点位（POI）：数据在 mapdata/pois.json，走专属提示与渲染 ----
    # 注意放在末尾：「矿脉」只抢宽泛叫法，精确词「气矿脉 / 水矿脉 / 毒气矿脉」仍优先命中各自普通矿脉
    ("watchtower", {"name": "瞭望台", "en": "Watchtower", "color": "#29b6f6",
                    "aliases": ["瞭望塔"]}),
    ("element-vein", {"name": "元素矿脉", "en": "Element Vein", "color": "#ab47bc",
                      "aliases": ["矿脉"]}),
    ("orbital-drop", {"name": "轨道空投", "en": "Orbital Supply Drop", "color": "#ffa726",
                      "aliases": ["空投"]}),
    ("artifact", {"name": "神器", "en": "Artifact", "color": "#ef5350",
                  "aliases": ["上古神器"]}),
])

# 特殊点位 id 集合（不进 _res 普通资源字典）
POI_RIDS = ("watchtower", "element-vein", "orbital-drop", "artifact")
# 瞭望台简称 -> 官方分组 key（顺序即龙国全部瞭望台图例顺序）
WATCH_GROUP_ALIASES = [
    ("volcano", ("火山",)),
    ("forest", ("森林", "巨木林", "巨木")),
    ("glacier", ("雪山", "冰川", "冰原")),
    ("electric", ("雷电岛", "雷电", "电岛")),
    ("elemental", ("元素岛",)),
]
WATCH_LEGEND_SHORT = {
    "volcano": "火山",
    "forest": "森林",
    "glacier": "雪山/冰川",
    "electric": "雷电岛",
    "elemental": "元素岛",
}

# 玩家常用叫法 / 数据里译名不同的补充：中文别名 -> 数据里的英文名
SPECIES_ALIASES = {
    # 高棘龙 = Acrocanthosaurus（≠ 脊背龙/棘背龙）
    "高棘龙": "Acrocanthosaurus",
    "高棘": "Acrocanthosaurus",
    "高棘背龙": "Acrocanthosaurus",
    # 脊背龙（数据里英文名 Spino，旧表译名棘背龙）= Spinosaurus，与上面的高棘龙是两种龙
    "脊背龙": "Spino",
    "脊背": "Spino",
    "棘背龙": "Spino",
    "棘背": "Spino",
    # 南方巨兽龙俗称：南巨 / 南方
    "南巨": "Giganotosaurus",
    "南方": "Giganotosaurus",
    "南方巨兽": "Giganotosaurus",
    # 玛纳迦尔姆（Wikily 译名玛纳加尔姆）俗称：马纳 / 玛娜 / 玛纳 / 跳跳
    "玛纳迦尔姆": "Managarmr",
    "玛纳加尔姆": "Managarmr",
    "马纳加尔姆": "Managarmr",
    "玛娜加尔姆": "Managarmr",
    "马纳": "Managarmr",
    "玛娜": "Managarmr",
    "玛纳": "Managarmr",
    "跳跳": "Managarmr",
    # 迷影龙（词库译名谜影龙，Enigmasaur）俗称：迷龙 / 变色龙
    "迷影龙": "Enigmasaur",
    "谜影龙": "Enigmasaur",
    "迷龙": "Enigmasaur",
    "变色龙": "Enigmasaur",
    # 三相狱犬（Cerberax）俗称：三头犬 / 三头狗
    "三头犬": "Cerberax",
    "三头狗": "Cerberax",
    # 棘弹龙（Zuffin）俗称：鸡蛋龙
    "鸡蛋龙": "Zuffin",
}
# 地图上显示时优先使用的名字（对齐游戏内叫法）
SPECIES_LABEL_OVERRIDE: Dict[str, str] = {
    "Acrocanthosaurus": "高棘龙",
    "Spino": "脊背龙",
    "Managarmr": "玛纳迦尔姆",
}

CMD_KIND = {
    "分布": "dist", "资源": "dist", "资源图": "dist", "资源分布": "dist", "分布图": "dist",
    "地图": "maps",
}
RE_CMD = re.compile(
    r"^\s*[/／!！]?\s*(资源分布|资源图|分布图|分布|资源|地图)(.*)$",
    re.S,
)
_PUNCT_RE = re.compile(r"[\s\-_·•、,，。.!！?？:：;；/\\|()（）\[\]【】\"'“”‘’~`]+")
# 刷龙查询时为了匹配而剥离的变体前缀（只是匹配用，显示仍用原物种名）
_MATCH_PREFIXES = (
    "alpha ", "aberrant ", "corrupted ", "revenant ", "surface ", "juvenile ", "baby ",
    "tek ", "skeletal ", "polar ", "x-", "r-", "m-", "ice ", "fire ", "lightning ", "poison ",
    "enraged ", "diseased ",
)
# 已知的"标准"资源定义之外、被 mapdata 合并进来的别名（无需处理，仅用于说明）

PIL_OK = PIL_AVAILABLE


def compact_text(text: Any) -> str:
    """指令匹配用的紧凑文本：小写、去空格标点。"""
    return _PUNCT_RE.sub("", str(text or "").lower())


def _hex_rgb(value: str) -> Tuple[int, int, int]:
    h = str(value or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except Exception:  # noqa: BLE001
        return 255, 255, 255


def _luminance(rgb: Tuple[int, int, int]) -> float:
    r, g, b = (v / 255.0 for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class ArkMaps:
    """地图目录 + 出图 + 指令解析。所有方法线程安全（渲染在锁内串行）。"""

    def __init__(self, data_dir: Path, cache_dir: Path,
                 dino_names: Any = None, logger: Optional[Callable[[str], None]] = None):
        self.data_dir = Path(data_dir)
        self.cache_dir = Path(cache_dir)
        self.dino_names = dino_names
        self._logger = logger
        self.error = ""
        self.maps: List[Dict[str, Any]] = []
        self._by_id: Dict[str, Dict[str, Any]] = {}
        self._res: Dict[str, Dict[str, List[List[float]]]] = {}
        self._pois: Dict[str, Dict[str, Any]] = {}
        self._spawn: Dict[str, List[Dict[str, Any]]] = {}
        self._species_cache: Dict[str, List[Dict[str, Any]]] = {}
        self._cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._base_lru: "OrderedDict[str, Any]" = OrderedDict()
        self.logs: deque = deque(maxlen=MAX_SEND_LOG)
        self._lock = threading.RLock()
        self._render_lock = threading.Lock()
        self._font_cache: Dict[int, Any] = {}
        self._res_keys: Dict[str, List[str]] = {}
        for rid, info in RESOURCE_CATALOG.items():
            keys = [info["name"], info["en"], rid] + list(info.get("aliases") or [])
            self._res_keys[rid] = sorted({compact_text(k) for k in keys if compact_text(k)}, key=len, reverse=True)
        self._load()

    # ------------------------------------------------------------------ load
    def _log(self, msg: str) -> None:
        if self._logger:
            try:
                self._logger(msg)
            except Exception:  # noqa: BLE001
                pass

    def _load(self) -> None:
        idx_file = self.data_dir / "maps.json"
        if not idx_file.is_file():
            self.error = "地图数据包尚未部署（可在面板「资源分布 / 龙刷新密度图」点「一键下载部署地图数据包」）"
            return
        try:
            idx = json.loads(idx_file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = f"地图数据读取失败：{exc}"
            return
        # 特殊点位（瞭望台 / 元素矿脉 / 轨道空投 / 神器）：独立文件，可选存在
        pois_maps: Dict[str, Any] = {}
        poi_file = self.data_dir / "pois.json"
        if poi_file.is_file():
            try:
                pois_maps = (json.loads(poi_file.read_text(encoding="utf-8")) or {}).get("maps") or {}
            except Exception as exc:  # noqa: BLE001
                self._log(f"读取特殊点位 pois.json 失败：{exc}")
        for raw in idx.get("maps") or []:
            mid = str(raw.get("id") or "")
            if not mid:
                continue
            entry = dict(raw)
            aliases = [entry.get("name"), entry.get("en")] + list(entry.get("aliases") or [])
            keys = sorted({compact_text(a) for a in aliases if compact_text(a)}, key=len, reverse=True)
            entry["_alias_keys"] = keys
            codes = [compact_text(c) for c in (entry.get("codes") or []) if compact_text(c)]
            entry["_code_keys"] = codes
            res_file = self.data_dir / "resources" / f"{mid}.json"
            sp_file = self.data_dir / "spawns" / f"{mid}.json"
            entry["_spawn_species"] = None
            try:
                entry["_res"] = json.loads(res_file.read_text(encoding="utf-8")).get("groups") or {}
            except Exception as exc:  # noqa: BLE001
                self._log(f"读取地图 {mid} 资源数据失败：{exc}")
                entry["_res"] = {}
            try:
                sp_doc = json.loads(sp_file.read_text(encoding="utf-8"))
                if isinstance(sp_doc, dict) and isinstance(sp_doc.get("species"), dict):
                    entry["_spawn_species"] = sp_doc["species"]
                    entry["_spawn"] = []
                else:
                    entry["_spawn"] = (sp_doc or {}).get("groups") or []
            except Exception as exc:  # noqa: BLE001
                self._log(f"读取地图 {mid} 刷龙数据失败：{exc}")
                entry["_spawn"] = []
            entry["_pois"] = pois_maps.get(mid) or {}
            self.maps.append(entry)
            self._by_id[mid] = entry
            self._res[mid] = entry["_res"]
            self._pois[mid] = entry["_pois"]
            self._spawn[mid] = entry["_spawn"]
        if not self.maps:
            self.error = "地图数据为空"

        # 缓存索引 / 发送记录
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        idx_cache = self.cache_dir / "index.json"
        if idx_cache.is_file():
            try:
                data = json.loads(idx_cache.read_text(encoding="utf-8"))
                if data.get("format") == CACHE_FORMAT:
                    for cid, meta in (data.get("entries") or {}).items():
                        if not isinstance(meta, dict):
                            continue
                        mid = str(meta.get("map_id") or "")
                        if not mid or self.get_map(mid) is None:
                            continue  # 已下架地图（水晶岛/峡湾等）或缺地图字段的缓存不再展示/发送
                        f = self.cache_dir / str(meta.get("file") or "")
                        if f.is_file():
                            self._cache[str(cid)] = meta
                else:
                    # 旧版本缓存的说明文字/地图名已过时：丢弃索引并清理对应旧图片
                    for meta in (data.get("entries") or {}).values():
                        try:
                            fn = str((meta or {}).get("file") or "")
                            if fn.startswith(("res_", "spawn_", "poi_")) and fn.endswith(".jpg"):
                                old_f = self.cache_dir / fn
                                if old_f.is_file():
                                    old_f.unlink()
                        except Exception:  # noqa: BLE001
                            pass
            except Exception:  # noqa: BLE001
                self._cache = OrderedDict()
        log_file = self.cache_dir / "logs.json"
        if log_file.is_file():
            try:
                for item in json.loads(log_file.read_text(encoding="utf-8")):
                    if isinstance(item, dict):
                        self.logs.append(item)
            except Exception:  # noqa: BLE001
                pass

    def _save_cache_index(self) -> None:
        try:
            with self._lock:
                items = list(self._cache.items())[-MAX_CACHE_LIST * 2:]
                data = {"format": CACHE_FORMAT, "entries": {k: v for k, v in items}}
                tmp = self.cache_dir / "index.json.tmp"
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(self.cache_dir / "index.json")
        except Exception as exc:  # noqa: BLE001
            self._log(f"保存图片缓存索引失败：{exc}")

    def _save_logs(self) -> None:
        try:
            with self._lock:
                tmp = self.cache_dir / "logs.json.tmp"
                tmp.write_text(json.dumps(list(self.logs), ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(self.cache_dir / "logs.json")
        except Exception as exc:  # noqa: BLE001
            self._log(f"保存发送记录失败：{exc}")

    # -------------------------------------------------------------- 基础查询
    @property
    def available(self) -> bool:
        return bool(self.maps) and PIL_AVAILABLE

    @property
    def unavailable_reason(self) -> str:
        if not PIL_AVAILABLE:
            return f"缺少 Pillow 图像库（{PIL_ERROR or '未安装'}）"
        if not self.maps:
            return self.error or "地图数据未加载"
        return ""

    def reload_data(self, data_dir: Any) -> None:
        """运行中重新加载地图数据目录（一键部署数据包后无需重启机器人）。"""
        with self._render_lock:
            with self._lock:
                self.data_dir = Path(data_dir)
                self.error = ""
                self.maps = []
                self._by_id = {}
                self._res = {}
                self._pois = {}
                self._spawn = {}
                self._species_cache = {}
                # 保留 self._cache（已生成缓存图索引），只清底图缓存并重载地图数据
                self._base_lru = OrderedDict()
                self._load()

    def map_ids(self) -> List[str]:
        return [m["id"] for m in self.maps]

    def get_map(self, map_id: str) -> Optional[Dict[str, Any]]:
        return self._by_id.get(str(map_id or ""))

    @staticmethod
    def _poi_point_count(poi_data: Dict[str, Any]) -> int:
        if not isinstance(poi_data, dict):
            return 0
        if isinstance(poi_data.get("items"), list):
            return len(poi_data["items"])
        return sum(len(g.get("pts") or []) for g in (poi_data.get("groups") or []) if isinstance(g, dict))

    def resource_rows(self, map_id: str) -> List[Dict[str, Any]]:
        """某地图上有数据的资源与特殊点位（普通资源按点位数量从多到少，POI 排在末尾）。"""
        entry = self.get_map(map_id)
        if entry is None:
            return []
        rows = []
        for rid, pts in (self._res.get(map_id) or {}).items():
            info = RESOURCE_CATALOG.get(rid)
            if not info or not pts or rid in POI_RIDS:
                continue
            nodes = sum(int(p[2] or 0) for p in pts if len(p) > 2)
            rows.append({"id": rid, "name": info["name"], "en": info["en"], "points": len(pts),
                         "nodes": nodes, "color": info.get("color", "#ffffff")})
        rows.sort(key=lambda r: (-r["points"], list(RESOURCE_CATALOG).index(r["id"])))
        pois = self._pois.get(map_id) or {}
        for pid in POI_RIDS:
            pdata = pois.get(pid)
            if not pdata:
                continue
            info = RESOURCE_CATALOG[pid]
            cnt = self._poi_point_count(pdata)
            if cnt > 0:
                rows.append({"id": pid, "name": info["name"], "en": info["en"], "points": cnt,
                             "nodes": 0, "color": info.get("color", "#ffffff"), "poi": True})
        return rows

    def maps_for_resource(self, rid: str) -> List[Dict[str, Any]]:
        rows = []
        for m in self.maps:
            if rid in POI_RIDS:
                pdata = (self._pois.get(m["id"]) or {}).get(rid)
                cnt = self._poi_point_count(pdata) if pdata else 0
                if cnt:
                    rows.append({"id": m["id"], "name": m["name"], "points": cnt, "nodes": 0})
                continue
            pts = (self._res.get(m["id"]) or {}).get(rid)
            if pts:
                rows.append({"id": m["id"], "name": m["name"], "points": len(pts),
                             "nodes": sum(int(p[2] or 0) for p in pts if len(p) > 2)})
        return rows

    def _species_items(self, map_id: str) -> List[Dict[str, Any]]:
        cached = self._species_cache.get(map_id)
        if cached is not None:
            return cached
        entry = self.get_map(map_id) or {}
        new_species = entry.get("_spawn_species")
        weights: Dict[str, float] = {}
        zh_override: Dict[str, str] = {}
        if new_species is not None:
            for name, info in new_species.items():
                if not isinstance(info, dict):
                    continue
                try:
                    weights[name] = float(info.get("w") or 0.0)
                except (TypeError, ValueError):
                    weights[name] = 0.0
                zh_s = str(info.get("zh") or "").strip()
                if zh_s:
                    zh_override[name] = zh_s
        else:
            for g in self._spawn.get(map_id) or []:
                spawner_f = 0.0
                for sp in g.get("s") or []:
                    try:
                        spawner_f += float(sp.get("f") or 0)
                    except (TypeError, ValueError):
                        pass
                if spawner_f <= 0:
                    continue
                for e in g.get("e") or []:
                    try:
                        ec = float(e.get("c") or 0)
                    except (TypeError, ValueError):
                        ec = 0.0
                    for s in e.get("s") or []:
                        if not (isinstance(s, (list, tuple)) and len(s) >= 2):
                            continue
                        name = str(s[0] or "").strip()
                        if not name:
                            continue
                        try:
                            sc = float(s[1] or 0)
                        except (TypeError, ValueError):
                            sc = 0.0
                        weights[name] = weights.get(name, 0.0) + ec * sc * spawner_f
        items = []
        for name, weight in weights.items():
            zh = zh_override.get(name) or self._zh(name)
            label = SPECIES_LABEL_OVERRIDE.get(name) or zh
            base = self._strip_prefix(name)
            base_label = SPECIES_LABEL_OVERRIDE.get(base) if base else None
            base_zh = (base_label or self._zh(base)) if base and base != name else label
            keys = {compact_text(name), compact_text(zh), compact_text(label)}
            if base:
                keys.add(compact_text(base))
            if base_zh:
                keys.add(compact_text(base_zh))
            full_keys = {compact_text(name), compact_text(zh), compact_text(label)}
            for alias_zh, alias_en in SPECIES_ALIASES.items():
                if name == alias_en:
                    keys.add(compact_text(alias_zh))
                    full_keys.add(compact_text(alias_zh))
            keys.discard("")
            full_keys.discard("")
            items.append({"en": name, "zh": zh, "weight": weight, "keys": keys,
                          "_full_keys": full_keys})
        items.sort(key=lambda it: -it["weight"])
        self._species_cache[map_id] = items
        return items

    def _zh(self, en_name: str) -> str:
        if self.dino_names is not None:
            try:
                return self.dino_names.display(en_name, "zh")
            except Exception:  # noqa: BLE001
                pass
        return en_name

    @staticmethod
    def _strip_prefix(name: str) -> str:
        low = name.lower().strip()
        for p in _MATCH_PREFIXES:
            if low.startswith(p) and len(low) > len(p):
                return name[len(p):].strip()
        return name

    def display_species(self, en_name: str) -> str:
        if en_name in SPECIES_LABEL_OVERRIDE:
            return SPECIES_LABEL_OVERRIDE[en_name]
        for mid in self.map_ids():
            sp = (self.get_map(mid) or {}).get("_spawn_species") or {}
            info = sp.get(en_name)
            if isinstance(info, dict) and str(info.get("zh") or "").strip():
                return str(info["zh"]).strip()
        zh = self._zh(en_name)
        return zh if zh and zh != en_name else en_name

    # ---------------------------------------------------------- 指令文本解析
    def match_map(self, text: Any) -> Optional[Dict[str, Any]]:
        q = compact_text(text)
        if not q:
            return None
        for m in self.maps:
            for k in m["_alias_keys"]:
                if q == k:
                    return m
        for m in self.maps:
            if q in m.get("_code_keys", ()):
                return m
        for m in self.maps:
            for k in m["_alias_keys"]:
                if len(k) >= 2 and k in q:
                    return m
        return None

    def match_resource(self, text: Any) -> Optional[str]:
        q = compact_text(text)
        if not q:
            return None
        # 1) 完全相同
        for order, rid in enumerate(RESOURCE_CATALOG):
            if q in self._res_keys[rid]:
                return rid
        # 纯字母输入（非中文）：不做缩写/首字母/子串猜测，避免 scl、bp 之类误识别
        if q.isascii() and q.isalpha():
            return None
        # 2) 最长别名被包含（"聚合物在哪" / "畸变聚合物"）
        best, best_len = None, 0
        for rid, keys in self._res_keys.items():
            for k in keys:
                if len(k) >= 2 and k in q and len(k) > best_len:
                    best, best_len = rid, len(k)
        if best:
            return best
        # 3) 输入是某个别名的简写（"富金" -> 富金属矿）
        for rid, keys in self._res_keys.items():
            for k in keys:
                if len(q) >= 2 and q in k:
                    return rid
        return None

    def _extract_map(self, text: str) -> Tuple[Optional[Dict[str, Any]], str]:
        raw = str(text or "").strip()
        full = compact_text(raw)
        if not full:
            return None, ""
        # 1) 完整名称 / 别名（最左出现位置优先，同位置最长优先：
        #    既保证「失落殖民地」优先于「失落」，也保证「仙境 畸变迅猛龙」开头地图是仙境而非龙名里的畸变）
        best, best_key, best_pos = None, "", 10 ** 9
        for m in self.maps:
            for k in m["_alias_keys"]:
                if len(k) < 2:
                    continue
                pos = full.find(k)
                if pos < 0:
                    continue
                if pos < best_pos or (pos == best_pos and len(k) > len(best_key)):
                    best, best_key, best_pos = m, k, pos
        if best is not None:
            return best, full.replace(best_key, "", 1)
        # 2) 拼音 / 字母缩写（gd=孤岛，jt=焦土，mj=灭绝，wgl=瓦尔盖罗…）：
        #    独立一段（如「gd 聚合物」）或贴在开头（如「gd聚合物」）都认
        tokens = [compact_text(t) for t in re.split(r"[\s,，、;；/|]+", raw) if compact_text(t)]
        for tok in tokens:
            for m in self.maps:
                if tok in m.get("_code_keys", ()):
                    return m, full.replace(tok, "", 1)
        for m in self.maps:
            for code in m.get("_code_keys", ()):
                if full.startswith(code) and len(full) > len(code):
                    return m, full[len(code):]
        return None, full

    # 中文变体前缀 -> 英文前缀（用户点名"精英/畸变"但该地图只有其它变体时，不要张冠李戴）
    _VARIANT_PAIRS = (
        ("精英", "alpha"), ("畸变", "aberrant"), ("腐化", "corrupted"), ("泰克", "tek"),
        ("骨架", "skeletal"), ("亡魂", "revenant"), ("地表", "surface"), ("极地", "polar"),
        ("寒冰", "ice"), ("火焰", "fire"), ("闪电", "lightning"), ("剧毒", "poison"),
        ("狂暴", "enraged"), ("病变", "diseased"),
    )

    def _variant_ok(self, q: str, item: Dict[str, Any]) -> bool:
        zh = str(item.get("zh") or "")
        en = str(item.get("en") or "").lower()
        for zh_hint, en_hint in self._VARIANT_PAIRS:
            if zh_hint in q or en_hint in q:
                if zh_hint not in zh and en_hint not in en:
                    return False
        return True

    def match_species(self, map_id: str, text: Any) -> Optional[Dict[str, Any]]:
        q = compact_text(text)
        if not q:
            return None
        items = [it for it in self._species_items(map_id) if self._variant_ok(q, it)]
        asked_variant = any(zh_hint in q or en_hint in q for zh_hint, en_hint in self._VARIANT_PAIRS)

        def variant_rank(it: Dict[str, Any]) -> int:
            # 没点名「精英 / 畸变 / X- / R-」等变体时，普通种优先
            if asked_variant:
                return 0
            return 1 if self._strip_prefix(str(it.get("en") or "")) != str(it.get("en") or "") else 0

        exact_full = [it for it in items if q in it["_full_keys"]]
        if exact_full:
            exact_full.sort(key=lambda it: (variant_rank(it), -it["weight"]))
            return exact_full[0]
        # 没点名变体时，变体只用完整名（_full_keys）参与匹配，避免拿 X-棘背龙/畸变棘背龙 冒充普通脊背龙
        cand_keys = lambda it: (it["keys"] if (asked_variant or variant_rank(it) == 0) else it["_full_keys"])
        exact_base = [it for it in items if q in cand_keys(it)]
        if exact_base:
            exact_base.sort(key=lambda it: (variant_rank(it), -it["weight"]))
            return exact_base[0]
        # 纯字母输入：不做首字母/缩写/片段猜测（scl 不会命中鲨齿龙）
        if q.isascii() and q.isalpha():
            return None
        partial = []
        for it in items:
            for k in cand_keys(it):
                if len(k) >= 2 and (k in q or (len(q) >= 2 and q in k)):
                    partial.append((variant_rank(it), -len(k), -it["weight"], it))
                    break
        if partial:
            partial.sort(key=lambda x: (x[0], x[1], x[2]))
            return partial[0][3]
        return None

    def _suggest(self, q: str, candidates: List[Tuple[str, str]], n: int = 3) -> List[str]:
        """candidates: [(match_key, display_label)]，按相近度返回建议的显示名。"""
        qc = compact_text(q)
        scored = []
        for key, label in candidates:
            ratio = difflib.SequenceMatcher(None, qc, key).ratio()
            if qc and (qc in key or key in qc):
                ratio = max(ratio, 0.75)
            if ratio >= 0.45:
                scored.append((ratio, label))
        scored.sort(key=lambda x: -x[0])
        out: List[str] = []
        for _r, label in scored:
            if label not in out:
                out.append(label)
            if len(out) >= n:
                break
        return out

    # ------------------------------------------------------------- 文本生成
    def usage_res_text(self) -> str:
        return ("【方舟助手 · 分布查询】用法：\n"
                "· /分布 地图 资源 —— 例：/分布 畸变 聚合物\n"
                "· /分布 地图 龙名 —— 例：/分布 畸变 岩龙（红=多 橙=中 绿=少）\n"
                "· /分布 地图 神器/矿脉/空投 —— 例：/分布 孤岛 神器 · /分布 灭绝 矿脉 · /分布 星耀 空投\n"
                "· /分布 龙国 瞭望台 —— 龙国专属瞭望台（也可说 火山/森林/雪山瞭望台，只给对应区域）\n"
                "· /分布 地图 —— 查看该地图有哪些资源和常见龙\n"
                "· /分布 资源 或 /分布 龙名 —— 看哪些地图有\n"
                "· @机器人 地图 资源/龙名 —— 例：@机器人 龙国 水晶（不用打「分布」）\n"
                "· /地图 —— 查看全部支持的地图\n"
                "地图缩写：gd=孤岛 / jt=焦土 / jb=畸变 / mj=灭绝 / zxd=中心岛 / xj=仙境 / wgl=瓦尔盖罗 / sld=失落之地 / lzg=龙之国度 / xy·fx=星耀(繁星)")

    def usage_spawn_text(self) -> str:
        return ("【龙刷新密度图】用法：\n"
                "· /分布 地图 龙名 —— 例：/分布 畸变 岩龙\n"
                "· @机器人 地图 龙名 —— 例：@机器人 龙国 麒麟\n"
                "图例：红=刷新最多，橙=中等，绿=少量刷新")

    def maps_text(self) -> str:
        lines = [f"【方舟助手 · 分布查询】已收录 {len(self.maps)} 张地图（数据：Wikily + 官方 ARK Wiki 校准）"]
        for m in self.maps:
            rows = self.resource_rows(m["id"])
            poi_cnt = sum(1 for r in rows if r.get("poi"))
            base_cnt = len(rows) - poi_cnt
            extra = f" + {poi_cnt} 类特殊点位" if poi_cnt else ""
            lines.append(f"· {m['name']}（{base_cnt} 类资源{extra} / {len(self._species_items(m['id']))} 种龙）")
        lines.append("用法：/分布 地图名 资源或龙名，例：/分布 畸变 聚合物 · /分布 龙国 麒麟")
        lines.append("特殊点位：分布 龙国 瞭望台（或 火山/森林/雪山瞭望台）· 分布 孤岛 神器 · 分布 灭绝 矿脉/空投")
        lines.append("也可以 @机器人 直接说：@机器人 龙国 水晶 · @机器人 gd 聚合物")
        lines.append("地图缩写：gd 孤岛 · jt 焦土 · jb 畸变 · mj 灭绝 · zxd 中心岛 · xj 仙境 · wgl 瓦尔盖罗 · sld 失落之地 · lzg 龙之国度 · xy/fx 星耀(繁星)")
        return "\n".join(lines)

    def map_resources_text(self, map_id: str) -> str:
        entry = self.get_map(map_id)
        if entry is None:
            return self.usage_res_text()
        rows = self.resource_rows(map_id)
        items = self._species_items(map_id)
        if not rows:
            return f"【{entry['name']}】暂无资源分布数据"
        lines = [f"【{entry['name']} · 分布】{len(rows)} 类资源 / {len(items)} 种龙："]
        lines.append("资源：" + " · ".join(f"{r['name']}{r['points']}" for r in rows))
        dragon_names = self._top_species_names(map_id, 18)
        if dragon_names:
            lines.append("常见龙：" + "、".join(dragon_names))
        example_res = rows[0]["name"] if rows else "聚合物"
        example_dragon = dragon_names[0] if dragon_names else "岩龙"
        lines.append(f"出图：/分布 {entry['name']} 资源或龙名，例：/分布 {entry['name']} {example_res} · /分布 {entry['name']} {example_dragon}")
        return "\n".join(lines)

    def resource_maps_text(self, rid: str) -> str:
        info = RESOURCE_CATALOG.get(rid) or {"name": rid, "en": rid}
        rows = self.maps_for_resource(rid)
        if not rows:
            return f"暂无「{info['name']}」的分布数据（发送 /地图 查看已收录地图）"
        lines = [f"【{info['name']}】共 {len(rows)} 张地图有分布："]
        for r in rows:
            extra = f"（约 {r['nodes']} 个节点）" if r["nodes"] else ""
            lines.append(f"· {r['name']} {r['points']} 处{extra}")
        lines.append("出图：" + " / ".join(f"/分布 {r['name']} {info['name']}" for r in rows[:4]))
        return "\n".join(lines)

    def map_species_text(self, map_id: str) -> str:
        entry = self.get_map(map_id)
        if entry is None:
            return self.usage_spawn_text()
        items = self._species_items(map_id)
        if not items:
            return f"【{entry['name']}】暂无龙刷新数据"
        names = self._top_species_names(map_id, 28)
        lines = [f"【{entry['name']} · 龙刷新分布】共 {len(items)} 种刷新（红=多 橙=中 绿=少）"]
        lines.append("常见：" + "、".join(names))
        example = names[0] if names else "岩龙"
        lines.append(f"出图：/分布 {entry['name']} 龙名，例：/分布 {entry['name']} {example}")
        return "\n".join(lines)

    def species_maps_text(self, query_text: str) -> Optional[str]:
        """没写地图时：在全部地图里找这种龙，列出有分布的地图。"""
        q = compact_text(query_text)
        if not q:
            return None
        hits: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for m in self.maps:
            it = self.match_species(m["id"], q)
            if it is not None:
                hits.append((m, it))
        if not hits:
            return None
        label = self.display_species(hits[0][1]["en"])
        lines = [f"【{label}】共 {len(hits)} 张地图有刷新："]
        for m, it in hits[:10]:
            lines.append(f"· {m['name']}（{self.display_species(it['en'])}）")
        lines.append("出图：" + " / ".join(f"/分布 {m['name']} {self.display_species(it['en'])}" for m, it in hits[:4]))
        return "\n".join(lines)

    def _top_species_names(self, map_id: str, n: int = 12) -> List[str]:
        out: List[str] = []
        for it in self._species_items(map_id):
            label = self.display_species(it["en"])
            if label not in out:
                out.append(label)
            if len(out) >= n:
                break
        return out

    # --------------------------------------------------------- 指令总入口
    def respond(self, text: Any, force_plain: bool = False) -> Optional[Dict[str, Any]]:
        """解析群消息里的 /分布、/地图 和 @机器人 直接查询（不带“分布”两字）。

        返回 None 表示不是本功能的指令（照常走聊天转发）；
        返回 {"type":"text","text":...} 或 {"type":"image","meta":..., "caption":..., "file":...}。
        """
        raw = str(text or "").strip()
        if not raw:
            return None
        prefixed = raw[:1] in "/／!！"
        if (prefixed or force_plain) and re.match(r"^[/／!！]?\s*(?:刷龙图?|龙分布|刷新分布)(?![a-zA-Z])", raw):
            return {"type": "text", "text": "刷龙指令已经合并到「/分布」了：直接发 /分布 地图 龙名（例：/分布 龙国 麒麟），或 @机器人 龙国 麒麟"}
        m = RE_CMD.match(raw)
        if not self.available:
            if m or prefixed or force_plain:
                return {"type": "text", "text": f"资源分布功能暂不可用：{self.unavailable_reason}"}
            return None
        if not m:
            # 普通聊天不抢；@机器人 或 显式 / 开头时，省略“分布”两字也能查（例：@机器人 龙国 水晶）
            if not (force_plain or prefixed):
                return None
            body = re.sub(r"^[/／!！]+", "", raw).strip()
            if not body:
                # 单独一个感叹号 / 斜杠不再触发「方舟助手」长菜单（按要求删除该触发方式）
                return None
            return self._respond_auto(body)
        word, rest = m.group(1), m.group(2).strip()
        kind = CMD_KIND.get(word, "dist")
        if kind == "maps" and not rest:
            if not prefixed and not force_plain:
                return None
            return {"type": "text", "text": self._safe(self.maps_text)}
        if not rest:
            return {"type": "text", "text": self._safe(self.usage_res_text)}
        # 没加 / 也没 @ 的普通聊天：只有认出了地图才当指令，避免把群友闲聊吃掉
        if not prefixed and not force_plain:
            map_entry, _left = self._extract_map(rest)
            if map_entry is None:
                return None
        return self._respond_dist(rest)

    def _respond_auto(self, body: str) -> Dict[str, Any]:
        """@机器人 / 斜杠开头、没写“分布”时的自动识别：先看地图，再看资源或龙名。"""
        compact = compact_text(body)
        if compact in ("地图", "全部地图", "地图列表", "maps", "map", "列表"):
            return {"type": "text", "text": self._safe(self.maps_text)}
        if compact in ("帮助", "菜单", "help", "指令"):
            return {"type": "text", "text": self._safe(self.menu_text)}
        map_entry, left = self._extract_map(body)
        if map_entry is not None:
            if not left:
                return {"type": "text", "text": self._safe(lambda: self.map_resources_text(map_entry["id"]))}
            return self._respond_dist_in_map(map_entry, left)
        rid = self.match_resource(left)
        if rid is not None:
            if rid == "watchtower":
                # 瞭望台只有龙国有：直接给龙国瞭望台（点名火山/森林/雪山等则只给对应区域）
                dt = self.get_map("dragontopia")
                if dt is not None:
                    return self._respond_poi_in_map(dt, rid, left)
            return {"type": "text", "text": self._safe(lambda: self.resource_maps_text(rid))}
        found = self._safe(lambda: self.species_maps_text(left) or "")
        if found:
            return {"type": "text", "text": found}
        return {"type": "text", "text": self._respond_dist_not_found(None, left)}

    def _respond_dist(self, body: str) -> Dict[str, Any]:
        """统一入口：/分布 地图 资源、/分布 地图 龙名、/分布 资源、/分布 龙名。"""
        map_entry, left = self._extract_map(body)
        if map_entry is not None:
            if not left:
                return {"type": "text", "text": self._safe(lambda: self.map_resources_text(map_entry["id"]))}
            return self._respond_dist_in_map(map_entry, left)
        rid = self.match_resource(left)
        if rid is not None:
            if rid == "watchtower":
                dt = self.get_map("dragontopia")
                if dt is not None:
                    return self._respond_poi_in_map(dt, rid, left)
            return {"type": "text", "text": self._safe(lambda: self.resource_maps_text(rid))}
        found = self._safe(lambda: self.species_maps_text(left) or "")
        if found:
            return {"type": "text", "text": found}
        return {"type": "text", "text": self._respond_dist_not_found(None, left)}

    # ---------------------------------------------------------- 特殊点位查询
    @staticmethod
    def _watch_group_key(left: str) -> Optional[str]:
        q = compact_text(left)
        for key, words in WATCH_GROUP_ALIASES:
            if any(w in q for w in words):
                return key
        return None

    @staticmethod
    def _artifact_query_core(left: str) -> str:
        q = compact_text(left)
        for w in ("位置在哪", "在哪里", "在哪", "哪里", "坐标", "位置", "分布", "全部", "所有", "的", "之"):
            q = q.replace(w, "")
        return q

    def _match_artifact_item(self, items: List[Dict[str, Any]], left: str) -> Optional[Dict[str, Any]]:
        core = self._artifact_query_core(left)
        for w in ("上古神器", "神器", "artifactsofthe", "artifactofthe", "artifact", "artifacts"):
            if core.startswith(w) and len(core) > len(w):
                core = core[len(w):]
                break
        for w in ("神器", "artifacts"):
            if core.endswith(w) and len(core) > len(w):
                core = core[:-len(w)]
                break
        if not core:
            return None
        for it in items:
            keys = {compact_text(it.get("key")), compact_text(it.get("name")),
                    compact_text(it.get("short")), compact_text(it.get("en")),
                    compact_text(str(it.get("short") or "") + "神器"),
                    compact_text("神器" + str(it.get("short") or ""))}
            if core in keys and core:
                return it
        # 兜底：短名（如「免疫」「混沌」）被包含在短查询里
        for it in items:
            short = str(it.get("short") or "")
            if short and short in core and len(core) <= len(short) + 6:
                return it
        return None

    def _respond_poi_in_map(self, map_entry: Dict[str, Any], poi_id: str, left: str) -> Dict[str, Any]:
        mid = map_entry["id"]
        pois = self._pois.get(mid) or {}
        if poi_id == "watchtower":
            if "watchtower" not in pois or mid != "dragontopia":
                return {"type": "text", "text": (
                    f"【{map_entry['name']}】没有瞭望台。\n"
                    "瞭望台是龙之国度（龙国）专属的传送锚点建筑，其他地图没有。\n"
                    "查龙国瞭望台：分布 龙国 瞭望台（全部 84 个）\n"
                    "只看某一片：分布 龙国 火山瞭望台（右下）/ 森林瞭望台（左下）/ 雪山瞭望台（左上，即冰川瞭望台）"
                )}
            gkey = self._watch_group_key(left)
            meta = self.render_poi(mid, "watchtower", group_key=gkey)
            return self._image_reply(meta)

        if poi_id in ("element-vein", "orbital-drop"):
            if poi_id in pois:
                return self._image_reply(self.render_poi(mid, poi_id))
            if mid == "dragontopia" and poi_id == "orbital-drop":
                return {"type": "text", "text": (
                    "【龙之国度】没有轨道空投。\n"
                    "第三方 Wiki 标成「轨道空投」的那 12 个点，经官方解包对照确认其实是元素矿脉（简单 2 + 困难 10），我已经按矿脉收录。\n"
                    "查龙国矿脉发：/分布 龙国 矿脉 或 /分布 龙国 元素矿脉"
                )}
            supported = []
            for r in self.maps_for_resource(poi_id):
                m_name = r["name"]
                if m_name == "龙之国度":
                    m_name = "龙国"
                supported.append(f"{m_name}({r['points']}处)")
            info = RESOURCE_CATALOG[poi_id]
            hint = ""
            if poi_id == "element-vein":
                hint = "\n想找油井/气矿脉/水矿脉请直接发具体名字，例如：/分布 仙境 油井、/分布 畸变 气矿脉、/分布 仙境 水矿脉"
            return {"type": "text", "text": (
                f"【{map_entry['name']}】没有「{info['name']}」点位数据（或该图没有这类点位）。\n"
                f"已核对收录「{info['name']}」的地图：{'、'.join(supported) if supported else '暂无'}。\n"
                f"示例：/分布 {supported[0].split('(')[0] if supported else '灭绝'} {info['name']}{hint}"
            )}

        if poi_id == "artifact":
            poi = pois.get("artifact") or {}
            items = poi.get("items") or []
            have_names = "孤岛、焦土、畸变、灭绝、中心岛、仙境、瓦尔盖罗、星耀"
            if not items:
                return {"type": "text", "text": (
                    f"【{map_entry['name']}】没有神器（官方 ARK Wiki 未收录本地图神器）。\n"
                    f"有神器的地图：{have_names}。\n"
                    "示例：/分布 孤岛 神器"
                )}
            hit = self._match_artifact_item(items, left)
            if hit is not None:
                return self._image_reply(self.render_poi(mid, "artifact", item_key=hit["key"]))
            core = self._artifact_query_core(left)
            if core not in ("", "神器", "上古神器", "artifact", "artifacts"):
                # 玩家点名了某个具体神器但本图没有：列清本图真实神器名单，不拿别的神器冒充
                shorts = "、".join(it["short"] for it in items)
                return {"type": "text", "text": (
                    f"【{map_entry['name']}】没有找到「{left}」对应的神器（本图名单已按官方 Wiki 核对）。\n"
                    f"本图共 {len(items)} 个神器：{shorts}。\n"
                    f"发 /分布 {map_entry['name']} 神器 看全部神器位置图；有神器地图：{have_names}"
                )}
            return self._image_reply(self.render_poi(mid, "artifact"))

    def _respond_dist_in_map(self, map_entry: Dict[str, Any], left: str) -> Dict[str, Any]:
        mid = map_entry["id"]
        rid = self.match_resource(left)
        rows = self.resource_rows(mid)
        if rid in POI_RIDS:
            return self._respond_poi_in_map(map_entry, rid, left)
        if rid is not None:
            if rid in (self._res.get(mid) or {}):
                return self._image_reply(self.render_resource(mid, rid))
            # 资源名在本图没数据时，再看是不是本图的龙名（例如同名/近名）
            item = self.match_species(mid, left)
            if item is not None:
                return self._image_reply(self.render_spawn(mid, item["en"]))
            info = RESOURCE_CATALOG[rid]
            avail = "、".join(r["name"] for r in rows[:12])
            dragons = "、".join(self._top_species_names(mid, 10))
            return {"type": "text", "text": f"【{map_entry['name']}】没有「{info['name']}」的分布数据。\n"
                    f"本图可用资源：{avail}\n本图常见龙：{dragons}\n"
                    f"发送 /分布 {map_entry['name']} 资源名或龙名 出图"}
        item = self.match_species(mid, left)
        if item is not None:
            return self._image_reply(self.render_spawn(mid, item["en"]))
        return {"type": "text", "text": self._respond_dist_not_found(map_entry, left)}

    def _respond_dist_not_found(self, map_entry: Optional[Dict[str, Any]], left: str) -> str:
        left = str(left or "").strip()
        if map_entry is not None:
            mid = map_entry["id"]
            rows = self.resource_rows(mid)
            cands: List[Tuple[str, str]] = [(compact_text(r["name"]), r["name"]) for r in rows] + \
                [(compact_text(RESOURCE_CATALOG[r["id"]]["en"]), r["name"]) for r in rows]
            for it in self._species_items(mid):
                label = self.display_species(it["en"])
                cands.append((compact_text(label), label))
                cands.append((compact_text(it["en"]), label))
            sug = self._suggest(left, cands)
            tips = f"\n你是不是想找：{'、'.join(sug)}" if sug else ""
            return (f"【{map_entry['name']}】没有认出来「{left}」这个资源或龙。{tips}\n"
                    f"发送 /分布 {map_entry['name']} 查看本图全部资源和常见龙")
        return "没有认出来「" + left + "」这个资源或龙。"

    def menu_text(self) -> str:
        return ("【方舟助手】我可以查方舟资源分布、龙的刷新点与特殊点位：\n"
                "· /分布 地图 资源 —— 例：/分布 畸变 聚合物\n"
                "· /分布 地图 龙名 —— 例：/分布 畸变 岩龙（红=多 橙=中 绿=少）\n"
                "· /分布 地图 神器/矿脉/空投 —— 例：/分布 孤岛 神器 · /分布 灭绝 空投\n"
                "· /分布 龙国 瞭望台 —— 也可加 火山/森林/雪山 前缀只看该区域\n"
                "· /分布 地图 —— 看该地图有哪些资源 / 常见龙\n"
                "· @机器人 地图 资源/龙名 —— 例：@机器人 龙国 水晶（不用打「分布」）\n"
                "· /地图 —— 全部支持的地图（gd=孤岛 jt=焦土 jb=畸变 mj=灭绝 …）\n"
                "· /帮助 —— 机器人全部指令")

    def _safe(self, fn: Callable[[], str]) -> str:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return f"资源分布功能出错：{exc}"

    def _image_reply(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        caption = meta.get("caption") or ""
        return {"type": "image", "meta": meta, "caption": caption,
                "file": str(self.cache_dir / meta["file"])}

    # -------------------------------------------------------------- 渲染入口
    def _meta_public(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in meta.items() if not k.startswith("_")}

    def cache_list(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._cache.values())
        items.sort(key=lambda x: float(x.get("created_ts") or 0), reverse=True)
        return [self._meta_public(x) for x in items[:MAX_CACHE_LIST]]

    def cache_path(self, cache_id: str) -> Optional[Path]:
        with self._lock:
            meta = self._cache.get(str(cache_id or ""))
        if not meta:
            return None
        f = self.cache_dir / str(meta.get("file") or "")
        return f if f.is_file() else None

    def get_meta(self, cache_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            meta = self._cache.get(str(cache_id or ""))
        return dict(meta) if meta else None

    def record_send(self, meta: Dict[str, Any], groups: List[int], ok: bool, via: str = "panel",
                    note: str = "", error: str = "") -> None:
        item = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "cache_id": meta.get("id", ""),
            "title": meta.get("title", ""),
            "groups": [int(g) for g in groups],
            "ok": bool(ok),
            "via": via,
            "note": note or "",
            "error": error or "",
        }
        with self._lock:
            self.logs.appendleft(item)
            while len(self.logs) > MAX_SEND_LOG:
                self.logs.pop()
        self._save_logs()

    def render_resource(self, map_id: str, rid: str) -> Dict[str, Any]:
        mid, rid = str(map_id or ""), str(rid or "")
        if rid in POI_RIDS:
            return self.render_poi(mid, rid)
        entry = self.get_map(mid)
        info = RESOURCE_CATALOG.get(rid)
        pts = (self._res.get(mid) or {}).get(rid) or []
        if entry is None or info is None or not pts:
            raise ValueError(f"没有 {mid} · {rid} 的分布数据")
        cache_id = f"res_{mid}_{rid}"
        with self._lock:
            hit = self._cache.get(cache_id)
            if hit and (self.cache_dir / hit["file"]).is_file():
                self._cache.move_to_end(cache_id)
                return dict(hit)
        if not PIL_AVAILABLE:
            raise RuntimeError(f"无法生成图片：{self.unavailable_reason}")
        with self._render_lock:
            with self._lock:
                hit = self._cache.get(cache_id)
                if hit and (self.cache_dir / hit["file"]).is_file():
                    return dict(hit)
            points = [[float(p[0]), float(p[1]), int(p[2] or 0) if len(p) > 2 else 0] for p in pts]
            meta = self._render_resource_image(entry, rid, info, points, cache_id)
        return meta

    def render_spawn(self, map_id: str, target: str) -> Dict[str, Any]:
        mid, target = str(map_id or ""), str(target or "").strip()
        entry = self.get_map(mid)
        if entry is None:
            raise ValueError(f"没有地图 {mid}")
        # 面板/接口传过来的可能是中文名或别名：先在该地图的刷新物种里解析成数据里的规范英文名
        canonical = None
        for it in self._species_items(mid):
            if str(it.get("en") or "").lower() == target.lower():
                canonical = it["en"]
                break
        if canonical is None:
            hit = self.match_species(mid, target)
            if hit is None:
                raise ValueError(f"{entry['name']} 没有「{target}」的刷新数据")
            canonical = hit["en"]
        target = canonical
        groups = self._spawn.get(mid) or []
        slug = re.sub(r"[^a-z0-9]+", "_", target.lower()).strip("_")[:24] or "species"
        digest = hashlib.md5(target.encode("utf-8")).hexdigest()[:6]
        cache_id = f"spawn_{mid}_{slug}_{digest}"
        with self._lock:
            hit = self._cache.get(cache_id)
            if hit and (self.cache_dir / hit["file"]).is_file():
                self._cache.move_to_end(cache_id)
                return dict(hit)
        if not PIL_AVAILABLE:
            raise RuntimeError(f"无法生成图片：{self.unavailable_reason}")
        with self._render_lock:
            with self._lock:
                hit = self._cache.get(cache_id)
                if hit and (self.cache_dir / hit["file"]).is_file():
                    return dict(hit)
            meta = self._render_spawn_image(entry, target, groups, cache_id)
        return meta

    # -------------------------------------------------------------- 特殊点位出图
    def render_poi(self, map_id: str, poi_id: str,
                   group_key: Optional[str] = None, item_key: Optional[str] = None) -> Dict[str, Any]:
        mid, poi_id = str(map_id or ""), str(poi_id or "")
        entry = self.get_map(mid)
        pdata = (self._pois.get(mid) or {}).get(poi_id) if entry is not None else None
        if entry is None or not pdata or poi_id not in POI_RIDS:
            raise ValueError(f"{(entry or {}).get('name') or mid} 没有「{(RESOURCE_CATALOG.get(poi_id) or {}).get('name', poi_id)}」点位数据")
        if poi_id == "watchtower" and group_key:
            groups = [g for g in (pdata.get("groups") or []) if g.get("key") == group_key]
            if not groups:
                raise ValueError(f"未知的瞭望台分组：{group_key}")
            items: List[Dict[str, Any]] = []
        elif poi_id == "watchtower":
            groups = list(pdata.get("groups") or [])
            items = []
        elif poi_id == "artifact":
            groups = []
            items = list(pdata.get("items") or [])
            if item_key:
                items = [it for it in items if it.get("key") == item_key]
                if not items:
                    raise ValueError(f"{entry['name']} 没有该神器数据")
        else:
            groups = list(pdata.get("groups") or [])
            items = []

        suffix = "all"
        if poi_id == "watchtower" and group_key:
            suffix = f"g_{group_key}"
        elif poi_id == "artifact" and item_key:
            suffix = f"i_{item_key}"
        cache_id = f"poi_{mid}_{poi_id}_{suffix}"

        with self._lock:
            hit = self._cache.get(cache_id)
            if hit and (self.cache_dir / hit["file"]).is_file():
                self._cache.move_to_end(cache_id)
                return dict(hit)
        if not PIL_AVAILABLE:
            raise RuntimeError(f"无法生成图片：{self.unavailable_reason}")
        with self._render_lock:
            with self._lock:
                hit = self._cache.get(cache_id)
                if hit and (self.cache_dir / hit["file"]).is_file():
                    return dict(hit)
            meta = self._render_poi_image(entry, poi_id, pdata, groups, items,
                                          group_key, item_key, cache_id)
        return meta

    # ------------------------------------------------------------------ 缓存
    def _store_meta(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self._cache[meta["id"]] = meta
            self._cache.move_to_end(meta["id"])
            while len(self._cache) > MAX_CACHE_LIST * 2:
                _old_id, old = self._cache.popitem(last=False)
                try:
                    f = self.cache_dir / str(old.get("file") or "")
                    if f.is_file() and str(old.get("file") or "").startswith(("res_", "spawn_", "poi_")):
                        # 只清理自己生成的缓存图，保留 index.json / logs.json
                        pass
                except Exception:  # noqa: BLE001
                    pass
        self._save_cache_index()
        return meta

    # -------------------------------------------------------------- 绘图工具
    def _font(self, size_final: float) -> Any:
        key = int(round(size_final * SS))
        f = self._font_cache.get(key)
        if f is not None:
            return f
        for cand in FONT_BOLD_CANDIDATES:
            if Path(cand).is_file():
                try:
                    f = ImageFont.truetype(cand, key)
                    break
                except Exception:  # noqa: BLE001
                    continue
        if f is None:
            try:
                f = ImageFont.load_default()
            except Exception:  # noqa: BLE001
                f = None
        self._font_cache[key] = f
        return f

    def _load_base(self, entry: Dict[str, Any]) -> Any:
        mid = entry["id"]
        cached = self._base_lru.get(mid)
        if cached is not None:
            self._base_lru.move_to_end(mid)
            return cached
        path = self.data_dir / str(entry.get("base") or "")
        base = Image.open(path).convert("RGB")
        if base.width != base.height:
            side = min(base.size)
            left, top = (base.width - side) // 2, (base.height - side) // 2
            base = base.crop((left, top, left + side, top + side))
        base = base.resize((W, W), Image.LANCZOS).convert("RGBA")
        self._base_lru[mid] = base
        while len(self._base_lru) > 3:
            self._base_lru.popitem(last=False)
        return base

    @staticmethod
    def _pill(draw: Any, xy: Tuple[float, float], text: str, font: Any, anchor_right: bool = False,
              pad: Tuple[float, float] = (18, 10)) -> None:
        x, y = xy
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pw, ph = tw + pad[0] * 2, th + pad[1] * 2 + 5 * SS
        x0 = x - pw if anchor_right else x
        draw.rounded_rectangle([x0, y, x0 + pw, y + ph], radius=ph / 2, fill=(10, 18, 28, 170))
        draw.text((x0 + pad[0], y + pad[1] - bbox[1] * 0.35), text, font=font, fill=(255, 255, 255, 246))

    def _legend_pill(self, draw: Any, xy: Tuple[float, float], items: List[Tuple[Tuple[int, int, int, int], str]],
                     font: Any) -> None:
        sq = 15 * SS
        gap_sq = 8 * SS
        gap_item = 22 * SS
        pad_x = 18 * SS
        pad_y = 10 * SS
        asc, desc = font.getmetrics()
        text_h = asc + desc
        widths = [sq + gap_sq + draw.textlength(label, font=font) for _c, label in items]
        total_w = pad_x * 2 + sum(widths) + gap_item * (len(items) - 1)
        ph = max(text_h, sq) + pad_y * 2
        x, y = xy
        draw.rounded_rectangle([x, y, x + total_w, y + ph], radius=ph / 2, fill=(10, 18, 28, 176))
        cx = x + pad_x
        for (color, label), wdt in zip(items, widths):
            cy = y + (ph - sq) / 2
            draw.rounded_rectangle([cx, cy, cx + sq, cy + sq], radius=3 * SS, fill=color)
            draw.text((cx + sq + gap_sq, y + (ph - text_h) / 2), label, font=font, fill=(255, 255, 255, 246))
            cx += wdt + gap_item

    def _draw_header(self, draw: Any, img: Any, title: str, brand: str, sub: str) -> None:
        m = 44 * SS
        f_title = self._font(58)
        ty = 34 * SS
        draw.text((m, ty + 5 * SS), title, font=f_title, fill=(0, 0, 0, 120),
                  stroke_width=8 * SS, stroke_fill=(0, 0, 0, 110))
        draw.text((m, ty), title, font=f_title, fill=(255, 255, 255, 255),
                  stroke_width=6 * SS, stroke_fill=(16, 25, 35, 255))
        f_brand = self._font(26)
        f_small = self._font(16)
        bw = draw.textlength(brand, font=f_brand)
        bx = W - m - bw
        by = 42 * SS
        draw.text((bx, by + 3 * SS), brand, font=f_brand, fill=(0, 0, 0, 110),
                  stroke_width=4 * SS, stroke_fill=(0, 0, 0, 90))
        draw.text((bx, by), brand, font=f_brand, fill=(255, 255, 255, 250),
                  stroke_width=4 * SS, stroke_fill=(16, 25, 35, 255))
        sw2 = draw.textlength(sub, font=f_small)
        draw.text((W - m - sw2, by + 38 * SS), sub, font=f_small, fill=(255, 255, 255, 240),
                  stroke_width=3 * SS, stroke_fill=(16, 25, 35, 235))

    def _finish(self, img: Any, meta: Dict[str, Any], cache_id: str,
                source: str = "Wikily") -> Dict[str, Any]:
        final = img.convert("RGB").resize((SIZE, SIZE), Image.LANCZOS)
        out_file = self.cache_dir / f"{cache_id}.jpg"
        buf = io.BytesIO()
        final.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
        data = buf.getvalue()
        out_file.write_bytes(data)
        meta.update({
            "id": cache_id,
            "file": out_file.name,
            "width": SIZE,
            "height": SIZE,
            "bytes": len(data),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "created_ts": time.time(),
            "source": source,
        })
        return self._store_meta(meta)

    def _legend_box(self, draw: Any, x: float, bottom_y: float,
                    items: List[Tuple[Tuple[int, int, int, int], str]], font: Any) -> Tuple[float, float, float, float]:
        """可换行的图例圆角框：左下角固定 x，底部对齐 bottom_y，返回外框矩形。"""
        sq = 16 * SS
        gap_sq = 8 * SS
        gap_item = 20 * SS
        pad_x = 18 * SS
        pad_y = 11 * SS
        asc, desc = font.getmetrics()
        text_h = asc + desc
        row_h = max(text_h, sq) + pad_y * 2
        max_w = W - 2 * 44 * SS - 330 * SS  # 给右下角来源 pill 留位
        bottom_y_f = bottom_y
        # 分行
        rows: List[List[Tuple[float, Tuple[int, int, int, int], str]]] = []
        cur_row: List[Tuple[float, Tuple[int, int, int, int], str]] = []
        cur_w = 0.0
        for color, label in items:
            lw = draw.textlength(label, font=font)
            item_w = sq + gap_sq + lw
            add_w = item_w if not cur_row else item_w + gap_item
            if cur_row and cur_w + add_w + pad_x * 2 > max_w:
                rows.append(cur_row)
                cur_row = [(item_w, color, label)]
                cur_w = item_w
            else:
                cur_row.append((item_w, color, label))
                cur_w += add_w
        if cur_row:
            rows.append(cur_row)
        box_w = max(sum(w for w, _c, _l in r) + gap_item * (len(r) - 1) for r in rows) + pad_x * 2
        box_h = row_h * len(rows)
        x0, y1 = x, bottom_y_f
        y0 = y1 - box_h
        draw.rounded_rectangle([x0, y0, x0 + box_w, y1], radius=18 * SS, fill=(10, 18, 28, 190))
        cy_row = y0
        for r in rows:
            cx = x0 + pad_x
            for w, color, label in r:
                sq_y = cy_row + (row_h - sq) / 2
                draw.rounded_rectangle([cx, sq_y, cx + sq, sq_y + sq], radius=4 * SS, fill=color)
                asc2, desc2 = font.getmetrics()
                draw.text((cx + sq + gap_sq, cy_row + (row_h - (asc2 + desc2)) / 2), label,
                          font=font, fill=(255, 255, 255, 248))
                cx += w + gap_item
            cy_row += row_h
        return (x0, y0, x0 + box_w, y1)

    def _render_poi_image(self, entry: Dict[str, Any], poi_id: str, pdata: Dict[str, Any],
                          groups: List[Dict[str, Any]], items: List[Dict[str, Any]],
                          group_key: Optional[str], item_key: Optional[str],
                          cache_id: str) -> Dict[str, Any]:
        base = self._load_base(entry)
        overlay = Image.new("RGBA", (W, W), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        f_pill = self._font(19)
        bottom_edge = W - 32 * SS

        def draw_dot(px: float, py: float, r: float, rgb: Tuple[int, int, int], diamond: bool = False) -> None:
            stroke = (12, 22, 32, 255) if _luminance(rgb) > 0.52 else (255, 255, 255, 250)
            sw = max(2, int(round(2.2 * SS)))
            # 柔和投影
            if diamond:
                od.polygon([(px, py - r - 3 * SS), (px + r + 3 * SS, py + 2 * SS),
                            (px, py + r + 5 * SS), (px - r - 3 * SS, py + 2 * SS)], fill=(0, 0, 0, 70))
                od.polygon([(px, py - r), (px + r, py), (px, py + r), (px - r, py)],
                           fill=(*rgb, 255), outline=stroke)
                # PIL polygon outline width 支持（Pillow >= 8），保险起见再画一次细描边
            else:
                od.ellipse([px - r - sw, py - r - sw + 2 * SS, px + r + sw, py + r + sw + 2 * SS],
                           fill=(0, 0, 0, 75))
                od.ellipse([px - r, py - r, px + r, py + r], fill=(*rgb, 255), outline=stroke, width=sw)

        # diamond 加粗描边用 line 补一圈，保证 Pillow 各版本一致清晰
        def draw_diamond(px: float, py: float, r: float, rgb: Tuple[int, int, int]) -> None:
            stroke = (12, 22, 32, 255) if _luminance(rgb) > 0.52 else (255, 255, 255, 250)
            pts = [(px, py - r), (px + r, py), (px, py + r), (px - r, py), (px, py - r)]
            od.polygon([(px, py - r - 4 * SS), (px + r + 4 * SS, py + 3 * SS),
                        (px, py + r + 6 * SS), (px - r - 4 * SS, py + 3 * SS)], fill=(0, 0, 0, 65))
            od.polygon(pts[:-1], fill=(*rgb, 255))
            od.line(pts, fill=stroke, width=int(2.8 * SS), joint="curve")

        if poi_id == "artifact":
            draw_items = items
            multi = len(draw_items) > 1
            for it in draw_items:
                px, py = float(it["x"]) / 100.0 * W, float(it["y"]) / 100.0 * W
                rgb = _hex_rgb("#ff3d3d" if not item_key else "#ffd54f")
                draw_dot(px, py, (10.5 if multi else 15.0) * SS, rgb)
            img = Image.alpha_composite(base, overlay)
            d = ImageDraw.Draw(img)
            label_title = "神器分布" if not item_key else f"上古神器之{items[0]['short']}"
            title = f"{entry['name']} · {label_title}"
            self._draw_header(d, img, title, "方舟助手 · 神器分布", "CrossChat 分布查询")
            # 短名标注：4 个候选方向避开已放标签
            f_lab = self._font(23 if multi else 28)
            placed: List[Tuple[float, float, float, float]] = []
            for it in draw_items:
                px, py = float(it["x"]) / 100.0 * W, float(it["y"]) / 100.0 * W
                txt = str(it["short"])
                r_pt = (10.5 if multi else 15.0) * SS
                tb = d.textbbox((0, 0), txt, font=f_lab, stroke_width=4 * SS)
                tw, th = tb[2] - tb[0], tb[3] - tb[1]
                off = r_pt + 6 * SS
                cands = [
                    (px + off, py - th / 2),
                    (px - off - tw, py - th / 2),
                    (px - tw / 2, py - off - th),
                    (px - tw / 2, py + off),
                    (px + off * 0.7, py - off * 1.4 - th),
                    (px - off * 0.7 - tw, py + off * 1.4),
                ]
                chosen = None
                for cx, cy in cands:
                    if cx < 30 * SS or cy < 150 * SS or cx + tw > W - 30 * SS or cy + th > W - 110 * SS:
                        continue
                    box = (cx - 4 * SS, cy - 3 * SS, cx + tw + 4 * SS, cy + th + 3 * SS)
                    if any(not (box[2] < b[0] or box[0] > b[2] or box[3] < b[1] or box[1] > b[3]) for b in placed):
                        continue
                    chosen = (cx, cy, box)
                    break
                if chosen is None:
                    cx, cy = cands[0]
                    box = (cx, cy, cx + tw, cy + th)
                else:
                    cx, cy, _b = chosen
                placed.append(box)
                d.text((cx - tb[0], cy - tb[1]), txt, font=f_lab, fill=(255, 255, 255, 255),
                       stroke_width=4 * SS, stroke_fill=(12, 20, 32, 245))

            total = len(pdata.get("items") or [])
            if item_key:
                it = items[0]
                left_text = f"● {it['name']}  GPS：{float(it['y']):.1f}, {float(it['x']):.1f}（纬度, 经度）"
                caption = (f"【{entry['name']} · {it['name']}】洞内位置 "
                           f"GPS {float(it['y']):.1f}, {float(it['x']):.1f}（纬度, 经度）")
            else:
                left_text = f"● {total} 处神器位置（已标中文短名 · 名单按官方 Wiki 校准）"
                brief = "、".join(f"{it['short']}({float(it['y']):.0f},{float(it['x']):.0f})" for it in items)
                caption = f"【{entry['name']} · 神器】共 {total} 处（短名(纬度,经度)）：{brief}"
            self._pill(d, (44 * SS, bottom_edge - 48 * SS), left_text, f_pill)
            self._pill(d, (W - 44 * SS, bottom_edge - 48 * SS), ATTRIBUTION_MIXED, f_pill, anchor_right=True)
            meta = {
                "kind": "res", "poi": True, "map_id": entry["id"], "map_name": entry["name"],
                "map_en": entry["en"], "res_id": poi_id,
                "name": "神器" if not item_key else items[0]["name"],
                "en": "Artifact", "title": title,
                "count": len(items), "nodes": 0, "cluster": False, "points": len(items),
                "caption": caption,
            }
            return self._finish(img, meta, cache_id, source="Wikily + ARK Wiki")

        # ---- 分组型 POI：瞭望台 / 元素矿脉 / 轨道空投 ----
        legend_items: List[Tuple[Tuple[int, int, int, int], str]] = []
        total_pts = 0
        is_watch = poi_id == "watchtower"
        for g in groups:
            rgb = _hex_rgb(g.get("color") or RESOURCE_CATALOG[poi_id]["color"])
            pts = g.get("pts") or []
            total_pts += len(pts)
            r = (11.5 if group_key else 10.5) * SS if is_watch else (11.0 if total_pts <= 50 else 9.0) * SS
            for xy in pts:
                px, py = float(xy[0]) / 100.0 * W, float(xy[1]) / 100.0 * W
                if is_watch:
                    draw_diamond(px, py, r, rgb)
                else:
                    draw_dot(px, py, r, rgb)
            g_label = str(g.get("label") or "")
            if is_watch and group_key is None:
                g_label = f"{WATCH_LEGEND_SHORT.get(g.get('key'), g_label)} {len(pts)}"
            else:
                g_label = f"{g_label} {len(pts)}"
            legend_items.append(((*rgb, 255), g_label))

        img = Image.alpha_composite(base, overlay)
        d = ImageDraw.Draw(img)
        info = RESOURCE_CATALOG[poi_id]
        if is_watch:
            subtitle_parts = " / ".join(f"{WATCH_LEGEND_SHORT.get(g.get('key'), '')}{len(g.get('pts') or [])}" for g in groups)
            if group_key:
                g0 = groups[0]
                gname = str(g0.get("label") or "瞭望台")
                alias_note = "（即冰川瞭望台）" if group_key == "glacier" else ""
                title = f"{entry['name']} · {gname}"
                caption = f"【{entry['name']} · {gname}】{sum(len(g['pts']) for g in groups)} 处{gname}{alias_note}（龙国专属传送锚点）"
            else:
                title = f"{entry['name']} · 全部瞭望台"
                caption = (f"【{entry['name']} · 瞭望台】全部 {total_pts} 处（{subtitle_parts}，"
                           "火山=右下 / 森林=左下 / 雪山即冰川=左上）")
        else:
            title = f"{entry['name']} · {info['name']}"
            if poi_id == "orbital-drop":
                caption = f"【{entry['name']} · 轨道空投】共 {total_pts} 处轨道空投刷新点（已按官方 Wiki 核对，剔除错位假点）"
            elif entry["id"] == "dragontopia":
                caption = f"【{entry['name']} · 元素矿脉】共 {total_pts} 处（简单 {len(groups[0]['pts'])} + 困难 {len(groups[1]['pts'])}；龙国没有轨道空投，第三方标为空投的实为矿脉）"
            elif entry["id"] == "extinction":
                caption = f"【{entry['name']} · 元素矿脉】共 {total_pts} 处可刷矿脉位置（38 处与轨道空投共用 + 3 处纯矿脉，分色见左下）"
            else:
                caption = f"【{entry['name']} · 元素矿脉】共 {total_pts} 处元素矿脉点（星耀与轨道空投共用 Therokis 火山岛事件点）"

        self._draw_header(d, img, title, f"方舟助手 · {info['name']}", "CrossChat 分布查询")
        # 图例框（底部对齐 bottom_edge）
        self._legend_box(d, 44 * SS, bottom_edge, legend_items, f_pill)
        self._pill(d, (W - 44 * SS, bottom_edge - 48 * SS), ATTRIBUTION_POI, f_pill, anchor_right=True)
        meta = {
            "kind": "res", "poi": True, "map_id": entry["id"], "map_name": entry["name"],
            "map_en": entry["en"], "res_id": poi_id, "name": info["name"], "en": info["en"],
            "title": title, "count": total_pts, "nodes": 0, "cluster": False, "points": total_pts,
            "caption": caption,
        }
        return self._finish(img, meta, cache_id, source="ARK Wiki / 游戏解包" if entry["id"] == "dragontopia" else "ARK Wiki")

    # ------------------------------------------------------------ 资源分布图
    def _render_resource_image(self, entry: Dict[str, Any], rid: str, info: Dict[str, Any],
                               points: List[List[float]], cache_id: str) -> Dict[str, Any]:
        base = self._load_base(entry)
        overlay = Image.new("RGBA", (W, W), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)

        node_total = sum(n for _x, _y, n in points)
        cluster = node_total > 0 and any(n > 0 for _x, _y, n in points)
        fill_rgb = _hex_rgb(info.get("color", "#ffffff"))
        # 浅色点用深描边，深色点用白描边，保证在任意底图上都看得清
        if _luminance(fill_rgb) > 0.52:
            stroke = (12, 22, 32, 255)
        else:
            stroke = (255, 255, 255, 245)
        fill = (fill_rgb[0], fill_rgb[1], fill_rgb[2], 250)
        stroke_w = max(1, int(round(1.9 * SS)))
        ordered = sorted(points, key=lambda p: p[2], reverse=cluster)
        for x, y, n in ordered:
            px, py = x / 100.0 * W, y / 100.0 * W
            if cluster:
                r = max(5.6, min(13.6, 1.7 * math.sqrt(max(1, n)))) * SS
            else:
                r = 7.4 * SS
            od.ellipse([px - r - stroke_w, py - r - stroke_w + 2 * SS * 0.6,
                        px + r + stroke_w, py + r + stroke_w + 2 * SS * 0.6], fill=(0, 0, 0, 40))
            od.ellipse([px - r, py - r, px + r, py + r], fill=fill, outline=stroke, width=stroke_w)

        img = Image.alpha_composite(base, overlay)
        d = ImageDraw.Draw(img)
        title = f"{entry['name']} · {info['name']}"
        self._draw_header(d, img, title, "方舟助手 · 资源分布", "CrossChat 资源查询")
        f_pill = self._font(19)
        py = W - 74 * SS
        if cluster:
            left_text = f"● {len(points)} 处矿簇 · 约 {node_total:,} 个节点（圆点越大越密集）"
        else:
            left_text = f"● {len(points)} 处刷新点"
        self._pill(d, (44 * SS, py), left_text, f_pill)
        self._pill(d, (W - 44 * SS, py), ATTRIBUTION, f_pill, anchor_right=True)

        # 群消息里只发一行摘要（个人 QQ 号做不出可点击换图，就不再附带换图/同图命令）
        caption = (f"【{entry['name']} · {info['name']}】" +
                   (f"{len(points)} 处矿簇 · 约 {node_total} 个节点" if cluster else f"{len(points)} 处刷新点"))
        meta = {
            "kind": "res", "map_id": entry["id"], "map_name": entry["name"], "map_en": entry["en"],
            "res_id": rid, "name": info["name"], "en": info["en"], "title": title,
            "count": len(points), "nodes": node_total, "cluster": cluster,
            "points": len(points), "caption": caption.strip(),
        }
        return self._finish(img, meta, cache_id)

    # ------------------------------------------------------------ 刷龙密度图
    @staticmethod
    def _spawn_weights(groups: List[Dict[str, Any]], target: str, n: int) -> List[List[float]]:
        """按刷新组权重 f、刷新条目概率 c、物种占比 c、覆盖面积，估算每个格子的刷新强度。"""
        sc = [[0.0] * n for _ in range(n)]
        tgt = str(target or "").strip().lower()
        for g in groups:
            p = 0.0
            for e in g.get("e") or []:
                sub = 0.0
                for s in e.get("s") or []:
                    if isinstance(s, (list, tuple)) and len(s) >= 2 and str(s[0]).strip().lower() == tgt:
                        try:
                            sub += float(s[1] or 0)
                        except (TypeError, ValueError):
                            pass
                try:
                    p += float(e.get("c") or 0) * sub
                except (TypeError, ValueError):
                    pass
            if p <= 0:
                continue
            p *= 1.0
            for region in g.get("s") or []:
                try:
                    f = float(region.get("f") or 0)
                except (TypeError, ValueError):
                    f = 0.0
                if f <= 0:
                    continue
                for rect in region.get("l") or []:
                    if not (isinstance(rect, (list, tuple)) and len(rect) >= 4):
                        continue
                    try:
                        x1, y1, x2, y2 = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
                    except (TypeError, ValueError):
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
                                row[i] += f * p * ox * oy
        return sc

    def _render_spawn_image(self, entry: Dict[str, Any], target: str, groups: List[Dict[str, Any]],
                            cache_id: str) -> Dict[str, Any]:
        n = SPAWN_GRID
        sp_species = entry.get("_spawn_species")
        if sp_species is not None:
            info = sp_species.get(target)
            if not isinstance(info, dict) or not info.get("cells"):
                raise ValueError(f"{entry['name']} 没有「{target}」的刷新数据")
            sc = [[0.0] * n for _ in range(n)]
            for cell in info.get("cells") or []:
                try:
                    j, i, v = int(cell[0]), int(cell[1]), float(cell[2])
                except (TypeError, ValueError, IndexError):
                    continue
                if 0 <= j < n and 0 <= i < n and v > 0:
                    sc[j][i] = v
        else:
            sc = self._spawn_weights(groups, target, n)
        positives = sorted(v for row in sc for v in row if v > 0)
        if not positives:
            raise ValueError(f"{entry['name']} 没有「{target}」的刷新数据")

        def q(p: float) -> float:
            return positives[min(len(positives) - 1, int(len(positives) * p))]

        hi_cut, mid_cut, low_cut = q(0.70), q(0.52), q(0.30)
        base = self._load_base(entry)
        overlay = Image.new("RGBA", (W, W), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        cell = W / n
        counts = {"high": 0, "mid": 0, "low": 0}
        for j in range(n):
            row = sc[j]
            for i in range(n):
                v = row[i]
                if v < low_cut:
                    continue
                level = "high" if v >= hi_cut else ("mid" if v >= mid_cut else "low")
                counts[level] += 1
                gap = (3.0 if level == "low" else 1.15) * SS
                x0, y0 = i * cell + gap / 2, j * cell + gap / 2
                x1, y1 = (i + 1) * cell - gap / 2, (j + 1) * cell - gap / 2
                od.rounded_rectangle([x0, y0, x1, y1], radius=2 * SS, fill=SPAWN_COLORS[level])

        img = Image.alpha_composite(base, overlay)
        d = ImageDraw.Draw(img)
        label = self.display_species(target)
        title = f"{entry['name']} · {label}"
        self._draw_header(d, img, title, "方舟助手 · 刷龙分布", "红多 · 橙中 · 绿少")
        f_pill = self._font(19)
        py = W - 74 * SS
        legend = [(SPAWN_COLORS["high"], "刷新最多"), (SPAWN_COLORS["mid"], "中等"), (SPAWN_COLORS["low"], "少量刷新")]
        self._legend_pill(d, (44 * SS, py), legend, f_pill)
        self._pill(d, (W - 44 * SS, py), "数据：Wikily · 刷新权重估算", f_pill, anchor_right=True)

        # 群消息里只发一行摘要
        caption = (f"【{entry['name']} · {label}】刷新密度：红 {counts['high']} 格（最多） / "
                   f"橙 {counts['mid']} 格（中等） / 绿 {counts['low']} 格（少量）")
        meta = {
            "kind": "spawn", "map_id": entry["id"], "map_name": entry["name"], "map_en": entry["en"],
            "res_id": "spawn:" + re.sub(r"[^a-z0-9]+", "-", target.lower()).strip("-"),
            "target": target, "name": label, "en": label, "title": title,
            "count": sum(counts.values()), "nodes": 0, "cluster": False,
            "grid": n, "density": counts, "points": sum(counts.values()),
            "caption": caption,
        }
        return self._finish(img, meta, cache_id)

    # -------------------------------------------------------------- 状态汇总
    def web_info(self) -> Dict[str, Any]:
        """给管理面板用的目录信息（不含大图）。"""
        maps = []
        for m in self.maps:
            maps.append({
                "id": m["id"], "name": m["name"], "en": m["en"],
                "resources": [{"id": r["id"], "name": r["name"], "en": r["en"], "points": r["points"],
                               "nodes": r["nodes"], "color": r["color"]} for r in self.resource_rows(m["id"])],
                "spawn_count": len(self._species_items(m["id"])),
                "spawn_top": [{"en": it["en"], "name": self.display_species(it["en"])}
                              for it in self._species_items(m["id"])],
            })
        return {
            "available": self.available,
            "reason": self.unavailable_reason,
            "maps": maps,
            "cache": self.cache_list(),
            "logs": list(self.logs),
            "stats": {"maps": len(self.maps), "cache": len(self._cache)},
        }
