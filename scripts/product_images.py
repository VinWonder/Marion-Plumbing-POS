"""Build frontend/img/products/manifest.json from product photos named by SKU.

    python scripts/product_images.py            # convert new photos + rewrite the manifest
    python scripts/product_images.py --check    # list SKUs in the database that still have no photo

Each <SKU>.(jpg|jpeg|png|webp) is moved to originals/ and rendered as <SKU>.webp: 900x900, the product
centred on white, so every card has the same frame regardless of the source photo's shape.

Products without their own photo fall back to an illustrative stock photo from stock/<SKU>.webp (free-licence
photos of the same kind of item, credited in stock/CREDITS.md). Those entries carry "illustrative": true so
the shop can label them. A real photo always wins over a stock one.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "frontend" / "img" / "products"
ORIGINALS = DIR / "originals"
STOCK = DIR / "stock"
SIZE = 900
SKU_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,39}$")
SOURCE_EXT = {".jpg", ".jpeg", ".png", ".webp"}


def render(src: Path, dst: Path) -> None:
    im = ImageOps.exif_transpose(Image.open(src))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, "white")
        im = Image.alpha_composite(bg, im)
    im = im.convert("RGB")
    im.thumbnail((int(SIZE * 0.9), int(SIZE * 0.9)), Image.LANCZOS)
    canvas = Image.new("RGB", (SIZE, SIZE), "white")
    canvas.paste(im, ((SIZE - im.width) // 2, (SIZE - im.height) // 2))
    canvas.save(dst, "WEBP", quality=82, method=6)


def build() -> dict[str, dict]:
    DIR.mkdir(parents=True, exist_ok=True)
    ORIGINALS.mkdir(exist_ok=True)
    for src in sorted(DIR.iterdir()):
        if not src.is_file() or src.suffix.lower() not in SOURCE_EXT:
            continue
        sku = src.stem.upper()
        if not SKU_RE.match(sku):
            print(f"skip {src.name}: name it by SKU, e.g. VAL-SC12.jpg", file=sys.stderr)
            continue
        if src.suffix.lower() == ".webp" and src.stem == sku and any(ORIGINALS.glob(f"{sku}.*")):
            continue                                    # our own output from an earlier run
        original = ORIGINALS / f"{sku}{src.suffix.lower()}"
        src.replace(original)
        render(original, DIR / f"{sku}.webp")
        print(f"converted {src.name} -> {sku}.webp")
    manifest = {p.stem: {"src": f"img/products/{p.name}"} for p in sorted(DIR.glob("*.webp")) if SKU_RE.match(p.stem)}
    own = len(manifest)
    for p in sorted(STOCK.glob("*.webp")) if STOCK.is_dir() else []:
        if SKU_RE.match(p.stem) and p.stem not in manifest:
            manifest[p.stem] = {"src": f"img/products/stock/{p.name}", "illustrative": True}
    manifest = dict(sorted(manifest.items()))
    (DIR / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    print(f"manifest.json: {own} own photo(s), {len(manifest) - own} illustrative stock photo(s)")
    return manifest


def check(manifest: dict[str, dict]) -> None:
    sys.path.insert(0, str(ROOT))
    from ml.db import connect
    with connect() as conn:
        skus = [r[0] for r in conn.execute("SELECT sku FROM products WHERE is_active ORDER BY sku")]
    missing = [s for s in skus if s not in manifest]
    stock = [s for s in skus if manifest.get(s, {}).get("illustrative")]
    print(f"{len(skus) - len(missing) - len(stock)}/{len(skus)} products have their own photo, {len(stock)} use a stock photo")
    for s in stock:
        print("  stock photo:", s)
    for s in missing:
        print("  missing:", s)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="also list products without a photo")
    args = parser.parse_args()
    built = build()
    if args.check:
        check(built)
