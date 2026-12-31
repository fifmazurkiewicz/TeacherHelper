"""Small square previews for the file library."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps

THUMBNAIL_PX = 128
MAX_DECODED_PIXELS = 25_000_000


def make_thumbnail(raw: bytes) -> bytes:
    """Center-cropped WebP. Raises on anything that is not a reasonably sized raster image."""
    with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP", "GIF")) as source:
        source.draft("RGB", (THUMBNAIL_PX * 2, THUMBNAIL_PX * 2))  # JPEG: decode at reduced scale
        if source.width * source.height > MAX_DECODED_PIXELS:
            raise ValueError("image too large for a thumbnail")
        upright = ImageOps.exif_transpose(source).convert("RGBA")
    out = BytesIO()
    ImageOps.fit(upright, (THUMBNAIL_PX, THUMBNAIL_PX)).save(out, "WEBP", quality=75)
    return out.getvalue()
