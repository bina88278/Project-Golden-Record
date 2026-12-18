"""生成影像库缩略图总览（每行一个专辑），方便快速检查图片质量。"""
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(r"E:\行星音乐\影像图片")
COLS = 10
TW, TH = 168, 105
GAP = 6
LABEL_H = 26


def main() -> None:
    albums = sorted([p for p in ROOT.iterdir() if p.is_dir()])
    rows = []
    for album in albums:
        thumbs = sorted((album / "thumb").glob("*.jpg"))
        if not thumbs:
            continue
        rows.append((album.name, thumbs[:COLS]))
    if not rows:
        print("没有图片")
        return
    W = COLS * TW + (COLS + 1) * GAP
    H = len(rows) * (TH + LABEL_H + GAP) + GAP
    sheet = Image.new("RGB", (W, H), (18, 18, 20))
    draw = ImageDraw.Draw(sheet)
    for r, (name, thumbs) in enumerate(rows):
        y = GAP + r * (TH + LABEL_H + GAP)
        draw.text((GAP, y + 4), f"{name}  ({len(thumbs)} in view)", fill=(235, 235, 235))
        for c, t in enumerate(thumbs):
            try:
                im = Image.open(t).convert("RGB")
            except Exception:
                continue
            im.thumbnail((TW, TH), Image.LANCZOS)
            x = GAP + c * (TW + GAP)
            sheet.paste(im, (x, y + LABEL_H))
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(r"C:\Users\滨\AppData\Local\Temp\sheet.jpg")
    sheet.save(out, "JPEG", quality=86)
    print(f"saved {out} {sheet.width}x{sheet.height}")


if __name__ == "__main__":
    main()