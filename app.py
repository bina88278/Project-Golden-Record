from __future__ import annotations

import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from pathlib import Path
from queue import Empty, Queue
from typing import Any
from urllib.parse import quote, urlparse

import requests
from flask import Flask, Response, jsonify, request, send_file, send_from_directory


# 资源目录：源码运行时就是本文件所在目录；打包成 exe 后是 _internal
RESOURCE_DIR = Path(__file__).resolve().parent
# 数据目录：打包后写在 exe 同级，保证可写、卸载不丢数据
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = RESOURCE_DIR

STATIC_DIR = RESOURCE_DIR / "static"
DOWNLOAD_DIR = BASE_DIR / "downloads"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

# 下载落地位置：优先环境变量 VOYAGER_MUSIC_DIR，其次 E:\行星音乐，都不可用时退回程序目录
MUSIC_ROOT_PREFERRED = Path(os.environ.get("VOYAGER_MUSIC_DIR") or "E:/行星音乐")
PLAYLIST_FILE = BASE_DIR / "data" / "playlist.json"
PLAYLIST_FILE.parent.mkdir(parents=True, exist_ok=True)


def _music_root() -> Path:
    candidate = MUSIC_ROOT_PREFERRED
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return candidate
    except OSError:
        fallback = BASE_DIR / "行星音乐"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


MUSIC_ROOT = _music_root()
MUSIC_SONG_DIR = MUSIC_ROOT / "歌曲"
MUSIC_ALBUM_DIR = MUSIC_ROOT / "专辑"
MUSIC_LYRIC_DIR = MUSIC_ROOT / "歌词"
# 播放过一半的曲子自动留一份本地副本，下次点同一首直接播，不用再解析
MUSIC_CACHE_DIR = MUSIC_ROOT / "缓存歌曲文件"
# 主页搜索栏下方滚动的主题词，一行一句，放在这个文件夹里的 .txt
MUSIC_THEME_DIR = MUSIC_ROOT / "主题词"
for _folder in (MUSIC_SONG_DIR, MUSIC_ALBUM_DIR, MUSIC_LYRIC_DIR, MUSIC_CACHE_DIR, MUSIC_THEME_DIR):
    try:
        _folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("soundtrack")

SOURCES = (
    {"id": "MiguMusicClient", "label": "咪咕音乐", "short": "Migu", "default": True},
    {"id": "NeteaseMusicClient", "label": "网易云音乐", "short": "Netease", "default": False},
    {"id": "KuwoMusicClient", "label": "酷我音乐", "short": "Kuwo", "default": True},
    {"id": "QQMusicClient", "label": "QQ音乐", "short": "QQ", "default": False},
)
SOURCE_BY_ID = {source["id"]: source for source in SOURCES}
LOSSLESS_EXTS = {"flac", "wav", "alac", "ape", "wv", "tta", "dsf", "dff"}
AUDIO_TYPES = {
    "mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4",
    "mp4": "audio/mp4", "aac": "audio/aac", "ogg": "audio/ogg",
    "opus": "audio/ogg", "wav": "audio/wav", "ape": "audio/ape",
    "wma": "audio/x-ms-wma", "aiff": "audio/aiff",
}

app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False

from nasa_feed import register_nasa_routes  # noqa: E402  (NASA 首页图片流)
from gallery import register_gallery_routes  # noqa: E402  (人工审核的机构相册)
from wallpapers import register_wall_routes  # noqa: E402  (影像馆：本地壁纸库)

register_nasa_routes(app)
register_gallery_routes(app)
register_wall_routes(app)

_tracks: dict[str, dict[str, Any]] = {}
_tracks_lock = threading.RLock()
_downloads: dict[str, dict[str, Any]] = {}
_downloads_lock = threading.RLock()
_search_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="music-search")
_download_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="music-download")
_netease_parser_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="netease-parser")
_netease_song_pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="netease-song")


class _QuietProgress:
    """musicdl progress placeholder that never renders a terminal UI."""

    def add_task(self, *args: Any, **kwargs: Any) -> int:
        return 0

    def update(self, *args: Any, **kwargs: Any) -> None:
        return None

    def advance(self, *args: Any, **kwargs: Any) -> None:
        return None

    def __getattr__(self, _name: str) -> Any:
        return lambda *args, **kwargs: None


def _new_music_client(source_id: str):
    # musicdl's import-time logger can fail when its per-user log folder is
    # inaccessible. Keep that package side effect inside this app directory.
    import platformdirs

    platformdirs.user_log_dir = lambda appname=None, appauthor=None, **kwargs: str(BASE_DIR / ".musicdl-logs")
    original_file_handler = logging.FileHandler
    logging.FileHandler = lambda *args, **kwargs: logging.NullHandler()
    try:
        from musicdl import musicdl
    finally:
        logging.FileHandler = original_file_handler

    config = {
        source_id: {
            "search_size_per_source": 15,
            "search_size_per_page": 15,
            # The host already has a working system network route. musicdl's
            # free-proxy auto-discovery often returns dead proxies, causing
            # its request helpers to return None for otherwise reachable APIs.
            "auto_set_proxies": False,
            "disable_print": True,
            "work_dir": str(BASE_DIR / "musicdl_outputs"),
        }
    }
    if source_id == "QQMusicClient":
        config[source_id]["use_encrypted_endpoint"] = True
    client = musicdl.MusicClient(
        music_sources=[source_id],
        init_music_clients_cfg=config,
    ).music_clients[source_id]
    _bind_session_timeout(client)
    return client


def _bind_session_timeout(client: Any, timeout: tuple[float, float] = (5, 12)) -> None:
    """musicdl 的第三方解析接口没有设超时，碰上挂掉的节点会一直吊着连接，
    这里给它的 session 兜一个默认超时，让失败变成"十秒内失败"而不是"永远不返回"。"""
    for attr in ("session", "sessionobj", "_session"):
        sess = getattr(client, attr, None)
        if sess is None or not hasattr(sess, "request"):
            continue
        if getattr(sess, "_lx_timeout_bound", False):
            return
        original = sess.request

        def request(*args: Any, __original=original, **kwargs: Any):
            kwargs.setdefault("timeout", timeout)
            return __original(*args, **kwargs)

        try:
            sess.request = request
            sess._lx_timeout_bound = True
        except Exception:
            pass
        return


def _headers_for(track: dict[str, Any]) -> dict[str, str]:
    client = track["client"]
    song = track["song"]
    headers: dict[str, str] = {}
    headers.update(getattr(client, "default_download_headers", {}) or {})
    headers.update(getattr(song, "default_download_headers", {}) or {})
    return headers


def _cookies_for(track: dict[str, Any]) -> dict[str, Any]:
    client = track["client"]
    song = track["song"]
    cookies: dict[str, Any] = {}
    cookies.update(getattr(client, "default_download_cookies", {}) or {})
    cookies.update(getattr(song, "default_download_cookies", {}) or {})
    return cookies


_PLAY_TAG_RE = re.compile(r"累积播放\s*([\d.]+)\s*([wW万]?)\s*至\s*([\d.]+)\s*([wW万]?)")


def _tag_number(value: str, unit: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if unit in ("w", "W", "万"):
        number *= 10000
    return number


def _play_heat(song: Any, rank: int) -> int:
    """热度分：以音源返回名次为主（各音源都是按热度排的），
    音源自带的「累计播放」标签只用来给同名的不同版本做同分优先级。"""
    raw = getattr(song, "raw_data", {}) or {}
    search = raw.get("search") if isinstance(raw, dict) else None
    tags = (search or {}).get("tags") if isinstance(search, dict) else None
    tag_value = 0.0
    for tag in tags or []:
        match = _PLAY_TAG_RE.search(str(tag))
        if match:
            tag_value = max(tag_value, _tag_number(match.group(3), match.group(4)))
    tag_part = min(9999, int(tag_value // 1000)) if tag_value > 0 else 0
    rank_score = max(0, 100 - max(rank, 0))
    return rank_score * 10_000_000 + tag_part


# 歌名里的翻唱/改编记号：同档位内，这些东西排到原版后面
_COVER_TITLE_RE = re.compile(
    r"原唱|翻唱|伴奏|纯音乐|钢琴|吉他|女声|男声|童声|DJ|dj|铃声|片段|高潮|remix|Remix|REMIX|"
    r"[Cc]over|COVER|抖音|慢摇|8D|8d|电音|加速|降调|升调|卡拉|OK版|Live版|清唱|混音"
)


def _track_payload(song: Any, source: dict[str, Any], client: Any, rank: int = 0) -> tuple[str, dict[str, Any]]:
    token = secrets.token_urlsafe(24)
    ext = str(getattr(song, "ext", "") or "mp3").lower().lstrip(".")
    lyric = getattr(song, "lyric", "")
    payload = {
        "token": token,
        "source": source["short"],
        "source_label": source["label"],
        "song_name": str(getattr(song, "song_name", "") or "未知歌曲"),
        "singers": str(getattr(song, "singers", "") or "未知歌手"),
        "album": str(getattr(song, "album", "") or ""),
        "ext": ext,
        "file_size": str(getattr(song, "file_size", "") or ""),
        "duration": str(getattr(song, "duration", "") or ""),
        "cover_url": str(getattr(song, "cover_url", "") or ""),
        "has_lyric": bool(lyric and str(lyric).strip().upper() != "NULL"),
        "lossless": ext in LOSSLESS_EXTS,
        "hot": _play_heat(song, rank),
        # 排序档位：QQ/网易云是「热度权威源」，它们的结果排前面，其余来源跟在后面
        "tier": 3 if source["id"] == "QQMusicClient" else (2 if source["id"] == "NeteaseMusicClient" else 1),
        # 歌名里带「原唱/翻唱/伴奏/女声/DJ/钢琴…」的多半是翻唱改编，同档内排到原版后面
        "cover": bool(_COVER_TITLE_RE.search(str(getattr(song, "song_name", "") or ""))),
    }
    with _tracks_lock:
        _tracks[token] = {"song": song, "client": client, "payload": payload}
    return token, payload


def _official_netease_parse(client: Any, search_result: dict[str, Any]):
    """优先用网易云官方接口取直链：单曲约 0.3 秒，还顺带把歌词一起拿回来。

    第三方中转接口（nextmusic / haitangw / rrvenn 等）现在大面积失效，
    只要走它们就会整页解析超时，表现成“这个源头搜不到歌”。
    """
    from contextlib import suppress

    with suppress(Exception):
        song = client._parsewithofficialapiv1(
            search_result=search_result,
            song_info_flac=None,
            lossless_quality_is_sufficient=False,
            request_overrides={},
        )
        if song is not None and getattr(song, "with_valid_download_url", False):
            return song
    return None


def _netease_song_task(client: Any, search_result: dict[str, Any], deadline: float):
    song = _official_netease_parse(client, search_result)
    if song is not None:
        return song
    return _parallel_netease_parse(client, search_result, {}, deadline)


def _parallel_netease_parse(client: Any, search_result: dict[str, Any], request_overrides: dict[str, Any] | None, deadline: float):
    from musicdl.modules import AudioLinkTester, SongInfo

    empty = SongInfo(source=client.source, raw_data={"search": search_result, "download": {}, "lyric": {}, "quality": "hires"})
    parser_groups = (
        ("_parsewithtmetuapi", "_parsewithxuanluogeapi", "_parsewithkangqiovoapi", "_parsewithchkszapi", "_parsewithznnuapi", "_parsewithxiaoqinapi", "_parsewithvincentzyu233api", "_parsewithbileizhenapi", "_parsewithjfjtapi"),
        ("_parsewithxunjinluapi", "_parsewithbugpkapi", "_parsewithxingmianapi", "_parsewithrrvennapi", "_parsewithhaitangwapi", "_parsewithguyueiapi", "_parsewithcunyuapi"),
        ("_parsewithnanorockyapi", "_parsewithyutangxiaowuapi", "_parsewithcocodownloaderapi", "_parsewithffapi", "_parsewithgdstudioapi", "_parsewithqjqqapi", "_parsewithbyfunsapi", "_parsewithxiaotapi", "_parsewithxcvtsapi", "_parsewithxianyuwapi", "_parsewithlzmhhhapi"),
        ("_parsewithrxtoolapi", "_parsewithceseetapi", "_parsewithmanshuoapi"),
    )
    # 单曲最多再花 1.5 秒：官方接口拿不到（VIP/无版权）时，第三方中转只给一点点机会。
    # 那批中转现在基本全挂，给多了只会让整页搜索白等十几秒。
    deadline = min(deadline, time.monotonic() + 1.5)
    for group in parser_groups:
        names = [name for name in group if callable(getattr(client, name, None))]
        for start in range(0, len(names), 4):
            if time.monotonic() >= deadline:
                return empty
            futures = {
                _netease_parser_pool.submit(getattr(client, name), search_result, request_overrides or {}): name
                for name in names[start:start + 4]
            }
            pending = set(futures)
            while pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    for future in pending:
                        future.cancel()
                    return empty
                completed, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
                if not completed:
                    for future in pending:
                        future.cancel()
                    return empty
                for future in completed:
                    try:
                        candidate = future.result()
                    except Exception as exc:
                        logger.debug("Netease parser %s failed: %s", futures[future], exc)
                        continue
                    if candidate.with_valid_download_url and candidate.ext in AudioLinkTester.VALID_AUDIO_EXTS:
                        for other in pending:
                            other.cancel()
                        return candidate
    return empty


#: 这几个音源逐首解析本身没有依赖，改成并发解析，一首解析完就能先推给前端
_FAST_SEARCH_SOURCES = {"KuwoMusicClient", "MiguMusicClient", "QQMusicClient"}


def _search_items(source_id: str, data: Any) -> list[Any]:
    if source_id == "KuwoMusicClient":
        return list(data.get("abslist") or [])
    if source_id == "MiguMusicClient":
        return list((data.get("songResultData") or {}).get("result") or [])
    if source_id == "QQMusicClient":
        node = data.get("music.search.SearchCgiService.DoSearchForQQMusicMobile") or {}
        body = ((node.get("data") or {}).get("body") or {}) if isinstance(node, dict) else {}
        return list(body.get("item_song") or [])
    return []


def _parse_search_item(client: Any, source_id: str, item: Any, deadline: float):
    """解析单条搜索结果；先走官方接口，官方拿不到可播地址再退到第三方便接口。"""
    from contextlib import suppress

    from musicdl.modules import SongInfo

    if time.monotonic() >= deadline:
        return None
    song = SongInfo(source=client.source, raw_data={"search": item, "download": {}, "lyric": {}})
    with suppress(Exception):
        song = client._parsewithofficialapiv1(
            search_result=item,
            song_info_flac=None,
            lossless_quality_is_sufficient=False,
            request_overrides={},
        )
    if getattr(song, "with_valid_download_url", False):
        return song
    # 官方接口对个别曲目拿不到地址时才走第三方（它每次要 ~1s，能不走就不走）
    parser = getattr(client, "_parsewiththirdpartapis", None)
    if callable(parser) and time.monotonic() < deadline:
        with suppress(Exception):
            alt = parser(search_result=item, request_overrides={})
            if alt is not None and getattr(alt, "with_valid_download_url", False):
                return alt
    return None


def _seconds2hms(seconds: Any) -> str:
    try:
        total = int(float(seconds or 0))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    return f"{total // 60:02d}:{total % 60:02d}"


def _item_meta(source_id: str, item: Any) -> dict[str, str]:
    """从原始搜索结果里抠出曲名/歌手/专辑/时长/封面；解析不出播放地址时靠它把这一行留在列表里。"""
    if not isinstance(item, dict):
        return {}
    if source_id == "QQMusicClient":
        album = item.get("album") or {}
        album_mid = str(album.get("mid") or "")
        return {
            "song_name": str(item.get("title") or item.get("name") or ""),
            "singers": ", ".join(
                str(s.get("name") or "") for s in (item.get("singer") or []) if isinstance(s, dict) and s.get("name")
            ),
            "album": str(album.get("name") or ""),
            "duration": _seconds2hms(item.get("interval")),
            "cover_url": f"https://y.gtimg.cn/music/photo_new/T002R800x800M000{album_mid}.jpg" if album_mid else "",
        }
    if source_id == "NeteaseMusicClient":
        album = item.get("al") or {}
        artists = item.get("ar") or item.get("artists") or []
        return {
            "song_name": str(item.get("name") or ""),
            "singers": ", ".join(
                str(s.get("name") or "") for s in artists if isinstance(s, dict) and s.get("name")
            ),
            "album": str(album.get("name") or ""),
            "duration": _seconds2hms((item.get("dt") or item.get("duration") or 0) / 1000),
            "cover_url": str(album.get("picUrl") or ""),
        }
    if source_id == "KuwoMusicClient":
        return {
            "song_name": str(item.get("name") or item.get("SONGNAME") or ""),
            "singers": str(item.get("artist") or item.get("ARTIST") or ""),
            "album": str(item.get("album") or item.get("ALBUM") or ""),
            "duration": _seconds2hms(item.get("duration") or item.get("DURATION")),
            "cover_url": str(item.get("pic") or ""),
        }
    if source_id == "MiguMusicClient":
        return {
            "song_name": str(item.get("songName") or item.get("name") or ""),
            "singers": ", ".join(
                str(s.get("name") or "") for s in (item.get("singerList") or []) if isinstance(s, dict) and s.get("name")
            ),
            "album": str(item.get("albumName") or ""),
            "duration": _seconds2hms(item.get("duration")),
            "cover_url": str(item.get("cover") or ""),
        }
    return {}


def _dead_payload(source: dict[str, Any], client: Any, item: Any, rank: int, source_id: str) -> dict[str, Any]:
    """解析失败也占一行：灰着显示，点它再现场暴力解析。"""
    meta = _item_meta(source_id, item)
    token = secrets.token_urlsafe(24)
    name = meta.get("song_name") or "未知歌曲"
    payload = {
        "token": token,
        "source": source["short"],
        "source_label": source["label"],
        "song_name": name,
        "singers": meta.get("singers") or "未知歌手",
        "album": meta.get("album") or "",
        "ext": "",
        "file_size": "",
        "duration": meta.get("duration") or "",
        "cover_url": meta.get("cover_url") or "",
        "has_lyric": False,
        "lossless": False,
        "hot": max(0, 100 - max(rank, 0)) * 10_000_000,
        "tier": 3 if source_id == "QQMusicClient" else (2 if source_id == "NeteaseMusicClient" else 1),
        "cover": bool(_COVER_TITLE_RE.search(name)),
        "dead": True,
    }
    with _tracks_lock:
        _tracks[token] = {"song": None, "client": client, "payload": payload, "raw": item, "source_id": source_id}
    return payload


def _search_source_fast(source_id: str, keyword: str, out: Queue, state: dict[str, Any]) -> None:
    """并发版搜索：一次取回结果列表，逐首并行解析，解析完一首推一首。"""
    source = SOURCE_BY_ID[source_id]
    deadline = time.monotonic() + (16 if source_id == "QQMusicClient" else 20)
    count = 0
    try:
        client = _new_music_client(source_id)
        from musicdl.modules import resp2json

        items: list[Any] = []
        # QQ 的搜索接口会间歇性吐空列表（同一个词多试一次就有了），空手而归就重新签名再敲一次门
        attempts = 3 if source_id == "QQMusicClient" else 1
        for attempt in range(attempts):
            try:
                entry = client._constructsearchurls(keyword=keyword, rule={}, request_overrides={})[0]
                # QQ 的搜索是 POST + 签名参数，酷我/咪咕是 GET 一个现成的 URL
                if isinstance(entry, dict):
                    resp = client.post(entry["url"], data=entry.get("data"), params=entry.get("params"), timeout=(5, 12))
                else:
                    resp = client.get(entry, timeout=(5, 20))
                resp.raise_for_status()
                items = _search_items(source_id, resp2json(resp))[: client.search_size_per_source]
            except Exception as exc:
                logger.warning("search %s attempt %s failed: %s", source_id, attempt + 1, exc)
                items = []
            if items or time.monotonic() >= deadline - 6:
                break
            time.sleep(0.5)
        if not items:
            # 连着敲三次都是空的：这个音源这次确实啥也没给，安静收工
            out.put(("source_done", {"source": source_id, "count": 0, "timed_out": False}))
            return
        # 名次用搜索结果里的原始位置（= 音源自己的热度序），和解析完成先后无关
        futures = {
            _search_pool.submit(_parse_search_item, client, source_id, item, deadline): (index, item)
            for index, item in enumerate(items)
        }
        # 谁先解析完谁先上前端，前端会按档位 + 热度重排，不用按顺序等最慢的那一首
        emitted: set[int] = set()
        try:
            for future in as_completed(futures, timeout=max(0.1, deadline - time.monotonic())):
                index, item = futures[future]
                emitted.add(index)
                try:
                    song = future.result()
                except Exception as exc:
                    logger.debug("fast search parse failed for %s: %s", source_id, exc)
                    song = None
                if song is None:
                    # 解析不出来也别丢掉，灰着占位，点它再现场解析
                    out.put(("result", _dead_payload(source, client, item, index, source_id)))
                    count += 1
                    continue
                _, payload = _track_payload(song, source, client, index)
                count += 1
                out.put(("result", payload))
                if time.monotonic() >= deadline:
                    break
        except TimeoutError:
            # 到点了就先收，已经推上去的结果照用
            logger.info("Fast search %s timed out with %s results", source_id, count)
        # 到点还没解析完的也留在列表里（灰色），不让它们凭空消失
        for future, (index, item) in futures.items():
            if index in emitted:
                continue
            song = None
            if future.done() and not future.cancelled():
                try:
                    song = future.result()
                except Exception:
                    song = None
            else:
                future.cancel()
            count += 1
            if song is None:
                out.put(("result", _dead_payload(source, client, item, index, source_id)))
            else:
                _, payload = _track_payload(song, source, client, index)
                out.put(("result", payload))
        out.put(("source_done", {"source": source_id, "count": count, "timed_out": False}))
    except Exception as exc:
        logger.exception("Fast search failed for %s", source_id)
        if count:
            out.put(("source_done", {"source": source_id, "count": count, "timed_out": False}))
        else:
            out.put(("source_error", {"source": source_id, "message": str(exc)[:500] or exc.__class__.__name__}))
    finally:
        state["outer_done"] = True


def _search_source(source_id: str, keyword: str, out: Queue, state: dict[str, Any]) -> None:
    source = SOURCE_BY_ID[source_id]
    seen: set[str] = set()
    dead_items: list[Any] = []
    deadline = time.monotonic() + (26 if source_id == "NeteaseMusicClient" else 30)
    try:
        client = _new_music_client(source_id)
        urls = client._constructsearchurls(keyword=keyword, rule={}, request_overrides={})
        pages = [(client, url, []) for url in urls]
        for page_index in range(1, len(pages)):
            pages[page_index] = (_new_music_client(source_id), pages[page_index][1], [])
        page_done = [False] * len(pages)

        def search_page(page_index: int, page_client: Any, url: Any, results: list[Any]) -> None:
            page_client.logger_handle.debug = lambda message, **_kwargs: logger.debug("musicdl %s: %s", source_id, message)
            page_client.logger_handle.info = lambda message, **_kwargs: logger.info("musicdl %s: %s", source_id, message)
            page_client.logger_handle.warning = lambda message, **_kwargs: logger.warning("musicdl %s: %s", source_id, message)

            def capture_musicdl_error(message: Any, **_kwargs: Any) -> None:
                state["error"] = str(message)
                logger.error("musicdl %s: %s", source_id, message)

            page_client.logger_handle.error = capture_musicdl_error
            if source_id == "NeteaseMusicClient":
                try:
                    page_client.default_cookies = page_client.default_search_cookies
                    response = page_client.post(
                        url["url"], data=url["data"],
                        headers=page_client.default_search_headers,
                        cookies=page_client.default_search_cookies,
                        timeout=(5, 15),
                    )
                    response.raise_for_status()
                    from musicdl.modules import resp2json
                    search_results = resp2json(response)["result"]["songs"]
                    page_items = search_results[:page_client.search_size_per_source]
                    tasks = {
                        _netease_song_pool.submit(
                            _netease_song_task, page_client, item, deadline
                        ): item
                        for item in page_items
                    }
                    settled: set[int] = set()
                    try:
                        for future in as_completed(tasks, timeout=max(0.1, deadline - time.monotonic())):
                            item = tasks[future]
                            settled.add(id(item))
                            try:
                                song = future.result()
                            except Exception as exc:
                                logger.debug("Netease song parser failed: %s", exc)
                                song = None
                            if song is not None and getattr(song, "with_valid_download_url", False):
                                results.append(song)
                            else:
                                # 解析不出地址（多半是网易云 VIP 曲）也别让整行凭空消失，
                                # 留成灰行，点它还能从别的音源找可播版本
                                dead_items.append(item)
                    except TimeoutError:
                        logger.info("Netease page %s timed out with %s songs", page_index + 1, len(results))
                        dead_items.extend(item for item in page_items if id(item) not in settled)
                except Exception as exc:
                    state["error"] = str(exc) or exc.__class__.__name__
                    logger.exception("Netease search failed")
                finally:
                    page_done[page_index] = True
                return
            try:
                page_client._search(
                    keyword=keyword,
                    search_url=url,
                    request_overrides={},
                    song_infos=results,
                    progress=_QuietProgress(),
                )
            except Exception as exc:
                state["error"] = str(exc) or exc.__class__.__name__
                logger.exception("Search page failed for %s", source_id)
            finally:
                page_done[page_index] = True

        for page_index, (page_client, url, results) in enumerate(pages):
            threading.Thread(
                target=search_page,
                args=(page_index, page_client, url, results),
                name=f"{source_id}-page-{page_index + 1}",
                daemon=True,
            ).start()

        page_indexes = [0] * len(pages)
        while True:
            for page_index, (page_client, _, results) in enumerate(pages):
                while page_indexes[page_index] < len(results):
                    song = results[page_indexes[page_index]]
                    page_indexes[page_index] += 1
                    identifier = str(getattr(song, "identifier", "") or id(song))
                    if identifier in seen:
                        continue
                    seen.add(identifier)
                    _, payload = _track_payload(song, source, page_client, len(seen) - 1)
                    out.put(("result", payload))
            if all(page_done):
                break
            if time.monotonic() >= deadline:
                state["timed_out"] = True
                break
            time.sleep(0.05)
        if dead_items:
            for rank, item in enumerate(dead_items[:6]):
                try:
                    payload = _dead_payload(source, pages[0][0], item, len(seen) + rank, source_id)
                except Exception:
                    continue
                out.put(("result", payload))
        if state.get("error") and not seen:
            out.put(("source_error", {"source": source_id, "message": state["error"][:500]}))
        else:
            out.put(("source_done", {"source": source_id, "count": len(seen), "timed_out": bool(state.get("timed_out"))}))
    except Exception as exc:
        logger.exception("Search failed for %s", source_id)
        out.put(("source_error", {"source": source_id, "message": str(exc)[:500] or exc.__class__.__name__}))
    finally:
        state["outer_done"] = True


def _safe_filename(value: str, limit: int = 120) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", value).strip(" .")
    cleaned = cleaned[:limit].rstrip(" .")
    return cleaned or "未知"


def _save_cover(track: dict[str, Any], song: Any, base_name: str) -> str:
    """专辑封面存到 「专辑」 目录，失败不打断下载。"""
    url = str(getattr(song, "cover_url", "") or "")
    if not url:
        return ""
    try:
        response = requests.get(url, headers=_headers_for(track), cookies=_cookies_for(track),
                                verify=False, timeout=(10, 30))
        response.raise_for_status()
        data = response.content
        if not data:
            return ""
        ext = "jpg"
        ctype = (response.headers.get("Content-Type") or "").lower()
        if "png" in ctype:
            ext = "png"
        elif "webp" in ctype:
            # 音乐播放器对 webp 封面兼容性差，能转换就统一成 jpg
            try:
                import io

                from PIL import Image
                image = Image.open(io.BytesIO(data)).convert("RGB")
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=92)
                data = buffer.getvalue()
            except Exception as exc:
                logger.debug("Cover convert skipped: %s", exc)
                ext = "webp"
        target = MUSIC_ALBUM_DIR / f"{base_name}.{ext}"
        target.write_bytes(data)
        return str(target)
    except Exception as exc:
        logger.warning("Cover save failed: %s", exc)
        return ""


def _save_lyric(track: dict[str, Any], song: Any, base_name: str) -> str:
    """歌词存到 「歌词」 目录（.lrc），失败不打断下载。"""
    raw = getattr(song, "lyric", "")
    text = "" if raw is None else str(raw)
    if not text.strip() or text.strip().upper() == "NULL":
        return ""
    try:
        if text.strip().lower().startswith(("http://", "https://")):
            response = requests.get(text.strip(), headers=_headers_for(track), cookies=_cookies_for(track),
                                    verify=False, timeout=(10, 30))
            response.raise_for_status()
            text = response.text
        target = MUSIC_LYRIC_DIR / f"{base_name}.lrc"
        target.write_text(text, encoding="utf-8", errors="replace")
        return str(target)
    except Exception as exc:
        logger.warning("Lyric save failed: %s", exc)
        return ""


def _download_worker(download_id: str, track: dict[str, Any]) -> None:
    record = _downloads[download_id]
    song = track["song"]
    source = SOURCE_BY_ID.get(getattr(song, "source", ""), None)
    if source is None:
        source = next((item for item in SOURCES if item["short"] == track["payload"]["source"]), SOURCES[0])
    ext = str(getattr(song, "ext", "") or "mp3").lower().lstrip(".")
    base_name = f"{_safe_filename(str(getattr(song, 'song_name', '') or '未知歌曲'))} - {_safe_filename(str(getattr(song, 'singers', '') or '未知歌手'))}"
    name = f"{base_name}.{_safe_filename(ext, 12)}"
    target_dir = MUSIC_SONG_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / name
    part = target.with_name(target.name + ".part")
    with _downloads_lock:
        record.update({"name": target.name, "path": str(target), "dir": str(target_dir), "status": "downloading"})
    try:
        url = getattr(song, "download_url", None)
        if not url:
            raise RuntimeError("曲目已过期，请重新搜索")
        with requests.get(
            url, headers=_headers_for(track), cookies=_cookies_for(track),
            stream=True, verify=False, timeout=(15, 60),
        ) as response:
            response.raise_for_status()
            total = int(response.headers.get("Content-Length") or 0)
            downloaded = 0
            started = last_tick = time.monotonic()
            last_bytes = 0
            with open(part, "wb") as output:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    output.write(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    elapsed = max(now - last_tick, 0.001)
                    with _downloads_lock:
                        record.update({
                            "total": total,
                            "downloaded": downloaded,
                            "speed": int((downloaded - last_bytes) / elapsed),
                        })
                    if now - last_tick >= 0.3:
                        last_tick, last_bytes = now, downloaded
            os.replace(part, target)
        cover_path = _save_cover(track, song, base_name)
        lyric_path = _save_lyric(track, song, base_name)
        with _downloads_lock:
            record.update({"status": "done", "total": total or downloaded, "downloaded": downloaded,
                           "speed": int(downloaded / max(time.monotonic() - started, 0.001)),
                           "path": str(target), "dir": str(target_dir),
                           "cover": cover_path, "lyric": lyric_path, "message": ""})
    except Exception as exc:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            logger.exception("Could not remove partial download %s", part)
        logger.exception("Download failed: %s", download_id)
        with _downloads_lock:
            record.update({"status": "error", "message": str(exc)[:500] or exc.__class__.__name__})


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/static/<path:fname>")
def static_file(fname: str):
    return send_from_directory(STATIC_DIR, fname)


@app.get("/api/sources")
def api_sources():
    return jsonify(list(SOURCES))


@app.get("/api/theme-words")
def api_theme_words():
    """读「主题词」文件夹里所有 .txt，一行一句，前端随机抽一句滚动展示。"""
    words = []
    try:
        for path in sorted(MUSIC_THEME_DIR.glob("*.txt")):
            try:
                text = path.read_text("utf-8", errors="ignore")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip().strip("　")
                if not line or line.startswith("#"):
                    continue
                words.append(line)
    except OSError:
        pass
    return jsonify({"words": words[:500]})


_TR_CACHE: dict[str, str] = {}
_TR_LOCK = threading.Lock()
_TR_LOCAL = threading.local()
_TR_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="tr")
_TR_HEAD = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
}


def _tr_session() -> requests.Session:
    """每个线程一条连接：翻译是一句一个请求，复用 TLS 会话能省掉握手时间。"""
    s = getattr(_TR_LOCAL, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update(_TR_HEAD)
        _TR_LOCAL.s = s
    return s


def _translate_one(text: str) -> str:
    """把一句外文翻成中文：先走 gtx，失败再走 mymemory，都不行就原样返回。"""
    text = (text or "").strip()
    if not text:
        return ""
    with _TR_LOCK:
        if text in _TR_CACHE:
            return _TR_CACHE[text]
    out = ""
    try:
        r = _tr_session().get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": "zh-CN", "dt": "t", "q": text},
            timeout=4,
        )
        if r.ok:
            data = r.json()
            out = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
    except Exception:
        logger.debug("gtx translate failed", exc_info=True)
    if not out:
        try:
            r = requests.get(
                "https://api.mymemory.translated.net/get",
                params={"q": text, "langpair": "en|zh-CN"},
                headers=_TR_HEAD, timeout=6,
            )
            if r.ok:
                out = ((r.json() or {}).get("responseData") or {}).get("translatedText") or ""
        except Exception:
            logger.debug("mymemory translate failed", exc_info=True)
    out = (out or "").strip()
    if out:
        with _TR_LOCK:
            _TR_CACHE[text] = out
    return out


@app.post("/api/translate")
def api_translate():
    """沉浸模式的「译」：批量把当前歌词翻成中文，前端缓存结果。"""
    payload = request.get_json(silent=True) or {}
    texts = payload.get("texts") or []
    if not isinstance(texts, list):
        return jsonify({"texts": [], "ok": False}), 400
    texts = [str(t)[:400] for t in texts][:60]
    if not texts:
        return jsonify({"texts": [], "ok": False})
    # 一句一个请求，串行要几十秒；并发跑，整首歌词几秒内翻完
    out = list(_TR_POOL.map(_translate_one, texts))
    return jsonify({"texts": out, "ok": any(out)})


"""按「歌名 + 歌手」全网找歌词：声音源没给歌词时自动补一次，「词」按钮可以再手动找一遍。"""
_LYRIC_CACHE: dict[str, str] = {}
_LYRIC_LOCK = threading.Lock()
_NE_HEAD = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Referer": "https://music.163.com/",
}
_LRC_TIME_RE = re.compile(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]")


def _norm_name(text: str) -> str:
    text = re.sub(r"[（(【\[].*?[)）】\]]", "", str(text or ""))
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", text).lower()


def _lyric_score(song: Any, want_title: str, want_artist: str) -> int:
    name = _norm_name(getattr(song, "name", "") or "")
    artists = " ".join(str((a or {}).get("name") or "") for a in (getattr(song, "artists", None) or []))
    wt, wa = _norm_name(want_title), _norm_name(want_artist)
    score = 0
    if wt and name == wt:
        score += 60
    elif wt and (wt in name or name in wt):
        score += 34
    elif wt and _lcs_ratio(wt, name) > 0.6:
        score += 18
    na = _norm_name(artists)
    if wa and na:
        if wa in na or na in wa:
            score += 40
        else:
            for part in re.split(r"[,/&、; ]+", want_artist):
                if part and _norm_name(part) and _norm_name(part) in na:
                    score += 26
                    break
    return score


def _lcs_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best / max(len(a), len(b))


def _title_matches(name: str, want: str) -> bool:
    """歌名必须对得上：完全一致，或只是多了 Live/Remix 之类的尾巴。"""
    if not name or not want:
        return False
    if name == want:
        return True
    if (want in name or name in want) and min(len(name), len(want)) >= max(2, int(len(max(name, want, key=len)) * 0.75)):
        return True
    return _lcs_ratio(name, want) >= 0.85


def _artist_matches(artists: str, want: str) -> bool:
    """歌手必须对得上：候选歌词的歌手串里要出现目标歌手的全名之一。"""
    if not artists or not want:
        return False
    if want in artists or artists in want:
        return True
    for part in re.split(r"[,/&、;·\s]+", want):
        part = _norm_name(part)
        if len(part) >= 2 and part in artists:
            return True
    return False


def _lyric_from_netease(title: str, artist: str) -> str:
    keyword = " ".join(x for x in (title, artist) if x).strip()
    if not keyword:
        return ""
    try:
        r = requests.get(
            "https://music.163.com/api/search/get",
            params={"s": keyword, "type": 1, "limit": 8, "offset": 0},
            headers=_NE_HEAD, timeout=8,
        )
        if not r.ok:
            return ""
        songs = (((r.json() or {}).get("result") or {}).get("songs") or [])
    except Exception:
        logger.debug("netease lyric search failed", exc_info=True)
        return ""
    ranked = sorted(songs, key=lambda s: _lyric_score(s, title, artist), reverse=True)
    wt, wa = _norm_name(title), _norm_name(artist)
    for song in ranked[:5]:
        sid = song.get("id")
        if not sid:
            continue
        # 歌名或歌手有一个对不上就整条作废：宁可没歌词，也不要挂错歌词
        if not _title_matches(_norm_name(song.get("name") or ""), wt):
            continue
        cand_artists = " ".join(
            _norm_name((a or {}).get("name") if isinstance(a, dict) else a)
            for a in (song.get("artists") or [])
        )
        if not _artist_matches(cand_artists, wa):
            continue
        try:
            r2 = requests.get(
                "https://music.163.com/api/song/lyric",
                params={"id": sid, "lv": 1, "kv": 1, "tv": -1},
                headers=_NE_HEAD, timeout=8,
            )
            if not r2.ok:
                continue
            lrc = (((r2.json() or {}).get("lrc") or {}).get("lyric") or "").strip()
        except Exception:
            logger.debug("netease lyric fetch failed", exc_info=True)
            continue
        if lrc and _LRC_TIME_RE.search(lrc):
            return lrc
    return ""


def _lyric_from_lrclib(title: str, artist: str) -> str:
    if not title:
        return ""
    try:
        from musicdl.modules.utils.lyric import LyricSearchClient
        _res, lyric = LyricSearchClient.search(
            track_name=title, artist_name=artist,
            allowed_lyric_apis=("searchbylrclibapig", "searchbylrclibapis"),
        )
        lyric = str(lyric or "").strip()
        if lyric and lyric not in {"NULL", "None"} and _LRC_TIME_RE.search(lyric):
            return lyric
    except Exception:
        logger.debug("lrclib lyric search failed", exc_info=True)
    return ""


def _find_lyric(title: str, artist: str) -> tuple[str, str]:
    key = (_norm_name(title) + "|" + _norm_name(artist)).strip("|")
    with _LYRIC_LOCK:
        if key and key in _LYRIC_CACHE:
            return _LYRIC_CACHE[key], "cache"
    for name, fn in (("netease", _lyric_from_netease), ("lrclib", _lyric_from_lrclib)):
        lyric = fn(title, artist)
        if lyric:
            if key:
                with _LYRIC_LOCK:
                    _LYRIC_CACHE[key] = lyric
            return lyric, name
    return "", ""


@app.post("/api/find-lyric")
def api_find_lyric():
    """按歌名+歌手再搜一遍歌词；带上 token 时用它兜底歌名歌手。"""
    data = request.get_json(silent=True) or {}
    token = str(data.get("token") or "")
    track = None
    if token:
        with _tracks_lock:
            track = _tracks.get(token)
    title = str(data.get("title") or "").strip()
    artist = str(data.get("artist") or "").strip()
    if track:
        payload = track.get("payload") or {}
        title = title or str(payload.get("song_name") or "").strip()
        artist = artist or str(payload.get("singers") or "").strip()
    title = re.sub(r"\.(mp3|flac|m4a|wav|ape|ogg)$", "", title, flags=re.I).strip()
    if not title:
        return jsonify({"lyric": "", "from": "", "ok": False, "error": "没有歌名"}), 400
    lyric, source = _find_lyric(title, artist)
    return jsonify({"lyric": lyric, "from": source, "ok": bool(lyric), "title": title, "artist": artist})


@app.get("/api/search")
def api_search():
    keyword = (request.args.get("q") or "").strip()
    if not keyword:
        return jsonify({"error": "请输入搜索关键词"}), 400
    raw_sources = request.args.get("sources")
    requested = [item.strip() for item in (raw_sources or "").split(",") if item.strip()]
    selected = list(dict.fromkeys(item for item in requested if item in SOURCE_BY_ID))
    if not selected:
        selected = [source["id"] for source in SOURCES if source["default"]]

    def generate():
        events: Queue = Queue()
        states: dict[str, dict[str, Any]] = {}
        # QQ 最快也最权威，先发它，用户不用等其他音源
        ordered = sorted(selected, key=lambda sid: 0 if sid == "QQMusicClient" else 1)
        for source_id in ordered:
            source = SOURCE_BY_ID[source_id]
            states[source_id] = {}
            yield _sse("source_start", {"source": source_id, "label": source["label"]})
            worker = _search_source_fast if source_id in _FAST_SEARCH_SOURCES else _search_source
            _search_pool.submit(worker, source_id, keyword, events, states[source_id])
        count = 0
        completed: set[str] = set()
        while len(completed) < len(selected) or not events.empty():
            try:
                event, data = events.get(timeout=0.25)
                if event in ("source_done", "source_error"):
                    completed.add(data["source"])
                if event == "result":
                    count += 1
                yield _sse(event, data)
            except Empty:
                if all(state.get("outer_done") for state in states.values()) and events.empty():
                    break
                yield ": keep-alive\n\n"
        yield _sse("done", {"count": count})

    return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/stream/<token>")
def api_stream(token: str):
    with _tracks_lock:
        track = _tracks.get(token)
    if not track:
        return jsonify({"error": "曲目已过期，请重新搜索"}), 404
    if track.get("song") is None:
        return jsonify({"error": "这条还没解析出播放地址，点它现场解析一下"}), 404
    url = getattr(track["song"], "download_url", None)
    if not url:
        return jsonify({"error": "曲目已过期，请重新搜索"}), 404
    requested_range = request.headers.get("Range")
    headers = _headers_for(track)
    if requested_range:
        headers["Range"] = requested_range
    try:
        upstream = requests.get(url, headers=headers, cookies=_cookies_for(track), stream=True, verify=False, timeout=(15, 60))
        upstream.raise_for_status()
    except Exception as exc:
        logger.warning("Audio proxy failed: %s", exc)
        return jsonify({"error": "音频源暂不可用"}), 502

    ext = str(track["payload"].get("ext") or "mp3").lower()
    content_type = upstream.headers.get("Content-Type") or ""
    if not content_type or content_type.split(";", 1)[0].strip().lower() in {"application/octet-stream", "binary/octet-stream"}:
        content_type = AUDIO_TYPES.get(ext, "application/octet-stream")
    status = upstream.status_code
    output_headers = {"Content-Type": content_type, "Accept-Ranges": "bytes"}
    for key in ("Content-Range", "Content-Length"):
        if upstream.headers.get(key):
            output_headers[key] = upstream.headers[key]
    if requested_range and status == 200:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested_range.strip())
        if not match:
            upstream.close()
            return Response(status=416, headers={"Content-Range": f"bytes */{upstream.headers.get('Content-Length', '*')}"})
        total = int(upstream.headers.get("Content-Length") or 0)
        if not match.group(1) and match.group(2):
            suffix_length = int(match.group(2))
            start = max(0, total - suffix_length) if total else 0
            end = total - 1 if total else suffix_length - 1
        else:
            start = int(match.group(1) or 0)
            end = int(match.group(2)) if match.group(2) else (total - 1 if total else start + 2047)
        if total and start >= total:
            upstream.close()
            return Response(status=416, headers={"Content-Range": f"bytes */{total}"})
        if end < start:
            upstream.close()
            return Response(status=416, headers={"Content-Range": f"bytes */{total or '*'}"})
        end = min(end, total - 1) if total else end
        output_headers["Content-Range"] = f"bytes {start}-{end}/{total if total else '*'}"
        output_headers["Content-Length"] = str(end - start + 1)

        def ranged_body():
            position = 0
            remaining = end - start + 1
            try:
                for chunk in upstream.iter_content(chunk_size=64 * 1024):
                    if not chunk or remaining <= 0:
                        continue
                    chunk_end = position + len(chunk)
                    if chunk_end > start:
                        selected_chunk = chunk[max(0, start - position):max(0, min(len(chunk), end + 1 - position))]
                        if selected_chunk:
                            yield selected_chunk
                            remaining -= len(selected_chunk)
                    position = chunk_end
            finally:
                upstream.close()
        return Response(ranged_body(), status=206, headers=output_headers)

    def body():
        try:
            yield from upstream.iter_content(chunk_size=64 * 1024)
        finally:
            upstream.close()
    return Response(body(), status=status, headers=output_headers)


DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"


def _stream_cover(url: str, headers_in: dict[str, str], cookies: dict[str, Any]) -> Response | tuple[Response, int]:
    headers = {"User-Agent": DEFAULT_UA}
    referer = _referer_for(url)
    if referer:
        headers["Referer"] = referer
    headers.update(headers_in or {})
    try:
        response = requests.get(url, headers=headers, cookies=cookies, stream=True, verify=False, timeout=(10, 30))
        response.raise_for_status()
    except Exception as exc:
        logger.warning("Cover proxy failed: %s", exc)
        return jsonify({"error": "封面暂不可用"}), 502
    headers = {"Content-Type": response.headers.get("Content-Type", "application/octet-stream")}
    # 不转发上游 Content-Length：部分 CDN 的长度与实际字节数不一致，会导致图片被截断
    def body():
        try:
            yield from response.iter_content(chunk_size=64 * 1024)
        finally:
            response.close()
    return Response(body(), headers=headers)


def _referer_for(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if "kuwo" in host:
        return "https://www.kuwo.cn/"
    if "migu" in host:
        return "https://music.migu.cn/"
    if "126.net" in host or "163.com" in host:
        return "https://music.163.com/"
    if "qq.com" in host or "gtimg" in host:
        return "https://y.qq.com/"
    return ""


@app.get("/api/cover")
def api_cover_url():
    url = (request.args.get("u") or "").strip()
    if not url.startswith(("http://", "https://")):
        return jsonify({"error": "没有封面"}), 404
    return _stream_cover(url, {}, {})


@app.get("/api/cover/<token>")
def api_cover(token: str):
    with _tracks_lock:
        track = _tracks.get(token)
    if not track:
        return jsonify({"error": "曲目已过期，请重新搜索"}), 404
    url = track["payload"].get("cover_url")
    if not url:
        return jsonify({"error": "没有封面"}), 404
    return _stream_cover(url, _headers_for(track), _cookies_for(track))


_LYRIC_PLACEHOLDER_HINTS = ("纯音乐", "没有填词", "未填词", "instrumental", "请欣赏")


def _is_placeholder_lyric(text: str) -> bool:
    """音源对纯音乐常给一句「此歌曲为没有填词的纯音乐，请您欣赏」当歌词，这种一律当没有歌词。"""
    plain = re.sub(r"\[[^\]]*\]", "", text or "").strip()
    lines = [ln.strip() for ln in plain.splitlines() if ln.strip()]
    if not lines:
        return True
    if len(lines) > 2:
        return False
    return all(any(h in ln.lower() for h in _LYRIC_PLACEHOLDER_HINTS) for ln in lines)


@app.get("/api/lyric/<token>")
def api_lyric(token: str):
    with _tracks_lock:
        track = _tracks.get(token)
    if not track:
        return jsonify({"error": "曲目已过期，请重新搜索"}), 404
    song = track["song"]
    lyric = getattr(song, "lyric", "")
    lyric = "" if lyric is None or str(lyric).strip().upper() == "NULL" else str(lyric)
    if lyric and _is_placeholder_lyric(lyric):
        lyric = ""
    # 附上这条 token 实际对应的歌名/歌手，前端据此核对，避免歌名和歌词对不上
    payload = track.get("payload") or {}
    return jsonify({
        "lyric": lyric,
        "title": str(payload.get("song_name") or getattr(song, "song_name", "") or ""),
        "artist": str(payload.get("singers") or getattr(song, "singers", "") or ""),
    })


@app.post("/api/download")
def api_download():
    data = request.get_json(silent=True) or {}
    token = str(data.get("token") or "")
    with _tracks_lock:
        track = _tracks.get(token)
    if not track:
        return jsonify({"error": "曲目已过期，请重新搜索"}), 404
    if not getattr(track["song"], "download_url", None):
        return jsonify({"error": "曲目已过期，请重新搜索"}), 404
    download_id = uuid.uuid4().hex
    with _downloads_lock:
        _downloads[download_id] = {
            "status": "downloading", "total": 0, "downloaded": 0, "speed": 0,
            "name": "", "path": "", "message": "",
        }
    _download_pool.submit(_download_worker, download_id, track)
    return jsonify({"download_id": download_id})


@app.get("/api/download/<download_id>/progress")
def api_download_progress(download_id: str):
    with _downloads_lock:
        if download_id not in _downloads:
            return jsonify({"error": "下载任务不存在"}), 404

    def generate():
        while True:
            with _downloads_lock:
                state = dict(_downloads[download_id])
            yield _sse("progress", state)
            if state["status"] in {"done", "error"}:
                break
            time.sleep(0.3)
    return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/file/<download_id>")
def api_file(download_id: str):
    with _downloads_lock:
        state = _downloads.get(download_id)
        if not state or state["status"] != "done":
            return jsonify({"error": "文件尚未下载完成"}), 404
        raw_path = state.get("path") or ""
    path = Path(raw_path).resolve()
    try:
        inside = path.is_relative_to(MUSIC_ROOT.resolve()) or path.is_relative_to(DOWNLOAD_DIR.resolve())
    except (OSError, ValueError):
        inside = False
    if not inside or not path.is_file():
        return jsonify({"error": "下载文件不存在"}), 404
    return send_from_directory(path.parent, path.name, as_attachment=True)


# ---------------------------------------------------------------------------
# 已下载状态：扫 E:\行星音乐\歌曲 判断某首歌是否已在本地
# ---------------------------------------------------------------------------
def _song_base(song_name: Any, singers: Any) -> str:
    name = _safe_filename(str(song_name or "未知歌曲"))
    singer = _safe_filename(str(singers or "未知歌手"))
    return f"{name} - {singer}"


def _inside_music(path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(MUSIC_ROOT.resolve())
    except (OSError, ValueError):
        return False


PLAYABLE_EXTS = {"mp3", "flac", "m4a", "mp4", "wav", "ogg", "oga", "opus", "aac", "wma", "ape", "aiff", "aif"}


def _find_song_file(song_name: Any, singers: Any) -> str:
    prefix = _song_base(song_name, singers) + "."
    loose = _safe_filename(str(song_name or "未知歌曲")) + " - "
    loose_hit = ""
    try:
        with os.scandir(MUSIC_SONG_DIR) as entries:
            for entry in entries:
                if not entry.is_file():
                    continue
                # .mgg/.mflac 这类是加密格式，浏览器播不了，当没下载
                if Path(entry.name).suffix.lstrip(".").lower() not in PLAYABLE_EXTS:
                    continue
                if entry.name.startswith(prefix):
                    return entry.path
                # 歌手串写法不一样（多人合作、别名）时，只按歌名再兜一次
                if not loose_hit and entry.name.startswith(loose):
                    loose_hit = entry.path
    except OSError:
        pass
    return loose_hit


@app.post("/api/downloaded")
def api_downloaded():
    data = request.get_json(silent=True) or {}
    items = data.get("items") if isinstance(data, dict) else None
    found: dict[str, str] = {}
    if isinstance(items, list):
        for item in items[:3000]:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "")
            if not sid:
                continue
            path = _find_song_file(item.get("song_name"), item.get("singers"))
            if path:
                found[sid] = path
    return jsonify({"found": found})


@app.post("/api/reveal")
def api_reveal():
    data = request.get_json(silent=True) or {}
    path = Path(str(data.get("path") or "")).resolve()
    if not _inside_music(path) or not path.is_file():
        return jsonify({"error": "文件已经不在了"}), 404
    explorer = r"C:\Windows\explorer.exe"
    if not os.path.exists(explorer):
        explorer = "explorer.exe"
    try:
        subprocess.Popen(f'"{explorer}" /select,"{path}"', close_fds=True)
    except OSError:
        return jsonify({"error": "打不开文件夹"}), 500
    return jsonify({"ok": True})


@app.post("/api/delete-download")
def api_delete_download():
    data = request.get_json(silent=True) or {}
    path = Path(str(data.get("path") or "")).resolve()
    if not _inside_music(path):
        return jsonify({"error": "只能删除音乐目录里的文件"}), 403
    if not path.is_file():
        return jsonify({"error": "文件已经不在了"}), 404
    stem = path.stem
    victims = [path]
    lyric = MUSIC_LYRIC_DIR / f"{stem}.lrc"
    if lyric.is_file():
        victims.append(lyric)
    try:
        with os.scandir(MUSIC_ALBUM_DIR) as entries:
            for entry in entries:
                if entry.is_file() and entry.name.startswith(stem + "."):
                    victims.append(Path(entry.path))
    except OSError:
        pass
    removed: list[str] = []
    for target in victims:
        try:
            target.unlink()
            removed.append(target.name)
        except OSError:
            pass
    if not removed:
        return jsonify({"error": "删除失败，文件可能被占用"}), 500
    return jsonify({"ok": True, "removed": removed})


# ---------------------------------------------------------------------------
# 播放歌单：落盘保存（下次打开还在），顺序由前端决定
# ---------------------------------------------------------------------------
def _read_playlist() -> list[dict[str, Any]]:
    try:
        raw = json.loads(PLAYLIST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("items")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _write_playlist(items: list[dict[str, Any]]) -> None:
    tmp = PLAYLIST_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, PLAYLIST_FILE)


@app.get("/api/playlist")
def api_playlist():
    return jsonify({"items": _read_playlist()})


@app.put("/api/playlist")
def api_playlist_save():
    data = request.get_json(silent=True) or {}
    items = data.get("items")
    if not isinstance(items, list):
        return jsonify({"error": "items 必须是数组"}), 400
    cleaned: list[dict[str, Any]] = []
    for item in items[:2000]:
        if not isinstance(item, dict):
            continue
        cleaned.append({
            "id": str(item.get("id") or ""),
            "token": str(item.get("token") or ""),
            "source": str(item.get("source") or ""),
            "source_label": str(item.get("source_label") or ""),
            "song_name": str(item.get("song_name") or ""),
            "singers": str(item.get("singers") or ""),
            "album": str(item.get("album") or ""),
            "ext": str(item.get("ext") or ""),
            "file_size": str(item.get("file_size") or ""),
            "duration": str(item.get("duration") or ""),
            "cover_url": str(item.get("cover_url") or ""),
            "lossless": bool(item.get("lossless")),
        })
    try:
        _write_playlist(cleaned)
    except OSError as exc:
        logger.exception("Playlist save failed")
        return jsonify({"error": f"歌单保存失败：{exc}"}), 500
    return jsonify({"ok": True, "count": len(cleaned)})


# ---------------------------------------------------------------------------
# 重新解析：隔天打开后旧 token 已失效，按曲名+歌手在同一音源再抓一次直链
# ---------------------------------------------------------------------------
_SOURCE_BY_SHORT = {source["short"]: source for source in SOURCES}


def _norm_text(value: Any) -> str:
    text = str(value or "").lower()
    text = re.sub(r"[\s·・,，.。!！?？'\"“”`~\-—_:：()（）\[\]【】<>《》/\\|]+", "", text)
    return text


def _resolve_once(short: str, name: str, artist: str) -> tuple[Any, dict[str, Any], Any] | None:
    source = _SOURCE_BY_SHORT.get(short)
    if source is None:
        return None
    client = _new_music_client(source["id"])
    keyword = " ".join(part for part in (name, artist) if part).strip()
    if not keyword:
        return None
    urls = client._constructsearchurls(keyword=keyword, rule={}, request_overrides={})
    if not urls:
        return None
    songs: list[Any] = []
    client._search(keyword=keyword, search_url=urls[0], request_overrides={}, song_infos=songs, progress=_QuietProgress())
    want_name, want_artist = _norm_text(name), _norm_text(artist)
    best, best_score = None, -99
    for song in songs:
        if not getattr(song, "download_url", None):
            continue
        song_name = _norm_text(getattr(song, "song_name", ""))
        singers = _norm_text(getattr(song, "singers", ""))
        score = 0
        if song_name == want_name:
            score += 8
        elif want_name and want_name in song_name:
            score += 4
        if want_artist and want_artist and want_artist in singers:
            score += 6
        elif want_artist and singers and (singers in want_artist):
            score += 3
        if "live" in song_name and "live" not in want_name:
            score -= 5
        if "伴奏" in song_name or "remix" in song_name:
            score -= 4
        if score > best_score:
            best, best_score = song, score
    if best is None:
        return None
    return best, source, client


_RESOLVE_BUDGET = 16.0


def _resolve_order(short: str) -> list[str]:
    order: list[str] = []
    if short in _SOURCE_BY_SHORT:
        order.append(short)
    for fallback in ("Migu", "QQ", "Netease", "Kuwo"):
        if fallback not in order:
            order.append(fallback)
    return [item for item in order if item in _SOURCE_BY_SHORT][:4]


def _adopt_song(track: dict[str, Any], song: Any, source: dict[str, Any], client: Any) -> dict[str, Any]:
    """把解析成功的歌塞回原来那条记录，token 不变（前端还拿着它）。"""
    _, fresh = _track_payload(song, source, client, 0)
    with _tracks_lock:
        _tracks.pop(fresh.get("token") or "", None)   # 只借用它的字段，不要多出来一个曲目
        payload = track.get("payload") or {}
        for key in ("source", "source_label", "song_name", "singers", "album", "ext", "file_size",
                    "duration", "cover_url", "has_lyric", "lossless", "hot", "tier", "cover"):
            if key in fresh:
                payload[key] = fresh[key]
        payload["dead"] = False
        track["song"] = song
        track["client"] = client
        track["payload"] = payload
    return track["payload"]


@app.post("/api/resolve/<token>")
def api_resolve_dead(token: str):
    """灰色那条被点了一下：现场暴力解析——先用它自己那条原始结果死磕，再换音源按名字硬找。"""
    with _tracks_lock:
        track = _tracks.get(token)
    if not track:
        return jsonify({"error": "这条已经过期了，重新搜一下"}), 404
    payload = track.get("payload") or {}
    if track.get("song") is not None:
        return jsonify(payload)

    source_id = track.get("source_id")
    raw = track.get("raw")
    client = track.get("client")
    name = payload.get("song_name") or ""
    singers = payload.get("singers") or ""
    artist = "" if singers == "未知歌手" else singers
    own_source = SOURCE_BY_ID.get(source_id or "") if source_id else None

    def reparse_own():
        if raw is None or client is None or own_source is None:
            return None
        song = _parse_search_item(client, source_id, raw, time.monotonic() + 45)
        return (song, own_source, client) if song is not None else None

    def try_source(candidate: str):
        found = _resolve_once(candidate, name, artist)
        return found

    # 三条路一起跑：原结果死磕 + 换音源按名字硬找，谁先拿到能播的地址就用谁
    song = None
    used_source = own_source
    used_client = client
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="brute-resolve")
    try:
        futs = [pool.submit(reparse_own)]
        futs += [pool.submit(try_source, candidate) for candidate in _resolve_order(payload.get("source") or "")[:2]]
        try:
            for fut in as_completed(futs, timeout=47):
                try:
                    found = fut.result()
                except Exception as exc:
                    logger.warning("Brute resolve attempt failed: %s", exc)
                    continue
                if not found:
                    continue
                if isinstance(found, tuple):
                    song, used_source, used_client = found
                    break
        except TimeoutError:
            logger.info("Brute resolve timed out for %s", name)
    finally:
        pool.shutdown(wait=False)

    if song is None:
        return jsonify({"error": "这个音源实在解析不出播放地址"}), 404
    return jsonify(_adopt_song(track, song, used_source, used_client))


@app.get("/api/resolve")
def api_resolve():
    name = (request.args.get("name") or "").strip()
    artist = (request.args.get("artist") or "").strip()
    short = (request.args.get("source") or "").strip()
    if not name:
        return jsonify({"error": "缺少曲名"}), 400
    order = _resolve_order(short)
    if not order:
        return jsonify({"error": "这个音源暂时找不到这首歌，可以重新搜索"}), 404

    # 四个音源一起问，谁先解析出来用谁。以前是一个接一个试，
    # 某个源节点挂掉就会一直吊着，整首歌要等四十秒以上，看起来就是"播不了"。
    last_error = ""
    found = None
    pool = ThreadPoolExecutor(max_workers=len(order), thread_name_prefix="resolve")
    try:
        futures = {pool.submit(_resolve_once, candidate, name, artist): candidate for candidate in order}
        try:
            for future in as_completed(futures, timeout=_RESOLVE_BUDGET):
                try:
                    result = future.result()
                except Exception as exc:
                    last_error = str(exc) or exc.__class__.__name__
                    logger.warning("Resolve via %s failed: %s", futures[future], last_error)
                    continue
                if result:
                    found = result
                    break
        except TimeoutError:
            logger.info("Resolve budget exhausted for %s", name)
    finally:
        pool.shutdown(wait=False)

    if found is None:
        message = last_error[:200] or "这个音源暂时找不到这首歌，可以重新搜索"
        return jsonify({"error": message}), 404
    song, source, client = found
    _, payload = _track_payload(song, source, client, 0)
    payload["hot"] = 0
    return jsonify(payload)


# ---------------------------------------------------------------------------
# 自动缓存：歌单里听过一半的曲子留一份本地副本，下次点同一首秒开
# 位置 E:\行星音乐\缓存歌曲文件（界面不做任何标记）
# ---------------------------------------------------------------------------
_cache_jobs: dict[str, float] = {}
_cache_lock = threading.RLock()


def _cache_file_for(name: Any, artist: Any) -> Path | None:
    prefix = _song_base(name, artist) + "."
    try:
        with os.scandir(MUSIC_CACHE_DIR) as entries:
            for entry in entries:
                if not entry.is_file():
                    continue
                if entry.name.startswith(prefix) and not entry.name.endswith(".part"):
                    return Path(entry.path)
    except OSError:
        pass
    return None


def _cache_worker(base: str, ext: str, track: dict[str, Any] | None, source: str, name: str, artist: str) -> None:
    part: Path | None = None
    try:
        if track is None:
            found = _resolve_once(source, name, artist)
            if not found:
                return
            song, _src, client = found
            track = {"song": song, "client": client, "payload": {"source": getattr(song, "source", source)}}
            ext = str(getattr(song, "ext", "") or ext or "mp3").lower().lstrip(".")
        url = getattr(track["song"], "download_url", None)
        if not url:
            return
        target = MUSIC_CACHE_DIR / f"{base}.{_safe_filename(ext or 'mp3', 12)}"
        part = target.with_name(target.name + ".part")
        with requests.get(
            url, headers=_headers_for(track), cookies=_cookies_for(track),
            stream=True, verify=False, timeout=(15, 60),
        ) as response:
            response.raise_for_status()
            with open(part, "wb") as output:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        output.write(chunk)
        os.replace(part, target)
        part = None
        logger.info("cached %s", target.name)
    except Exception as exc:
        logger.warning("cache failed for %s: %s", base, exc)
    finally:
        if part is not None:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        with _cache_lock:
            _cache_jobs.pop(base, None)


def _start_cache(track: dict[str, Any] | None, source: str, name: str, artist: str, ext: str) -> None:
    if _cache_file_for(name, artist):
        return
    base = _song_base(name, artist)
    with _cache_lock:
        if base in _cache_jobs or len(_cache_jobs) >= 3:
            return
        _cache_jobs[base] = time.monotonic()
    threading.Thread(
        target=_cache_worker, args=(base, ext or "mp3", track, source, name, artist), daemon=True
    ).start()


@app.get("/api/cache")
def api_cache_lookup():
    name = (request.args.get("name") or "").strip()
    artist = (request.args.get("artist") or "").strip()
    if not name:
        return jsonify({"error": "缺少曲名"}), 400
    path = _cache_file_for(name, artist)
    if not path:
        return jsonify({"hit": False})
    qs = f"name={quote(name)}&artist={quote(artist)}"
    return jsonify({"hit": True, "url": f"/api/cache/file?{qs}", "ext": path.suffix.lstrip(".")})


@app.get("/api/cache/file")
def api_cache_file():
    name = (request.args.get("name") or "").strip()
    artist = (request.args.get("artist") or "").strip()
    path = _cache_file_for(name, artist)
    if not path or not path.is_file():
        return jsonify({"error": "缓存不存在"}), 404
    return send_file(path, conditional=True)


@app.get("/api/local-track")
def api_local_track():
    """已下载到 E:\\行星音乐\\歌曲 的曲子：直接播本地文件，不用再去音源解析。"""
    name = (request.args.get("name") or "").strip()
    artist = (request.args.get("artist") or "").strip()
    if not name:
        return jsonify({"error": "缺少曲名"}), 400
    path = _find_song_file(name, artist)
    if not path:
        return jsonify({"hit": False})
    qs = f"name={quote(name)}&artist={quote(artist)}"
    return jsonify({"hit": True, "url": f"/api/local-file?{qs}", "ext": Path(path).suffix.lstrip(".")})


@app.get("/api/local-file")
def api_local_file():
    name = (request.args.get("name") or "").strip()
    artist = (request.args.get("artist") or "").strip()
    path = _find_song_file(name, artist)
    if not path or not Path(path).is_file():
        return jsonify({"error": "本地文件不存在"}), 404
    return send_file(path, conditional=True)


@app.post("/api/cache")
def api_cache_add():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    artist = str(data.get("artist") or "").strip()
    if not name:
        return jsonify({"error": "缺少曲名"}), 400
    if _cache_file_for(name, artist):
        return jsonify({"hit": True})
    # 已经下载到「歌曲」文件夹的，就不用再往缓存里存一份了
    if _find_song_file(name, artist):
        return jsonify({"hit": True, "local": True})
    track = None
    token = str(data.get("token") or "")
    if token:
        with _tracks_lock:
            track = _tracks.get(token)
    _start_cache(track, str(data.get("source") or ""), name, artist, str(data.get("ext") or "mp3"))
    return jsonify({"queued": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="127.0.0.1", port=port, threaded=True)
