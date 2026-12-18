"""影像馆（主页壁纸）后端。

图片全部在本地：E:\\行星音乐\\影像图片\\<专辑>\\NN.jpg + thumb/NN.jpg + info.json
断网也能轮换。

对外接口：
    GET  /api/wall/albums                 专辑清单（天文机构 / 影像册 / 自定义）
    GET  /api/wall/album/<id>             某专辑的全部图片
    GET  /api/wall/img/<id>/<name>        取图（name 可为 01.jpg 或 thumb/01.jpg）
    GET  /api/wall/next?pool=collection   下一张（随机、近期不重复）
    GET  /api/wall/prev                   上一张
    POST /api/wall/pick                   {album, file} 指定用哪张
    POST /api/wall/import                 导入本地图片（base64）到「自定义」专辑
"""

from __future__ import annotations

import base64
import io
import json
import os
import random
import time
from pathlib import Path

from flask import jsonify, request, send_file
from werkzeug.utils import safe_join

WALL_ROOT = Path(r"E:\行星音乐\影像图片")
DATA_ROOT = Path(__file__).resolve().parent / "data"
HISTORY_FILE = DATA_ROOT / "wall_history.json"
CUSTOM_ID = "custom"
HISTORY_MAX = 40

# 专辑元信息（即使还没下载到图也先露出来，顺序固定）
ALBUM_META = [
    ("org-china", "org", "中国 · 国家天文台", "中国"),
    ("org-nasa", "org", "美国 · NASA", "美国"),
    ("org-eso", "org", "欧洲 · ESO", "欧洲"),
    ("org-esa-hubble", "org", "欧洲 · ESA / 哈勃", "欧洲"),
    ("org-naoj", "org", "日本 · 国立天文台", "日本"),
    ("org-uk", "org", "英国 · 皇家天文台", "英国"),
    ("org-au", "org", "澳大利亚 · CSIRO", "澳大利亚"),
    ("org-de", "org", "德国 · 马普天文研究所", "德国"),
    ("col-china", "collection", "影像册 · 中国", "中国"),
    ("col-usa", "collection", "影像册 · 美国", "美国"),
    ("col-japan", "collection", "影像册 · 日本", "日本"),
    ("col-chile", "collection", "影像册 · 智利", "智利"),
    ("col-namibia", "collection", "影像册 · 纳米比亚", "纳米比亚"),
    ("col-australia", "collection", "影像册 · 澳大利亚", "澳大利亚"),
    (CUSTOM_ID, "custom", "自定义影像", "本地"),
]
META = {a[0]: {"id": a[0], "kind": a[1], "name": a[2], "country": a[3]} for a in ALBUM_META}


# ---------------------------------------------------------------- 基础读取

def _album_info(album_id: str) -> dict:
    try:
        raw = (WALL_ROOT / album_id / "info.json").read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _img_url(album_id: str, name: str) -> str:
    """带 mtime 版本号，避免重排编号后浏览器拿旧缓存。"""
    url = f"/api/wall/img/{album_id}/{name}"
    try:
        ts = int(os.path.getmtime(WALL_ROOT / album_id / name))
    except OSError:
        ts = 0
    return f"{url}?v={ts}" if ts else url


def _norm_item(album_id: str, item: dict) -> dict:
    fname = item.get("file") or ""
    thumb = item.get("thumb") or f"thumb/{fname}"
    return {
        "album": album_id,
        "file": fname,
        "src": _img_url(album_id, fname),
        "thumb": _img_url(album_id, thumb),
        "title": item.get("title") or fname,
        "credit": item.get("credit") or "",
        "license": item.get("license") or "",
        "date": item.get("date") or "",
        "link": item.get("link") or "",
        "w": item.get("w") or 0,
        "h": item.get("h") or 0,
    }


def album_items(album_id: str) -> list[dict]:
    if album_id not in META:
        return []
    data = _album_info(album_id)
    out = []
    seen = set()
    for item in data.get("items") or []:
        fname = item.get("file")
        if not fname:
            continue
        if not (WALL_ROOT / album_id / fname).exists():
            continue
        seen.add(fname)
        out.append(_norm_item(album_id, item))

    # 手动丢进文件夹、但没写进 info.json 的图也照样列出来
    folder = WALL_ROOT / album_id
    try:
        loose = sorted(
            p.name for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
            and p.name not in seen
        )
    except OSError:
        loose = []
    for name in loose:
        stem = Path(name).stem
        thumb = folder / "thumb" / name
        out.append(_norm_item(album_id, {
            "file": name,
            "thumb": ("thumb/" + name) if thumb.exists() else name,
            "title": stem.replace("_", " "),
            "source": "local",
        }))
    return out


def album_list() -> list[dict]:
    out = []
    for album_id, kind, name, country in ALBUM_META:
        items = album_items(album_id)
        meta = META[album_id]
        out.append({
            "id": album_id,
            "kind": kind,
            "name": name,
            "country": country,
            "count": len(items),
            "cover": items[0]["thumb"] if items else "",
        })
    return out


# ---------------------------------------------------------------- 轮换历史

def _load_history() -> list[dict]:
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict) and d.get("album")]
    except Exception:
        pass
    return []


def _save_history(hist: list[dict]) -> None:
    try:
        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_FILE.write_text(json.dumps(hist[-HISTORY_MAX:], ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _all_pool(kinds: tuple[str, ...]) -> list[dict]:
    pool = []
    for album_id, kind, _name, _country in ALBUM_META:
        if kind not in kinds:
            continue
        pool.extend(album_items(album_id))
    return pool


def _current_record() -> dict | None:
    hist = _load_history()
    return hist[-1] if hist else None


def next_item(pool: str = "collection", faves: list[dict] | None = None) -> dict | None:
    if pool == "fav" and faves:
        cand = []
        for ent in faves:
            aid, f = ent.get("album"), ent.get("file")
            if not aid or not f:
                continue
            for it in album_items(aid):
                if it["file"] == f:
                    cand.append(it)
                    break
        pool_items = cand or _all_pool(("collection", "org"))
    elif pool == "all":
        pool_items = _all_pool(("collection", "org", "custom"))
    else:
        pool_items = _all_pool(("collection",))
        if not pool_items:
            pool_items = _all_pool(("org",))
    if not pool_items:
        return None

    hist = _load_history()
    recent = {(h.get("album"), h.get("file")) for h in hist[-min(len(hist), max(1, len(pool_items) - 1)):]}
    fresh = [it for it in pool_items if (it["album"], it["file"]) not in recent]
    pick = random.choice(fresh or pool_items)

    hist.append({"album": pick["album"], "file": pick["file"], "at": int(time.time())})
    _save_history(hist)
    return pick


def pick_item(album_id: str, fname: str) -> dict | None:
    for it in album_items(album_id):
        if it["file"] == fname:
            hist = _load_history()
            if hist and hist[-1].get("album") == album_id and hist[-1].get("file") == fname:
                return it
            hist.append({"album": album_id, "file": fname, "at": int(time.time())})
            _save_history(hist)
            return it
    return None


# ---------------------------------------------------------------- 路由

def register_wall_routes(app) -> None:
    @app.get("/api/wall/albums")
    def wall_albums():
        return jsonify({"albums": album_list()})

    @app.get("/api/wall/album/<album_id>")
    def wall_album(album_id):
        items = album_items(album_id)
        meta = META.get(album_id, {"id": album_id, "name": album_id, "kind": "unknown", "country": ""})
        data = _album_info(album_id)
        return jsonify({
            "id": album_id,
            "name": meta["name"],
            "kind": meta["kind"],
            "country": meta["country"],
            "site": data.get("site") or "",
            "count": len(items),
            "items": items,
        })

    @app.get("/api/wall/img/<album_id>/<path:name>")
    def wall_img(album_id, name):
        if album_id not in META:
            return ("", 404)
        target = safe_join(str(WALL_ROOT / album_id), name)
        if not target or not os.path.isfile(target):
            return ("", 404)
        resp = send_file(target, mimetype="image/jpeg", conditional=True)
        resp.headers["Cache-Control"] = "no-cache, max-age=0"
        return resp

    @app.get("/api/wall/next")
    def wall_next():
        pool = request.args.get("pool") or "collection"
        faves = []
        raw = request.args.get("faves") or ""
        if raw:
            try:
                faves = json.loads(raw)
            except Exception:
                faves = []
        item = next_item(pool, faves if isinstance(faves, list) else None)
        if not item:
            return jsonify({"ok": False, "error": "还没有可用影像，请先到影像馆下载图片"}), 404
        return jsonify({"ok": True, "item": item})

    @app.get("/api/wall/prev")
    def wall_prev():
        hist = _load_history()
        if len(hist) < 2:
            item = _current_record()
            if not item:
                return jsonify({"ok": False, "error": "没有上一张"}), 404
            for it in album_items(item["album"]):
                if it["file"] == item["file"]:
                    return jsonify({"ok": True, "item": it})
            return jsonify({"ok": False, "error": "没有上一张"}), 404
        hist.pop()
        prev = hist[-1]
        _save_history(hist)
        for it in album_items(prev["album"]):
            if it["file"] == prev["file"]:
                return jsonify({"ok": True, "item": it})
        return jsonify({"ok": False, "error": "上一张已不可用"}), 404

    @app.post("/api/wall/pick")
    def wall_pick():
        data = request.get_json(silent=True) or {}
        album_id = str(data.get("album") or "")
        fname = str(data.get("file") or "")
        item = pick_item(album_id, fname)
        if not item:
            return jsonify({"ok": False, "error": "图片不存在"}), 404
        return jsonify({"ok": True, "item": item})

    @app.post("/api/wall/import")
    def wall_import():
        data = request.get_json(silent=True) or {}
        b64 = data.get("data") or ""
        if "," in b64[:120]:
            b64 = b64.split(",", 1)[1]
        if not b64:
            return jsonify({"ok": False, "error": "没有图片数据"}), 400
        try:
            raw = base64.b64decode(b64)
        except Exception:
            return jsonify({"ok": False, "error": "图片数据损坏"}), 400
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(raw))
            im.load()
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            if im.width > 2560:
                im = im.resize((2560, int(im.height * 2560 / im.width)), Image.LANCZOS)
        except Exception:
            return jsonify({"ok": False, "error": "无法识别这张图片"}), 400

        folder = WALL_ROOT / CUSTOM_ID
        thumbs = folder / "thumb"
        folder.mkdir(parents=True, exist_ok=True)
        thumbs.mkdir(parents=True, exist_ok=True)
        info = _album_info(CUSTOM_ID)
        items = info.get("items") or []
        n = len(items) + 1
        fname = f"{n:02d}.jpg"
        while (folder / fname).exists():
            n += 1
            fname = f"{n:02d}.jpg"
        im.save(folder / fname, "JPEG", quality=92, optimize=True, progressive=True)
        th = im.copy()
        th.thumbnail((720, 1440), Image.LANCZOS)
        th.save(thumbs / fname, "JPEG", quality=82, optimize=True)

        title = str(data.get("name") or fname)[:110]
        items.append({
            "file": fname,
            "thumb": f"thumb/{fname}",
            "title": title,
            "credit": "本地导入",
            "license": "本地文件",
            "date": time.strftime("%Y-%m-%d"),
            "link": "",
            "w": im.width,
            "h": im.height,
        })
        payload = {
            "id": CUSTOM_ID, "kind": "custom", "name": "自定义影像",
            "country": "本地", "site": "", "updated_at": int(time.time()), "items": items,
        }
        (folder / "info.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return jsonify({"ok": True, "item": _norm_item(CUSTOM_ID, items[-1])})