# Product photos

Put a photo of the actual product here, named by its SKU, for example `VAL-SC12.jpg`, `WH-IS-MP.webp`
or `TNK-1000.png`. Then rebuild the manifest:

    python scripts/product_images.py

The script converts every photo to an optimised square WebP on a white background (`<SKU>.webp`, 900 px,
with the original kept untouched in `originals/`) and writes `manifest.json`. The storefront reads that
manifest at start-up. Products with a photo show it on cards, in search, in the cart and on the product
page with zoom. Products without one keep their illustration.

Use only photos you are allowed to use: your own shots, or supplier and manufacturer images you have
written permission for. Photos copied from other shops' websites are not allowed.

Tips for consistent photos: shoot on a plain white or light-grey background, centre the item and fill
about 80% of the frame, and use daylight or two soft lights. Phone photos are fine.
