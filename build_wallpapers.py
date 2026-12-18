"""影像馆图片库构建脚本。

按「Commons 分类」精确抓取各国天文机构 / 国家夜景合集的高清实拍图
（>=1920px 宽），落到 E:\\行星音乐\\影像图片\\<专辑id>\\ 下，附 info.json
记录图注、作者、许可、原页面链接，断网也能轮换。

分类找不到时回退到全文搜索 + 标题白名单正则，避免「FAST」被搜成 fast food。

用法：
    python build_wallpapers.py             # 全部专辑，每辑补到 10 张
    python build_wallpapers.py org-china   # 只补某个专辑
    python build_wallpapers.py report      # 只打印当前库存
"""

from __future__ import annotations

import io
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(r"E:\行星音乐\影像图片")
LOG = ROOT / "_build.log"

API = "https://commons.wikimedia.org/w/api.php"
UA = "VoyagerWallpaper/1.0 (personal desktop app; +https://voyager.local; contact: local@localhost)"
HEADERS = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}

PER_ALBUM = 14
MIN_W = 1920
DOWNLOAD_W = 2560
THUMB_W = 720

# Wikimedia 会限流：全局节流 + 429 退避重试
_LOCK = threading.Lock()
_LAST = [0.0]
MIN_GAP = 0.8


def _throttle(gap: float = MIN_GAP) -> None:
    with _LOCK:
        now = time.time()
        wait = _LAST[0] + gap - now
        if wait > 0:
            time.sleep(wait)
        _LAST[0] = time.time()


def fetch(session: requests.Session, url: str, params: dict | None = None,
          timeout: int = 40, tries: int = 5, gap: float = MIN_GAP) -> requests.Response | None:
    """带节流与 429/5xx 退避的 GET。"""
    for attempt in range(tries):
        _throttle(gap)
        try:
            resp = session.get(url, params=params, timeout=timeout)
        except requests.RequestException as exc:
            if attempt == tries - 1:
                log(f"  ! 网络错误 {str(exc)[:70]}")
                return None
            time.sleep(2 + attempt * 2)
            continue
        if resp.status_code == 200:
            return resp
        if resp.status_code in (429, 503, 502, 504):
            back = 4 + attempt * 5
            log(f"  ~ 限流 {resp.status_code}，等 {back}s 重试")
            time.sleep(back)
            continue
        if attempt == tries - 1:
            log(f"  ! HTTP {resp.status_code} {url[-50:]}")
        return None
    return None

BAD = re.compile(
    r"(logo|poster|chart|infographic|diagram|schematic|illustration|drawing|sketch|cutaway|"
    r"annotated|blueprint|animation|simulation|collage|screenshot|map\b|planisphere|"
    r"star chart|sky chart|constellation map|emblem|seal|stamp|coin|coat of arms|flag\b|"
    r"portrait|selfie|group photo|crew photo|press conference|ceremony|signing|ribbon|"
    r"exhibit|museum|laboratory|clean ?room|1:[0-9]|panoramio|"
    r"icon\b|template|banner|header|billboard|timeline|graph\b|"
    r"brochure|book cover|magazine|newspaper|manuscript|document\b|plaque|signboard|"
    r"entrance|platform of|parking|office|gate\b|door\b|corridor|toilet|"
    r"scaffold|excavator|worker|ladder|interior|indoor|"
    r"ambassador|tours?\b|delegation|minister|director general|chief executive|"
    r"handshake|award|opening|interview|conference|seminar|lecture|workshop|"
    r"attn editors|releases|release of|3d model|model of|on display|smithsonian|planetarium|"
    r"people|visitors|tourists|astronaut|engineer|technician|curator|hologram|mock-?up|"
    r"test vehicle|control room|console|researchers|scientists|students|school|"
    r"press|media|reporter|journalist|panel|briefing|screenshot of|"
    r"headquarters|hq\b|building|facade|street|city|town|skyline|skytree|tower|hotel|"
    r"shop|mall|restaurant|airport|harbour|harbor|port of|bridge|park\b|garden|"
    r"coaster|amusement|ferris|festival|fireworks|neon|illumination|light show|"
    r"crane|traffic|road|carpark|picnic|fest|christmas|santa)",
    re.I,
)
# 只有带这些词的标题才像「天文实景」，用来抵消上面的宽泛否决
GOOD = re.compile(
    r"(telescope|observatory|dome|antenna|dishes|dish\b|array|milky way|night sky|star trail|"
    r"starry|aurora|nebula|galaxy|astro|radio|VLT|ALMA|space|nebula|pillars|deep field)",
    re.I,
)
SKY = re.compile(
    r"(night|sky|star|milky|aurora|astro|telescope|observatory|dome|galaxy|nebula|dusk|twilight|sunset|horizon)",
    re.I,
)

ALBUMS = [
    # ---------------- 天文机构 ----------------
    {
        "id": "org-china", "kind": "org", "name": "中国 · 国家天文台", "country": "中国",
        "site": "https://nao.cas.cn/",
        "cats": ["Five-hundred-meter Aperture Spherical Telescope", "Xinglong Station",
                 "Large Sky Area Multi-Object Fibre Spectroscopic Telescope",
                 "Large High Altitude Air Shower Observatory", "Nanshan Radio Telescope",
                 "National Astronomical Observatories of China"],
        "must": r"(FAST|Five[- ]hundred|Tianyan|Xinglong|LAMOST|LHAASO|Nanshan|Miyun|Delingsha|Lijiang|NAOC|National Astronomical Observatories)",
        "queries": ["FAST radio telescope night", "Five-hundred-meter Aperture Spherical Telescope",
                    "LAMOST telescope dome", "Nanshan radio telescope", "Lijiang observatory",
                    "Miyun radio telescope"],
    },
    {
        "id": "org-nasa", "kind": "org", "name": "美国 · NASA", "country": "美国",
        "site": "https://images.nasa.gov/",
        "cats": ["Hubble Space Telescope", "James Webb Space Telescope",
                 "Deep Space Network", "Goddard Space Flight Center",
                 "Hubble Space Telescope images"],
        "must": r"(Hubble|Webb|NASA|Deep Space Network|Goldstone|Goddard|JPL|nebula|galaxy|supernova)",
        "queries": ["Hubble Space Telescope", "James Webb Space Telescope", "Goldstone antenna"],
    },
    {
        "id": "org-eso", "kind": "org", "name": "欧洲 · ESO", "country": "欧洲",
        "site": "https://www.eso.org/public/images/",
        "cats": ["Paranal Observatory", "Very Large Telescope", "Atacama Large Millimeter Array",
                 "La Silla Observatory", "European Southern Observatory", "Cerro Armazones"],
        "must": r"(ESO|Paranal|VLT|Very Large Telescope|ALMA|La Silla|Extremely Large|Atacama|Garching|Armazones)",
        "queries": ["Paranal Observatory", "ALMA antennas", "La Silla Observatory"],
    },
    {
        "id": "org-esa-hubble", "kind": "org", "name": "欧洲 · ESA / 哈勃", "country": "欧洲",
        "cats": ["Hubble Space Telescope images", "Ariane 5", "European Space Agency"],
        "must": r"(Hubble|ESA|European Space Agency|Ariane|Kourou|ESTEC|nebula|Nebula|galaxy|Carina|Pillars|Helix|cosmic)",
        "queries": ["Hubble nebula", "Carina Nebula", "Pillars of Creation",
                    "Hubble spiral galaxy", "Helix Nebula", "Ariane 5 launch"],
    },
    {
        "id": "org-naoj", "kind": "org", "name": "日本 · 国立天文台", "country": "日本",
        "cats": ["Subaru Telescope", "Nobeyama Radio Observatory",
                 "National Astronomical Observatory of Japan",
                 "Okayama Astrophysical Observatory", "Mizusawa VLBI Observatory"],
        "must": r"(Subaru|Nobeyama|NAOJ|Mitaka|Okayama|Mizusawa|Chikurin|National Astronomical Observatory of Japan)",
        "queries": ["Subaru Telescope", "Nobeyama radio observatory", "NAOJ Mitaka"],
    },
    {
        "id": "org-uk", "kind": "org", "name": "英国 · 皇家天文台", "country": "英国",
        "cats": ["Royal Observatory, Greenwich", "Jodrell Bank Observatory",
                 "Herstmonceux Castle", "Mullard Radio Astronomy Observatory",
                 "Royal Observatory, Edinburgh"],
        "must": r"(Greenwich|Jodrell|Lovell|Royal Observatory|Herstmonceux|Mullard|Edinburgh)",
        "queries": ["Royal Observatory Greenwich", "Jodrell Bank Lovell Telescope"],
    },
    {
        "id": "org-au", "kind": "org", "name": "澳大利亚 · CSIRO", "country": "澳大利亚",
        "cats": ["Parkes Observatory", "Australia Telescope Compact Array",
                 "Siding Spring Observatory", "Australian Square Kilometre Array Pathfinder",
                 "Mount Stromlo Observatory", "Murchison Radio-astronomy Observatory"],
        "must": r"(Parkes|Compact Array|Siding Spring|Murchison|ASKAP|Stromlo|Australia Telescope|Narrabri|CSIRO)",
        "queries": ["Parkes Observatory", "Australia Telescope Compact Array", "Siding Spring Observatory"],
    },
    {
        "id": "org-de", "kind": "org", "name": "德国 · 马普天文研究所", "country": "德国",
        "cats": ["Effelsberg Radio Telescope", "Max Planck Institute for Astronomy",
                 "Calar Alto Observatory", "Wendelstein Observatory", "Hamburger Sternwarte"],
        "must": r"(Effelsberg|Max Planck|MPIA|Calar Alto|Wendelstein|Sternwarte|Heidelberg)",
        "queries": ["Effelsberg radio telescope", "Calar Alto Observatory", "Wendelstein"],
    },
    # ---------------- 影像册（按国家） ----------------
    {
        "id": "col-china", "kind": "collection", "name": "影像册 · 中国", "country": "中国",
        "site": "",
        "cats": ["Night sky in China", "Milky Way in China", "Astronomy in China"],
        "must": r"(China|Chinese|Tibet|Xinjiang|Yunnan|Guizhou|Gansu|Inner Mongolia|Great Wall|Huangshan|Sichuan|Qinghai)",
        "queries": ["Milky Way China night", "star trails China", "Tibet night sky"],
    },
    {
        "id": "col-usa", "kind": "collection", "name": "影像册 · 美国", "country": "美国",
        "site": "",
        "cats": ["Night sky in the United States", "Milky Way in the United States",
                 "Night sky in Utah", "Night sky in California"],
        "must": r"(Utah|Yosemite|Mauna Kea|Death Valley|Arizona|New Mexico|California|Nevada|Colorado|Texas|Oregon|Washington|United States|USA|Hawaii|Alaska)",
        "queries": ["Milky Way Utah desert", "Yosemite night sky", "Death Valley night sky"],
    },
    {
        "id": "col-japan", "kind": "collection", "name": "影像册 · 日本", "country": "日本",
        "site": "",
        "cats": ["Night sky in Japan", "Milky Way in Japan", "Astronomy in Japan", "Mount Fuji at night"],
        "must": r"(Japan|Japanese|Fuji|Hokkaido|Okinawa|Nagano|Kyoto|Honshu|Shikoku|Kyushu|Sounkyo)",
        "queries": ["Japan milky way night sky", "Mount Fuji night sky", "Hokkaido starry night",
                    "Okinawa night sky", "Japan star trail"],
    },
    {
        "id": "col-chile", "kind": "collection", "name": "影像册 · 智利", "country": "智利",
        "site": "",
        "cats": ["Night sky in Chile", "Milky Way in Chile", "Atacama Desert"],
        "must": r"(Chile|Chilean|Atacama|Paranal|Antofagasta|Elqui|Andes|Santiago)",
        "queries": ["Atacama desert night sky", "Chile milky way", "Atacama star trails"],
    },
    {
        "id": "col-namibia", "kind": "collection", "name": "影像册 · 纳米比亚", "country": "纳米比亚",
        "site": "",
        "cats": ["Night sky in Namibia", "Milky Way in Namibia", "Namib Desert", "NamibRand Nature Reserve"],
        "must": r"(Namibia|Namib|Sossusvlei|Tivoli|Windhoek|Damaraland|Etosha|NamibRand)",
        "queries": ["Namibia night sky milky way", "Namib desert night", "Namibia telescope HESS",
                    "Sossusvlei night sky", "NamibRand night"],
    },
    {
        "id": "col-australia", "kind": "collection", "name": "影像册 · 澳大利亚", "country": "澳大利亚",
        "site": "",
        "cats": ["Night sky in Australia", "Milky Way in Australia", "Astronomy in Australia"],
        "must": r"(Australia|Australian|Uluru|Outback|Tasmania|Queensland|Ayers|Sydney|Victoria|New South Wales|Western Australia)",
        "queries": ["Australia night sky milky way", "Uluru starry night", "Outback star trails"],
    },
]


def log(msg: str) -> None:
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    try:
        ROOT.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def clean_title(raw: str) -> str:
    name = raw.replace("File:", "").replace("_", " ")
    name = re.sub(r"\.(jpg|jpeg|png|tif|tiff|webp|gif)$", "", name, flags=re.I)
    name = re.sub(r"\s*\((?:ann|potw|eso|heic|pia|nhq|iss|art|cropped|edit|large)[^)]*\)\s*$", "", name, flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" -–—")
    return name[:110]


def strip_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = txt.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", txt).strip()


def _collect_pages(payload: dict) -> list[dict]:
    pages = ((payload.get("query") or {}).get("pages") or {})
    out = []
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        title = page.get("title") or ""
        w = int(info.get("width") or 0)
        h = int(info.get("height") or 0)
        thumb = info.get("thumburl") or info.get("url") or ""
        if not thumb or w < MIN_W or not h:
            continue
        if re.search(r"\.(webm|ogv|ogg|gif|svg)$", title, re.I):
            continue
        ratio = w / h
        if ratio < 1.15 or ratio > 2.8:
            continue
        out.append({
            "key": title,
            "title": clean_title(title),
            "url": thumb,
            "page": info.get("descriptionurl") or "",
            "w": w, "h": h,
            "meta": info.get("extmetadata") or {},
            "source": "",
        })
    out.sort(key=lambda it: it["w"], reverse=True)
    return out


def find_categories(session: requests.Session, term: str, n: int = 6) -> list[str]:
    params = {
        "action": "query", "format": "json", "list": "search",
        "srnamespace": "14", "srlimit": str(n), "srsearch": term,
    }
    try:
        resp = fetch(session, API, params=params, timeout=25)
        if resp is None:
            return []
        hits = ((resp.json().get("query") or {}).get("search") or [])
    except Exception as exc:
        log(f"  ! 找分类失败 {term}: {exc}")
        return []
    return [h["title"] for h in hits if str(h.get("title", "")).startswith("Category:")]


def cat_files(session: requests.Session, cat: str, limit: int = 100, depth: int = 1) -> list[dict]:
    """取分类下的文件；depth>0 时顺带下钻一层子分类。"""
    params = {
        "action": "query", "format": "json",
        "generator": "categorymembers", "gcmtitle": cat, "gcmtype": "file|subcat",
        "gcmlimit": str(limit),
        "prop": "imageinfo", "iiprop": "url|size|extmetadata",
        "iiurlwidth": str(DOWNLOAD_W),
    }
    try:
        resp = fetch(session, API, params=params, timeout=30)
        if resp is None:
            return []
        data = resp.json()
    except Exception as exc:
        log(f"  ! 取分类失败 {cat}: {exc}")
        return []

    out = _collect_pages(data)
    for item in out:
        item["source"] = cat

    if depth > 0:
        pages = ((data.get("query") or {}).get("pages") or {})
        subs = [p.get("title") for p in pages.values()
                if p.get("ns") == 14 and p.get("title")]
        for sub in subs[:8]:
            try:
                extra = cat_files(session, sub, limit=60, depth=depth - 1)
            except Exception:
                continue
            out.extend(extra)
    return out


def text_search(session: requests.Session, query: str, limit: int = 40) -> list[dict]:
    params = {
        "action": "query", "format": "json",
        "generator": "search", "gsrnamespace": "6", "gsrlimit": str(limit),
        "gsrsearch": f"filetype:bitmap {query}",
        "prop": "imageinfo", "iiprop": "url|size|extmetadata",
        "iiurlwidth": str(DOWNLOAD_W),
    }
    try:
        resp = fetch(session, API, params=params, timeout=25)
        if resp is None:
            return []
        data = resp.json()
    except Exception as exc:
        log(f"  ! 搜索失败 {query}: {exc}")
        return []
    return _collect_pages(data)


def save_image(session: requests.Session, url: str, dest: Path, thumb: Path) -> bool:
    try:
        resp = fetch(session, url, timeout=90, tries=4, gap=0.5)
        if resp is None:
            return False
        im = Image.open(io.BytesIO(resp.content))
        im.load()
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        if im.width > DOWNLOAD_W:
            im = im.resize((DOWNLOAD_W, int(im.height * DOWNLOAD_W / im.width)), Image.LANCZOS)
        im.save(dest, "JPEG", quality=90, optimize=True, progressive=True)
        th = im.copy()
        th.thumbnail((THUMB_W, THUMB_W * 2), Image.LANCZOS)
        th.save(thumb, "JPEG", quality=82, optimize=True)
        return True
    except Exception as exc:
        log(f"  ! 下载失败 {url[-50:]}: {exc}")
        return False


def build_album(session: requests.Session, album: dict, used: set[str]) -> int:
    folder = ROOT / album["id"]
    thumbs = folder / "thumb"
    folder.mkdir(parents=True, exist_ok=True)
    thumbs.mkdir(parents=True, exist_ok=True)
    info_path = folder / "info.json"

    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception:
        info = {}
    items = info.get("items") or []
    for it in items:
        if it.get("key"):
            used.add(it["key"])
    have = {it.get("file") for it in items}

    must = re.compile(album["must"])          # 大小写敏感：FAST 就是 FAST
    need_sky = album["kind"] == "collection"

    def accept(cand: dict) -> bool:
        title = cand["title"]
        if cand["key"] in used:
            return False
        if BAD.search(title) and not GOOD.search(title):
            return False
        if need_sky:
            return bool(SKY.search(title)) and bool(must.search(title))
        return bool(must.search(title)) or bool(GOOD.search(title))

    def take(cands: list[dict], label: str) -> int:
        room = PER_ALBUM - len(items)
        if room <= 0:
            return 0
        picked: list[dict] = []
        seen_keys = set()
        for cand in cands:
            if len(picked) >= room:
                break
            if cand["key"] in seen_keys or not accept(cand):
                continue
            seen_keys.add(cand["key"])
            picked.append(cand)
        if not picked:
            return 0

        base = len(items) + 1
        jobs = []
        for i, cand in enumerate(picked):
            slot = base + i
            jobs.append((cand, folder / f"{slot:03d}.jpg", thumbs / f"{slot:03d}.jpg"))

        got = 0
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {pool.submit(save_image, session, c["url"], d, t): (c, d, t) for c, d, t in jobs}
            for fut in as_completed(futures):
                cand, dest, thumb = futures[fut]
                try:
                    ok = fut.result()
                except Exception:
                    ok = False
                if not ok:
                    continue
                meta = cand["meta"]
                items.append({
                    "file": dest.name,
                    "thumb": f"thumb/{thumb.name}",
                    "title": cand["title"],
                    "credit": strip_html((meta.get("Artist") or {}).get("value", ""))[:80] or "Wikimedia Commons",
                    "license": strip_html((meta.get("LicenseShortName") or {}).get("value", "")) or "Wikimedia Commons",
                    "date": strip_html((meta.get("DateTimeOriginal") or {}).get("value", ""))[:32],
                    "link": cand["page"],
                    "w": cand["w"], "h": cand["h"],
                    "source": cand.get("source", ""),
                    "key": cand["key"],
                })
                used.add(cand["key"])
                have.add(dest.name)
                got += 1
                log(f"    + {dest.name} {cand['w']}x{cand['h']} {cand['title'][:50]}")
        return got

    log(f"[{album['id']}] 已有 {len(items)} 张")

    # 第一优先：维基「精选图片 / 优质图片」，人工筛过的实拍，质量最稳
    for gate in ('incategory:"Featured pictures on Wikimedia Commons"',
                 'incategory:"Quality images"'):
        for q in album.get("queries", [])[:3]:
            if len(items) >= PER_ALBUM:
                break
            bunch = text_search(session, f"{gate} {q}")
            got = take(bunch, q)
            log(f"  · {gate[11:26]} {q} → 候选 {len(bunch)}，收 {got}")

    for term in album.get("cats", []):
        if len(items) >= PER_ALBUM:
            break
        cats = find_categories(session, term)
        if not cats:
            continue
        for cat in cats[:2]:
            if len(items) >= PER_ALBUM:
                break
            bunch = cat_files(session, cat)
            got = take(bunch, cat)
            log(f"  · {cat} → 候选 {len(bunch)}，收 {got}")
            time.sleep(0.15)

    if len(items) < PER_ALBUM:
        for q in album.get("queries", []):
            if len(items) >= PER_ALBUM:
                break
            bunch = text_search(session, q)
            got = take(bunch, q)
            log(f"  · 搜索 {q} → 候选 {len(bunch)}，收 {got}")
            time.sleep(0.2)

    # 重新编号，保证 01..N 连续
    items.sort(key=lambda it: it["file"])
    for idx, it in enumerate(items, 1):
        old_main = folder / it["file"]
        old_thumb = thumbs / it["file"]
        new_name = f"{idx:02d}.jpg"
        if old_main.name != new_name:
            target = folder / new_name
            if old_main.exists() and not target.exists():
                old_main.replace(target)
                if old_thumb.exists():
                    old_thumb.replace(thumbs / new_name)
                it["file"] = new_name
                it["thumb"] = f"thumb/{new_name}"
        else:
            it["thumb"] = f"thumb/{new_name}"

    payload = {
        "id": album["id"],
        "kind": album["kind"],
        "name": album["name"],
        "country": album.get("country", ""),
        "site": album.get("site", ""),
        "updated_at": int(time.time()),
        "items": items,
    }
    tmp = folder / "info.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(info_path)
    return len(items)


def report() -> None:
    total = 0
    for album in ALBUMS:
        try:
            info = json.loads((ROOT / album["id"] / "info.json").read_text(encoding="utf-8"))
            n = len(info.get("items") or [])
        except Exception:
            n = 0
        total += n
        print(f"{album['id']:>15}  {n:>2}  {album['name']}")
    print(f"{'合计':>15}  {total:>2}")


def main() -> None:
    if sys.argv[1:2] == ["report"]:
        report()
        return
    only = sys.argv[1:] or []
    ROOT.mkdir(parents=True, exist_ok=True)
    log("=== 开始构建影像库 ===")
    session = requests.Session()
    session.headers.update(HEADERS)
    used: set[str] = set()

    for album in ALBUMS:
        try:
            info = json.loads((ROOT / album["id"] / "info.json").read_text(encoding="utf-8"))
            for it in info.get("items") or []:
                if it.get("key"):
                    used.add(it["key"])
        except Exception:
            continue

    total = 0
    for album in ALBUMS:
        if only and album["id"] not in only:
            continue
        n = build_album(session, album, used)
        total += n
        log(f"[{album['id']}] 完成 {n}/{PER_ALBUM}")

    log(f"=== 结束，共 {total} 张 ===")


if __name__ == "__main__":
    main()