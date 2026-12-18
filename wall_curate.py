"""影像库清理：去掉重复图（近似重复）与不合格条目，重新编号。

用法：
    python wall_curate.py            # 清理全部专辑
    python wall_curate.py org-eso    # 只清某个
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(r"E:\行星音乐\影像图片")

# 二次清理用的硬否决：人物、会议、室内、城市夜景
JUNK = re.compile(
    r"(team|staff|people|person|visitor|tourist|group|delegat|ambassador|minister|"
    r"conference|meeting|ceremony|signing|handshake|award|press|interview|briefing|"
    r"control room|console|desk|office|corridor|interior|indoor|lobby|lab\b|laboratory|"
    r"headquarter|building|facade|entrance|street|city|skyline|skytree|hotel|mall|shop|"
    r"airport|harbour|harbor|bridge|park\b|garden|coaster|amusement|ferris|festival|"
    r"fireworks|neon|illumination|light show|traffic|road|car\b|bus\b|truck|"
    r"poster|chart|diagram|infographic|illustration|drawing|logo|map\b|screenshot|"
    r"plaque|sign|board|ticket|souvenir|gift|book|magazine|newspaper)",
    re.I,
)
# 命中这些词说明是实景大片，允许放过上面的宽泛否决
KEEP = re.compile(
    r"(milky way|night sky|star trail|starry|aurora|nebula|galaxy|deep field|"
    r"observatory|telescope dome|dish|antenna|array|VLT|ALMA|paranal|la silla|"
    r"subaru|keck|parkes|effelsberg|jodrell|xinglong|LAMOST|FAST\b|nanshan)",
    re.I,
)


def ahash(path: Path) -> int:
    try:
        im = Image.open(path).convert("L").resize((16, 16), Image.LANCZOS)
    except Exception:
        return 0
    px = list(im.getdata())
    avg = sum(px) / len(px)
    bits = 0
    for i, v in enumerate(px[:256]):
        if v >= avg:
            bits |= 1 << i
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def curate(album_dir: Path) -> tuple[int, int, int]:
    info_path = album_dir / "info.json"
    if not info_path.exists():
        return (0, 0, 0)
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception:
        return (0, 0, 0)
    items = info.get("items") or []
    kept = []
    hashes: list[int] = []
    dropped_junk = 0
    dropped_dup = 0

    for it in items:
        fname = it.get("file")
        if not fname:
            continue
        path = album_dir / fname
        if not path.exists():
            continue
        title = it.get("title") or ""
        if JUNK.search(title) and not KEEP.search(title):
            path.unlink(missing_ok=True)
            (album_dir / "thumb" / fname).unlink(missing_ok=True)
            dropped_junk += 1
            continue
        h = ahash(path)
        if any(hamming(h, o) <= 6 for o in hashes):
            path.unlink(missing_ok=True)
            (album_dir / "thumb" / fname).unlink(missing_ok=True)
            dropped_dup += 1
            continue
        hashes.append(h)
        kept.append(it)

    # 重新编号 01..N，避免空号
    for idx, it in enumerate(kept, 1):
        old = it.get("file")
        new = f"{idx:02d}.jpg"
        if old != new:
            src, dst = album_dir / old, album_dir / new
            if src.exists() and not dst.exists():
                src.replace(dst)
                th_src, th_dst = album_dir / "thumb" / old, album_dir / "thumb" / new
                if th_src.exists():
                    th_src.replace(th_dst)
                it["file"] = new
                it["thumb"] = f"thumb/{new}"
    # 清理多余的旧文件
    valid = {it["file"] for it in kept}
    for p in album_dir.glob("*.jpg"):
        if p.name not in valid:
            p.unlink(missing_ok=True)
    for p in (album_dir / "thumb").glob("*.jpg"):
        if p.name not in valid:
            p.unlink(missing_ok=True)

    info["items"] = kept
    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return (len(kept), dropped_junk, dropped_dup)


def main() -> None:
    targets = sys.argv[1:]
    total = 0
    for d in sorted(ROOT.iterdir()):
        if not d.is_dir():
            continue
        if targets and d.name not in targets:
            continue
        kept, junk, dup = curate(d)
        total += kept
        print(f"{d.name:>15}  留 {kept:>2}  删垃圾 {junk:>2}  删重复 {dup:>2}")
    print(f"{'合计':>15}  {total:>2}")


if __name__ == "__main__":
    main()