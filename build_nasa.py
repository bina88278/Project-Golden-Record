"""从 NASA images API 补天文影像（公有领域，无 429 限流）。

用法：
  python build_nasa.py                 # 按默认任务补 hubble / nasa / china
  python build_nasa.py org-esa-hubble  # 只补指定相册
相册目录结构与 build_wallpapers.py 一致（info.json + NN.jpg + thumb/NN.jpg）。
"""
from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(r"E:\行星音乐\影像图片")
UA = {"User-Agent": "Mozilla/5.0 VoyagerWallpaper/1.0 (personal desktop app)"}
API = "https://images-api.nasa.gov/search"

WIDTH = 2560
THUMB = 720
MIN_W = 1400

JOBS = {
    "org-esa-hubble": ([
        "Hubble nebula", "Hubble galaxy", "Hubble deep field",
        "Hubble star cluster", "James Webb nebula", "James Webb galaxy",
    ], 14),
    "org-nasa": ([
        "nebula", "galaxy", "milky way", "star formation", "supernova remnant",
    ], 14),
    "org-china": ([
        "FAST telescope", "China space observatory", "Chang'e", "Tiangong",
    ], 10),
}


def get_json(params: dict):
    for _ in range(3):
        try:
            r = requests.get(API, params=params, headers=UA, timeout=70)
            if r.ok:
                return r.json()
        except Exception as exc:  # noqa: BLE001
            print("  ! json", type(exc).__name__)
        time.sleep(3)
    return None


def pick_link(links):
    for tag in ("~large", "~orig", "~medium", "~small"):
        for url in links:
            if tag in url and url.lower().endswith((".jpg", ".jpeg", ".png")):
                return url
    return None


def download(url):
    for _ in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=90)
            if r.ok and len(r.content) > 120000:
                return r.content
        except Exception as exc:  # noqa: BLE001
            print("  ! dl", type(exc).__name__)
        time.sleep(2)
    return None


def save(album, data, title, credit, date, link):
    folder = ROOT / album
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    items = info.get("items") or []
    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:  # noqa: BLE001
        return False
    if im.width < MIN_W:
        return False
    if im.width > WIDTH:
        im = im.resize((WIDTH, int(im.height * WIDTH / im.width)), Image.LANCZOS)

    n = len(items) + 1
    while (folder / ("%02d.jpg" % n)).exists():
        n += 1
    name = "%02d.jpg" % n
    im.save(folder / name, "JPEG", quality=90, optimize=True)
    thumb = im.copy()
    thumb.thumbnail((THUMB, THUMB * 3), Image.LANCZOS)
    thumb.save(folder / "thumb" / name, "JPEG", quality=86, optimize=True)

    items.append({
        "file": name,
        "thumb": "thumb/" + name,
        "title": title,
        "credit": credit,
        "license": "NASA (public domain)",
        "date": date,
        "link": link,
        "w": im.width,
        "h": im.height,
        "source": "nasa",
        "key": link,
    })
    info["items"] = items
    (folder / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print("   +", album, name, im.size, title[:60])
    return True


def run(album, queries, need):
    folder = ROOT / album
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    have = len(info.get("items") or [])
    if have >= need:
        print(album, "已满", have)
        return
    for query in queries:
        if have >= need:
            break
        data = get_json({"q": query, "media_type": "image", "page_size": "20"})
        if not data:
            continue
        for item in data.get("collection", {}).get("items", []):
            if have >= need:
                break
            meta = (item.get("data") or [{}])[0]
            links = [l.get("href") for l in (item.get("links") or []) if l.get("href")]
            url = pick_link(links)
            if not url:
                continue
            title = (meta.get("title") or "").strip()[:110]
            if len(title) < 6:
                continue
            nasa_id = meta.get("nasa_id") or ""
            blob = download(url)
            if not blob:
                continue
            if save(album, blob, title,
                    "NASA / " + (meta.get("center") or "").strip(),
                    (meta.get("date_created") or "")[:10],
                    ("https://images.nasa.gov/details/" + nasa_id) if nasa_id else ""):
                have += 1
    print(album, "->", have)


def main():
    targets = sys.argv[1:] or list(JOBS)
    for album in targets:
        if album not in JOBS:
            print("skip", album)
            continue
        queries, need = JOBS[album]
        run(album, queries, need)


if __name__ == "__main__":
    main()