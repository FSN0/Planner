#!/usr/bin/env python3
"""Deja los assets de marca con tamaño web (se ejecuta tras el recorte en sync_brand_assets.sh).

Los originales de logos_signaplan/ se quedan a resolución completa; aquí solo se
reducen las copias que sirve la web (app/static/img/brand/). Un logo de 4 MB en
la cabecera hunde la carga y el SEO.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _pil_util import open_image_or_none, require_pil  # noqa: E402

SCRIPT = "optimize_brand_web.py"
Image = require_pil(SCRIPT)

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "app" / "static" / "img" / "brand"

# nombre -> ancho máximo (px). Los logos se pintan a ≤240 px de ancho: 3x cubre pantallas retina.
LOGOS = {
    "logo-horizontal.png": 720,
    "logo-horizontal-on-dark.png": 900,
    "logo-wordmark.png": 720,
    "logo-mark.png": 256,
}
WALLPAPER_SRC = "wallpaper.png"
WALLPAPER_JPG = "wallpaper.jpg"
WALLPAPER_MAX_W = 1920


def _shrink(im, max_w):
    if im.width <= max_w:
        return im
    h = round(im.height * max_w / im.width)
    return im.resize((max_w, h), Image.LANCZOS)


def main() -> None:
    for name, max_w in LOGOS.items():
        path = DEST / name
        im = open_image_or_none(SCRIPT, path)
        if im is None:
            continue
        before = path.stat().st_size
        out = _shrink(im.convert("RGBA"), max_w)
        if out.size == im.size and before < 150_000:
            continue
        out.save(path, optimize=True)
        print(f"wrote {name} {im.size}->{out.size} {before // 1024}KB->{path.stat().st_size // 1024}KB")

    src = DEST / WALLPAPER_SRC
    im = open_image_or_none(SCRIPT, src)
    if im is not None:
        out = _shrink(im.convert("RGB"), WALLPAPER_MAX_W)
        jpg = DEST / WALLPAPER_JPG
        out.save(jpg, "JPEG", quality=78, optimize=True, progressive=True)
        print(f"wrote {WALLPAPER_JPG} {out.size} {jpg.stat().st_size // 1024}KB")


if __name__ == "__main__":
    main()
