"""首页「宇宙影像墙」的多来源图片聚合。

数据来自各航天机构 / 天文台的官方发布渠道：
* Wikimedia Commons 上由机构自己上传的原图（ESO、NASA、ESA、JAXA、中科院…），
  覆盖智利 ALMA/VLT、中国 FAST/羊八井/兴隆、南极中山与昆仑站、拜科努尔、
  种子岛、库鲁发射场等真实设施照片；
* NASA 官方 Images API，补充最新发布的实拍。

每次刷新随机抽取若干站点抓取，页面再从池子里随机取 5 张，因此每进来一次
看到的都是不同的真实设备图，而不会一直是星空。

缓存策略：池子 2 小时软缓存 + 写盘；过期先返回旧数据后台刷新；
首次无缓存才同步抓取；抓取失败回退旧缓存，永不 500。
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

BASE_DIR = Path(__file__).resolve().parent
CACHE_FILE = BASE_DIR / "gallery_cache.json"

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
COMMONS_FILE = "https://commons.wikimedia.org/wiki/"
NASA_API = "https://images-api.nasa.gov/search"
NASA_DETAIL = "https://images.nasa.gov/details/"

TTL_SECONDS = 2 * 3600
FETCH_TIMEOUT = 14
POOL_SIZE = 70
PICK_ITEMS = 22
ENTRIES_PER_REFRESH = 18

# Wikimedia 要求可识别的 User-Agent
COMMONS_UA = "Soundtrack-MusicApp/1.0 (personal desktop app; local single user)"
NASA_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 各机构 / 台站的检索入口。label 会显示在图片左上角
ENTRY_POOL: list[dict[str, str]] = [
    {"q": "ALMA telescope antennas Chile", "label": "欧洲南方天文台 · 阿塔卡马毫米波阵列", "kind": "telescope"},
    {"q": "Very Large Telescope Paranal", "label": "欧洲南方天文台 · 甚大望远镜", "kind": "telescope"},
    {"q": "Extremely Large Telescope construction", "label": "欧洲南方天文台 · 极大望远镜在建", "kind": "telescope"},
    {"q": "La Silla Observatory", "label": "欧洲南方天文台 · 拉西拉台站", "kind": "telescope"},
    {"q": "FAST Five-hundred-meter Aperture Spherical Telescope", "label": "中国 · 五百米球面射电望远镜", "kind": "telescope"},
    {"q": "LHAASO cosmic ray observatory", "label": "中国 · 高海拔宇宙线观测站", "kind": "telescope"},
    {"q": "Yangbajing cosmic ray", "label": "中国 · 羊八井观测站", "kind": "telescope"},
    {"q": "Xinglong Observatory telescope", "label": "中国 · 兴隆观测站", "kind": "telescope"},
    {"q": "Zhongshan Station Antarctica building", "label": "中国 · 南极中山站", "kind": "station"},
    {"q": "Kunlun Station Antarctica dome", "label": "中国 · 南极昆仑站", "kind": "station"},
    {"q": "Gemini Observatory telescope", "label": "美国 · 双子座天文台", "kind": "telescope"},
    {"q": "Keck Observatory dome Mauna Kea", "label": "美国 · 凯克天文台", "kind": "telescope"},
    {"q": "VLT Unit Telescope dome Paranal", "label": "欧洲南方天文台 · 甚大望远镜圆顶", "kind": "telescope"},
    {"q": "Baikonur Cosmodrome Soyuz", "label": "俄罗斯 · 拜科努尔发射场", "kind": "launch"},
    {"q": "Plesetsk Cosmodrome", "label": "俄罗斯 · 普列谢茨克", "kind": "launch"},
    {"q": "Tanegashima Space Center", "label": "日本 · 种子岛宇宙中心", "kind": "launch"},
    {"q": "Usuda Deep Space Center", "label": "日本 · 臼田深空测控站", "kind": "antenna"},
    {"q": "Guiana Space Centre Ariane", "label": "欧洲航天局 · 库鲁发射场", "kind": "launch"},
    {"q": "Satish Dhawan Space Centre", "label": "印度 · 萨蒂什达万航天中心", "kind": "launch"},
    {"q": "Arecibo Observatory radio telescope", "label": "美国 · 阿雷西博", "kind": "telescope"},
    {"q": "MeerKAT radio telescope", "label": "南非 · MeerKAT", "kind": "telescope"},
    {"q": "Effelsberg radio telescope", "label": "德国 · 埃费尔斯贝格", "kind": "telescope"},
    {"q": "Giant Metrewave Radio Telescope", "label": "印度 · GMRT", "kind": "telescope"},
    {"q": "Square Kilometre Array telescope", "label": "国际 · 平方公里阵列", "kind": "telescope"},
    {"q": "James Webb Space Telescope mirror", "label": "美国航天局 · 韦布望远镜", "kind": "spacecraft"},
    {"q": "Voyager spacecraft", "label": "美国航天局 · 旅行者号", "kind": "spacecraft"},
    {"q": "Perseverance rover", "label": "美国航天局 · 毅力号火星车", "kind": "spacecraft"},
    {"q": "Chang'e lunar probe", "label": "中国 · 嫦娥探测器", "kind": "spacecraft"},
    {"q": "Hayabusa2 spacecraft", "label": "日本 · 隼鸟2号", "kind": "spacecraft"},
    {"q": "Mars Express spacecraft", "label": "欧洲航天局 · 火星快车", "kind": "spacecraft"},
    {"q": "Hubble Space Telescope assembly", "label": "美国航天局 · 哈勃望远镜", "kind": "spacecraft"},
    {"q": "Deep Space Network antenna", "label": "美国航天局 · 深空测控网", "kind": "antenna"},
    {"q": "BepiColombo spacecraft", "label": "欧洲与日本 · 贝皮科伦坡探测器", "kind": "spacecraft"},
    {"q": "rocket assembly building launch pad", "label": "发射工位", "kind": "launch"},
]

# NASA Images API 的补充查询：设备实拍优先，避免全是星空
NASA_QUERIES = (
    "nebula Hubble",
    "galaxy deep field",
    "star cluster",
    "aurora from space",
    "antenna deep space network",
    "launch pad rocket",
)

# 底图专用：从地球拍的星空 + 天文台/望远镜/天线，只要实拍、分辨率够 1080p 以上
BACKDROP_QUERIES = (
    "Paranal Observatory night sky",
    "Very Large Telescope laser guide star night",
    "ALMA antennas night sky",
    "La Silla Observatory night",
    "observatory milky way night sky",
    "Mauna Kea observatory night",
    "Teide observatory night sky",
    "radio telescope night sky stars",
    "star trails observatory dome",
)
BACKDROP_MIN_W = 1920
BACKDROP_TTL = 12 * 3600
BACKDROP_CACHE = BASE_DIR / "backdrop_cache.json"

SKIP_TITLE = re.compile(
    r"(logo|poster|chart|infographic|graphic\b|patch|badge|banner|"
    r"certificate|invitation|ticket|map\b|signage|diagram|schematic|"
    r"composition|montage|comparison|illustration|concept|artwork|artist|"
    r"rendering|render\b|blueprint|sketch|drawing|cutaway|annotated|"
    r"visualization|emblem|seal|stamp|coin|timeline|graph\b|"
    r"360|panorama|panoramio|animation|simulation|collage|screenshot|"
    r"stamp|banknote|model kit|toy|"
    r"\bmenu\b|dinner|banquet|buffet|reception|ceremony|gala|restaurant|"
    r"cupcake|\bcake\b|meal\b|cocktail|table setting|press conference|"
    r"conference|workshop|meeting|signing|group photo|portrait|selfie|"
    r"\bsign\b|placard|billboard|network|flowchart|panel\b|control room|"
    r"mock-?up|press\b|interview|award|handshake|speech|"
    r"\bpeople\b|person|portrait|\bman\b|\bwoman\b|crew member|technician|"
    r"worker|engineer\b|sailor|officer|soldier|crowd|audience|"
    r"layout|site plan|\bplan\b|notice|board\b|indoor|laboratory|clean ?room|"
    r"scale model|model of|maquette|\bmodels?\b|replica|1:[0-9]|"
    r"museum|display case|exhibit|collection|relic|memorial|plaque|"
    r"artist'?s impression|impression|crop of|derivative|retouched|"
    r"colou?rized|cg artwork|digital art|fan art|"
    r"trajectory|\bplot\b|\bchart\b|axes|axis|coordinate|"
    r"orbit diagram|ground ?track|light ?curve|spectrum|spectra|"
    r"table\b|list of|template|icon\b|symbol|arrow|"
    r"leadership|ambassador|delegation|official visit|panel discussion|"
    r"\bvisit\b|\btour\b|tram\b|carioca|viagem|delegates|dignit|"
    r"sky chart|star chart|star map|constellation|planisphere|celestial map|astronomical map|constellations|"
    r"landing site|landing region|landing area|mosaic|orthomosaic|"
    r"topograph|geologic|geological|hillshade|\bdem\b|\blroc\b|\blro\b|"
    r"radar image|sar image|global map|surface map|"
    r"crew|team\b|members?\b|scientist|researcher|student|staff|"
    r"standing|smiling|posing|face\b|headshot|kneel|seated)",
    re.IGNORECASE,
)
# 维基分类里出现这些词，基本就是室内 / 人物 / 展板照，不是我们要的实拍外景
BAD_CATEGORY = re.compile(
    r"(interiors?|indoor|gymnas|basketball|volleyball|cafeterias?|dining rooms?|"
    r"bedrooms?|corridors?|laborator(y|ies)|clean ?rooms?|"
    r"people|persons|portraits|men\b|women\b|human|faces|selfies|"
    r"exhibitions?|museums?|displays?|signage|logos|diagrams|charts|plots|maps|"
    r"models? of|replicas?|posters?|screenshots?)",
    re.IGNORECASE,
)
# 形如 "... en"、"... zh" 的通常是翻译版示意图
LANG_SUFFIX = re.compile(r"\s(?:en|zh|fr|de|es|it|ja|ru|ko|pt|ar|hi|id|pl|tr)$", re.IGNORECASE)
CODE_SUFFIX = re.compile(r"\s*\((?:ann|potw|eso|heic|pia|nhq|iss|art)[^)]*\)\s*$", re.IGNORECASE)

logger = logging.getLogger("gallery_feed")

_lock = threading.Lock()
_mem: dict[str, Any] = {"ts": 0.0, "items": []}
_refreshing = False
_rotate = 0


# ---------------------------------------------------------------- utils

def _clean_title(raw: str) -> str:
    name = raw.replace("File:", "").replace("_", " ")
    name = re.sub(r"\.(jpg|jpeg|png|tif|tiff|webp|gif)$", "", name, flags=re.IGNORECASE)
    name = CODE_SUFFIX.sub("", name)
    name = re.sub(r"\s+", " ", name).strip(" -–—")
    return name[:120]


def _parse_time(value: str) -> int:
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return int(datetime.strptime((value or "").strip(), fmt).timestamp())
        except (ValueError, AttributeError):
            continue
    return 0


# ---------------------------------------------------------------- providers

def _fetch_commons(entry: dict[str, str], session: requests.Session) -> list[dict[str, Any]]:
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrlimit": "8",
        "gsrsearch": f"filetype:bitmap {entry['q']}",
        "prop": "imageinfo",
        "iiprop": "url|size|extmetadata",
        "iiurlwidth": "1200",
    }
    resp = session.get(COMMONS_API, params=params, timeout=FETCH_TIMEOUT)
    resp.raise_for_status()
    pages = ((resp.json().get("query") or {}).get("pages") or {})
    out: list[dict[str, Any]] = []
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        if not info:
            continue
        width = info.get("width") or 0
        if width < 1400:  # 太小的不要，保证清晰
            continue
        title = _clean_title(page.get("title") or "")
        if not title or SKIP_TITLE.search(title) or LANG_SUFFIX.search(title):
            continue
        thumb = info.get("thumburl") or info.get("url") or ""
        full = info.get("url") or thumb
        if not thumb:
            continue
        # 只要相机拍的 JPG：图表/矢量化示意图/曲线图基本都是 png·svg·tif，一律不要
        if not re.search(r"\.jpe?g$", (full or "").split("?")[0], re.I):
            continue
        meta = info.get("extmetadata") or {}
        credit = (meta.get("Artist") or {}).get("value") or ""
        credit = re.sub(r"<[^>]+>", "", credit).strip()
        # 用维基的分类兜底：室内、球场、人物、展板这类实拍但不是我们要的
        cats = re.sub(r"<[^>]+>", " ", (meta.get("Categories") or {}).get("value") or "")
        if BAD_CATEGORY.search(cats):
            continue
        out.append(
            {
                "id": (page.get("title") or "")[:120],
                "title": title,
                "url": thumb,
                "full": full,
                "link": COMMONS_FILE + (page.get("title") or "").replace(" ", "_"),
                "label": entry["label"],
                "kind": entry.get("kind", "space"),
                "credit": credit[:60],
                "w": width,
                "h": info.get("height") or 0,
                "date": "",
                "ts": 0,
            }
        )
    random.shuffle(out)
    return out[:3]


def _fetch_backdrops() -> list[dict[str, Any]]:
    """专供高清底图：地球视角的星空 + 天文台设备实拍，宽度必须 >= 1920。"""
    session = requests.Session()
    session.headers.update({"User-Agent": COMMONS_UA, "Accept": "application/json"})
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()
    queries = list(BACKDROP_QUERIES)
    random.shuffle(queries)
    for q in queries[:5]:
        try:
            resp = session.get(
                COMMONS_API,
                params={
                    "action": "query",
                    "format": "json",
                    "generator": "search",
                    "gsrnamespace": "6",
                    "gsrlimit": "10",
                    "gsrsearch": f"filetype:bitmap {q}",
                    "prop": "imageinfo",
                    "iiprop": "url|size|extmetadata",
                    "iiurlwidth": "2400",
                },
                timeout=FETCH_TIMEOUT,
            )
            resp.raise_for_status()
            pages = ((resp.json().get("query") or {}).get("pages") or {})
        except Exception as exc:  # noqa: BLE001
            logger.warning("backdrop query %r failed: %s", q, exc)
            continue
        rows = []
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            if not info:
                continue
            w = info.get("width") or 0
            h = info.get("height") or 0
            if w < BACKDROP_MIN_W or not h:
                continue
            if (w / h) < 1.25:  # 底图要横构图，竖图铺不满
                continue
            title = _clean_title(page.get("title") or "")
            if not title or SKIP_TITLE.search(title):
                continue
            name = (page.get("title") or "").lower()
            night = bool(re.search(r"night|milky|star|sky|dusk|twilight|nocturn", name))
            gear = bool(re.search(r"observatory|telescope|antenna|vlt|alma|dome|paranal|silla|keck|vista|gemini|milky|star", name))
            score = (3 if night else 0) + (2.5 if gear else 0) + min(1.5, w / 4000.0)
            if not (night and gear):
                continue  # 只要「星空 + 天文台设备」这种真正有宇宙感的实拍
            rows.append(
                {
                    "id": (page.get("title") or "")[:120],
                    "title": title,
                    "url": info.get("thumburl") or info.get("url") or "",
                    "full": info.get("url") or "",
                    "link": COMMONS_FILE + (page.get("title") or "").replace(" ", "_"),
                    "label": "实拍 · 星空底图",
                    "kind": "telescope" if gear else "sky",
                    "credit": "Wikimedia Commons",
                    "w": w,
                    "h": h,
                    "date": "",
                    "ts": 0,
                    "_score": score,
                }
            )
        rows.sort(key=lambda r: r["_score"], reverse=True)
        for row in rows[:2]:
            if not row["url"] or re.search(r"\.tiff?\b|\.png\b", row["url"], re.I):
                continue
            title_key = re.sub(r"[^0-9a-z]+", "", re.sub(r"\([^)]*\)", "", row["title"]).lower())[:16]
            if row["id"] in seen or title_key in seen:
                continue
            seen.add(row["id"])
            seen.add(title_key)
            picked.append(row)
        if len(picked) >= 6:
            break
        time.sleep(0.7)
    for row in picked:
        row.pop("_score", None)
    return picked[:6]


def _read_backdrop_cache() -> dict[str, Any]:
    try:
        data = json.loads(BACKDROP_CACHE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return {"ts": float(data.get("ts") or 0), "items": data["items"]}
    except (OSError, ValueError):
        pass
    return {"ts": 0.0, "items": []}


def _write_backdrop_cache(ts: float, items: list[dict[str, Any]]) -> None:
    try:
        BACKDROP_CACHE.write_text(json.dumps({"ts": ts, "items": items}, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("backdrop cache write failed: %s", exc)


_bd_lock = threading.Lock()
_bd_mem: dict[str, Any] = {"ts": 0.0, "items": []}


def get_backdrops() -> list[dict[str, Any]]:
    """底图池：12 小时换一批；首次调用同步抓，之后走缓存。"""
    now = time.time()
    with _bd_lock:
        items = list(_bd_mem["items"])
        ts = _bd_mem["ts"]
    if not items:
        cached = _read_backdrop_cache()
        items, ts = cached["items"], cached["ts"]
        with _bd_lock:
            _bd_mem["ts"], _bd_mem["items"] = ts, items
    if items and (now - ts) < BACKDROP_TTL:
        return items

    def _work() -> None:
        try:
            fresh = _fetch_backdrops()
            if fresh:
                with _bd_lock:
                    _bd_mem["ts"] = time.time()
                    _bd_mem["items"] = fresh
                _write_backdrop_cache(_bd_mem["ts"], fresh)
                logger.info("backdrop refreshed: %s items", len(fresh))
        except Exception as exc:  # noqa: BLE001
            logger.warning("backdrop refresh failed: %s", exc)

    if items:
        threading.Thread(target=_work, daemon=True).start()
        return items
    _work()
    with _bd_lock:
        return list(_bd_mem["items"])


def _fetch_nasa(session: requests.Session) -> list[dict[str, Any]]:
    query = NASA_QUERIES[_rotate % len(NASA_QUERIES)]
    params = {
        "q": query,
        "media_type": "image",
        "year_start": str(datetime.now().year - 1),
        "page_size": "20",
    }
    resp = session.get(NASA_API, params=params, timeout=FETCH_TIMEOUT)
    resp.raise_for_status()
    items: list[dict[str, Any]] = []
    for raw in ((resp.json().get("collection") or {}).get("items")) or []:
        meta = (raw.get("data") or [{}])[0]
        nasa_id = (meta.get("nasa_id") or "").strip()
        title = (meta.get("title") or "").strip()
        if not nasa_id or not title or SKIP_TITLE.search(title):
            continue
        links = raw.get("links") or []
        href = (links[0].get("href") or "") if links else ""
        url = href.replace("~large.jpg", "~medium.jpg").replace("~orig.jpg", "~medium.jpg")
        if not url:
            continue
        items.append(
            {
                "id": "nasa:" + nasa_id,
                "title": title,
                "url": url,
                "full": href,
                "link": NASA_DETAIL + nasa_id,
                "label": "美国航天局 · 实拍影像",
                "kind": "spacecraft",
                "credit": "NASA",
                "w": 0,
                "h": 0,
                "date": (meta.get("date_created") or "")[:10],
                "ts": _parse_time(meta.get("date_created") or ""),
            }
        )
        if len(items) >= 4:
            break
    return items


# ---------------------------------------------------------------- pool

def _build_pool() -> list[dict[str, Any]]:
    global _rotate
    _rotate += 1

    commons = requests.Session()
    commons.headers.update({"User-Agent": COMMONS_UA, "Accept": "application/json"})
    nasa = requests.Session()
    nasa.headers.update({"User-Agent": NASA_UA, "Accept": "application/json"})

    entries = random.sample(ENTRY_POOL, min(ENTRIES_PER_REFRESH, len(ENTRY_POOL)))
    gathered: list[dict[str, Any]] = []
    for entry in entries:
        for attempt in range(2):
            try:
                gathered.extend(_fetch_commons(entry, commons))
                break
            except Exception as exc:  # noqa: BLE001 - 单个站点失败不影响整体
                logger.warning("commons entry %r failed (%s): %s", entry["label"], attempt, exc)
                if "429" in str(exc) and attempt == 0:
                    time.sleep(2.0)
                    continue
                break
        time.sleep(0.7)  # 对维基接口友好，避免限流

    try:
        gathered.extend(_fetch_nasa(nasa))
    except Exception as exc:  # noqa: BLE001
        logger.warning("nasa fetch failed: %s", exc)

    seen: set[str] = set()
    seen_titles: set[str] = set()
    pool: list[dict[str, Any]] = []
    for item in gathered:
        key = item.get("id") or item.get("url") or ""
        if not key or key in seen:
            continue
        # 同一张图的不同版本 / 同一标题的重复文件只留一个
        title_key = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (item.get("title") or "").lower())[:32]
        if title_key and title_key in seen_titles:
            continue
        seen.add(key)
        if title_key:
            seen_titles.add(title_key)
        pool.append(item)

    random.shuffle(pool)
    return pool[:POOL_SIZE]


def _read_cache() -> dict[str, Any]:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return {"ts": float(data.get("ts") or 0), "items": data["items"]}
    except (OSError, ValueError):
        pass
    return {"ts": 0.0, "items": []}


def _write_cache(ts: float, items: list[dict[str, Any]]) -> None:
    try:
        CACHE_FILE.write_text(json.dumps({"ts": ts, "items": items}, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("gallery cache write failed: %s", exc)


def _refresh(blocking: bool) -> dict[str, Any]:
    global _refreshing
    with _lock:
        if _refreshing and not blocking:
            return _mem
        _refreshing = True
    try:
        items = _build_pool()
        if items:
            ts = time.time()
            with _lock:
                _mem["ts"] = ts
                _mem["items"] = items
            _write_cache(ts, items)
            logger.info("gallery refreshed: %s items", len(items))
    except Exception as exc:  # noqa: BLE001
        logger.warning("gallery refresh failed: %s", exc)
    finally:
        with _lock:
            _refreshing = False
    return _mem


def _refresh_async() -> None:
    threading.Thread(target=_refresh, args=(False,), daemon=True).start()


def _pick(items: list[dict[str, Any]], count: int = PICK_ITEMS) -> list[dict[str, Any]]:
    """随机取图，但保证来源不重复，避免 5 张全是同一个台站。"""
    candidates = list(items)
    random.shuffle(candidates)
    picked: list[dict[str, Any]] = []
    used_labels: set[str] = set()
    for item in candidates:
        label = item.get("label") or ""
        if label in used_labels:
            continue
        used_labels.add(label)
        picked.append(item)
        if len(picked) >= count:
            break
    if len(picked) < count:  # 池子太小就允许重复来源补齐
        for item in candidates:
            if item not in picked:
                picked.append(item)
            if len(picked) >= count:
                break
    return picked


def get_items(force: bool = False) -> tuple[list[dict[str, Any]], bool]:
    now = time.time()
    with _lock:
        pool = list(_mem["items"])
        ts = _mem["ts"]

    if not pool:
        cached = _read_cache()
        with _lock:
            if not _mem["items"]:
                _mem["ts"] = cached["ts"]
                _mem["items"] = cached["items"]
        pool = list(cached["items"])
        ts = cached["ts"]

    fresh = pool and (now - ts) < TTL_SECONDS

    if fresh and not force:
        return _pick(pool), False

    if pool and not force:
        _refresh_async()
        return _pick(pool), True

    _refresh(blocking=True)
    with _lock:
        pool = list(_mem["items"])
    return _pick(pool), False


def warm_up() -> None:
    def _boot() -> None:
        try:
            cached = _read_cache()
            if cached["items"] and (time.time() - cached["ts"]) < TTL_SECONDS:
                with _lock:
                    _mem["ts"] = cached["ts"]
                    _mem["items"] = cached["items"]
                return
            _refresh(blocking=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("gallery warm up failed: %s", exc)

    threading.Thread(target=_boot, daemon=True).start()
    threading.Thread(target=get_backdrops, daemon=True).start()


def register_nasa_routes(app) -> None:
    from flask import jsonify, request

    @app.get("/api/nasa")
    def api_nasa():
        force = (request.args.get("refresh") or "").lower() in ("1", "true", "yes")
        items, stale = get_items(force=force)
        try:
            backdrops = get_backdrops()
        except Exception as exc:  # noqa: BLE001
            logger.warning("backdrops unavailable: %s", exc)
            backdrops = []
        with _lock:
            ts = _mem["ts"]
        return jsonify(
            {
                "items": items,
                "count": len(items),
                "stale": stale,
                "fetched_at": int(ts),
                "backdrops": backdrops,
            }
        )

    warm_up()