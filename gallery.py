"""主页影像 · 官方天文机构相册

gallery_allowlist.json 是唯一展示来源。每张图片必须先人工核对官方来源页和图片本身；
动态图库或缓存中的新条目不会自动显示。机构结果仍按 12 小时缓存到 gallery_cache/。
"""

from __future__ import annotations

import gzip
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "gallery_cache")
ALLOWLIST_FILE = os.path.join(HERE, "gallery_allowlist.json")
TTL = 12 * 3600

ORGS = [
    {"id": "china", "name": "中国 · 国家天文台", "label": "国家天文台", "site": "https://nao.cas.cn/"},
    {"id": "nasa", "name": "美国 · NASA", "label": "NASA", "site": "https://images.nasa.gov/"},
    {"id": "eso", "name": "欧洲 · ESO", "label": "ESO", "site": "https://www.eso.org/public/images/"},
    {"id": "hubble", "name": "欧洲 · ESA / 哈勃", "label": "ESA/Hubble", "site": "https://esahubble.org/images/"},
    {"id": "naoj", "name": "日本 · 国立天文台", "label": "国立天文台", "site": "https://www.nao.ac.jp/gallery/"},
]
ORG_MAP = {o["id"]: o for o in ORGS}

# 只要实景照片：命中这些词一律丢掉
BAD_TITLE = re.compile(
    r"artist|concept|illustration|artwork|impression|rendering|render\b|"
    r"diagram|schematic|chart|graph|infographic|logo|icon|symbol|emblem|"
    r"\bmap\b|poster|cartoon|drawing|sketch|painting|screenshot|animation|"
    r"cutaway|simulation|mock|model of|cg\b|"
    r"newsletter|banner|header|wallpaper pack|calendar|timeline|"
    r"portrait|people|person|team\b|group photo|staff|crew posing|"
    r"meeting|conference|workshop|seminar|lecture|ceremony|signing|"
    r"agreement|award|prize|medal|interview|students?|school|children|visitors|"
    r"press|media day|open day|tour\b|tourism|selfie|"
    # 日文里偏「文献扫描 / 版面」的词
    r"暦|文書|資料|画像|ポスター|表紙|年表|図版|パンフレット|ちらし",
    re.I,
)


def _fetch(url: str, timeout: float = 20.0) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def _fetch_json(url: str, timeout: float = 20.0):
    return json.loads(_fetch(url, timeout))


def _ok(title: str) -> bool:
    return not BAD_TITLE.search(title or "")


def _item(url: str, full: str, title: str, label: str, link: str, kind: str = "", w: int = 0, h: int = 0) -> dict:
    return {
        "url": url,
        "full": full or url,
        "w": w,
        "h": h,
        "title": re.sub(r"\s+", " ", (title or "").strip())[:120],
        "label": label,
        "link": link,
        "kind": kind,
    }


# ---------------------------------------------------------------- NASA
NASA_QUERIES = ["nebula", "galaxy", "observatory dome", "radio telescope", "milky way", "star cluster"]


def fetch_nasa(limit: int = 30) -> list[dict]:
    out, seen = [], set()
    for q in NASA_QUERIES:
        if len(out) >= limit:
            break
        url = (
            "https://images-api.nasa.gov/search?media_type=image&page_size=12&q="
            + urllib.parse.quote(q)
        )
        try:
            data = _fetch_json(url)
        except Exception:
            continue
        items = ((data or {}).get("collection") or {}).get("items") or []
        for it in items:
            meta = (it.get("data") or [{}])[0]
            title = meta.get("title") or ""
            href = ((it.get("links") or [{}])[0] or {}).get("href") or ""
            nasa_id = meta.get("nasa_id") or ""
            if not href or not nasa_id or not _ok(title) or nasa_id in seen:
                continue
            seen.add(nasa_id)
            mid = re.sub(r"~(thumb|small|medium|large|orig)\.[a-z]+$", "", href)
            grid = mid + "~medium.jpg"
            full = mid + "~large.jpg"
            out.append(
                _item(grid, full, title, "NASA",
                      "https://images.nasa.gov/details/" + urllib.parse.quote(nasa_id), "space")
            )
            if len(out) >= limit:
                break
    return out


# ---------------------------------------------------------------- ESO
def fetch_eso(limit: int = 30) -> list[dict]:
    xml = _fetch("https://www.eso.org/public/images/feed/")
    out = []
    for block in re.findall(r"<item>(.*?)</item>", xml, re.S):
        t = re.search(r"<title>(.*?)</title>", block, re.S)
        l = re.search(r"<link>(.*?)</link>", block, re.S)
        e = re.search(r'url="([^"]+)"', block)
        title = re.sub(r"<!\[CDATA\[|\]\]>", "", t.group(1)).strip() if t else ""
        if not e or not _ok(title):
            continue
        enc = e.group(1).strip()
        out.append(
            _item(enc, enc.replace("/screen/", "/large/"), title, "ESO",
                  l.group(1).strip() if l else "", "space")
        )
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- ESA / Hubble
def fetch_hubble(limit: int = 30) -> list[dict]:
    xml = _fetch("https://esahubble.org/images/feed/")
    out = []
    for block in re.findall(r"<item>(.*?)</item>", xml, re.S):
        t = re.search(r"<title>(.*?)</title>", block, re.S)
        l = re.search(r"<link>(.*?)</link>", block, re.S)
        e = re.search(r'url="([^"]+)"', block)
        title = re.sub(r"<!\[CDATA\[|\]\]>", "", t.group(1)).strip() if t else ""
        if not e or not _ok(title):
            continue
        enc = e.group(1).strip()
        out.append(
            _item(enc, enc.replace("/screen/", "/large/"), title, "ESA/Hubble",
                  l.group(1).strip() if l else "", "space")
        )
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- 日本国立天文台
def fetch_naoj(limit: int = 24) -> list[dict]:
    html = _fetch("https://www.nao.ac.jp/gallery/weekly/")
    pages, seen = [], set()
    for u in re.findall(r'href="(/gallery/weekly/[^"#]+\.html)"', html):
        if u in seen:
            continue
        seen.add(u)
        pages.append(u)
    out = []
    for p in pages:
        if len(out) >= limit:
            break
        page_url = "https://www.nao.ac.jp" + p
        try:
            page = _fetch(page_url)
        except Exception:
            continue
        t = re.search(r"<title>(.*?)</title>", page, re.S)
        title = re.sub(r"\s+", " ", t.group(1)).strip() if t else ""
        title = title.split("｜")[0].split("|")[0]
        title = re.sub(r"^\d{4}年\d{1,2}月\d{1,2}日\s*", "", title)
        if not _ok(title):
            continue
        big = re.findall(r'href="(/contents/gallery/[^"]+-2000\.jpe?g)"', page)
        mid = re.findall(r'src="(/contents/gallery/[^"]+-940\.jpe?g)"', page) or big
        if not mid or not big:
            continue
        out.append(
            _item("https://www.nao.ac.jp" + mid[0], "https://www.nao.ac.jp" + big[0],
                  title, "国立天文台", page_url, "station")
        )
    return out


# ---------------------------------------------------------------- 中国国家天文台：只显示人工审核记录
def fetch_china(limit: int = 24) -> list[dict]:
    return _load_allowlist().get("china", [])[:limit]


PROVIDERS = {
    "china": fetch_china,
    "nasa": fetch_nasa,
    "eso": fetch_eso,
    "hubble": fetch_hubble,
    "naoj": fetch_naoj,
}


def _load_allowlist() -> dict[str, list[dict]]:
    """Read manually reviewed photos; a missing or invalid file fails closed."""
    try:
        with open(ALLOWLIST_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}

    allowed: dict[str, list[dict]] = {}
    required = ("id", "url", "full", "title", "label", "link")
    for org_id, items in raw.items():
        if org_id not in ORG_MAP or not isinstance(items, list):
            continue
        clean = []
        seen = set()
        for item in items:
            if not isinstance(item, dict) or not all(item.get(key) for key in required):
                continue
            link = str(item["link"]).strip()
            source_host = urllib.parse.urlparse(link).hostname or ""
            org_host = urllib.parse.urlparse(ORG_MAP[org_id]["site"]).hostname or ""
            if not link.startswith("https://") or not (source_host == org_host or source_host.endswith("." + org_host)):
                continue
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            clean.append({
                "id": str(item["id"]),
                "url": str(item["url"]),
                "full": str(item["full"]),
                "w": int(item.get("w") or 0),
                "h": int(item.get("h") or 0),
                "title": re.sub(r"\s+", " ", str(item["title"]).strip())[:120],
                "label": str(item["label"]),
                "link": link,
                "kind": str(item.get("kind") or ""),
                "credit": str(item.get("credit") or item["label"]),
            })
        allowed[org_id] = clean
    return allowed


def _approved_items(org_id: str, items: list[dict]) -> list[dict]:
    approved = _load_allowlist().get(org_id, [])
    by_link = {item["link"]: item for item in approved}
    if not items:
        return list(approved)
    out, seen = [], set()
    for item in items:
        link = (item or {}).get("link") or ""
        record = by_link.get(link)
        if record and record["id"] not in seen:
            out.append(record)
            seen.add(record["id"])
    return out


# ---------------------------------------------------------------- 缓存与对外
_lock = threading.Lock()
_mem: dict[str, dict] = {}
_busy: set[str] = set()


def _cache_path(org_id: str) -> str:
    return os.path.join(CACHE_DIR, f"org_{org_id}.json")


def _read_cache(org_id: str):
    try:
        with open(_cache_path(org_id), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data["items"] = _approved_items(org_id, data.get("items") or [])
        if data.get("items"):
            return data
    except Exception:
        pass
    return None


def _write_cache(org_id: str, data: dict) -> None:
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_path(org_id) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _cache_path(org_id))
    except Exception:
        pass


def _refresh(org_id: str) -> dict:
    org = ORG_MAP.get(org_id)
    if not org:
        return {"org": org_id, "items": []}
    items = _approved_items(org_id, [])
    data = {"org": org_id, "org_name": org["name"], "items": items, "fetched_at": int(time.time())}
    if items:
        _write_cache(org_id, data)
    return data


def get_org_items(org_id: str) -> dict:
    org_id = (org_id or "").strip()
    if org_id not in ORG_MAP:
        return {"org": org_id, "items": [], "error": "unknown org"}

    cached = _mem.get(org_id)
    if cached:
        cached = dict(cached)
        cached["items"] = _approved_items(org_id, cached.get("items") or [])
        if not cached["items"]:
            cached = None
    if cached is None:
        cached = _read_cache(org_id)
    if cached and (time.time() - (cached.get("fetched_at") or 0) < TTL):
        _mem[org_id] = cached
        return cached

    with _lock:
        if org_id in _busy:
            return cached or {"org": org_id, "items": [], "fetched_at": 0}
        _busy.add(org_id)
        try:
            data = _refresh(org_id)
            if data.get("items"):
                _mem[org_id] = data
                return data
            return cached or data
        finally:
            _busy.discard(org_id)


def org_list() -> list[dict]:
    return [{"id": o["id"], "name": o["name"], "label": o["label"], "site": o["site"]} for o in ORGS]


def register_gallery_routes(app) -> None:
    from flask import jsonify, request

    @app.get("/api/gallery/orgs")
    def _gallery_orgs():  # noqa: ANN202
        return jsonify({"orgs": org_list()})

    @app.get("/api/gallery")
    def _gallery():  # noqa: ANN202
        data = get_org_items(request.args.get("org", "nasa"))
        payload = dict(data)
        payload["count"] = len(payload.get("items") or [])
        return jsonify(payload)
