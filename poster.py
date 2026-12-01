"""Render Moctale Meter badges onto catalog posters."""

from __future__ import annotations

from io import BytesIO
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont

import api_client as moctale

FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
COLORS: dict[str, tuple[int, int, int]] = {
    "PERFECT": (165, 105, 255),
    "POSITIVE": (75, 205, 130),
    "NEUTRAL": (240, 185, 70),
    "NEGATIVE": (235, 90, 95),
}


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype(FONT_PATH, size)
    except OSError:
        return ImageFont.load_default()


def _load_image(url: str | None) -> Image.Image:
    if url:
        try:
            request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(request, timeout=12) as response:
                return Image.open(BytesIO(response.read())).convert("RGBA")
        except Exception:
            pass
    return Image.new("RGBA", (300, 450), (20, 20, 28, 255))


def badge_poster(detail: moctale.ContentDetail) -> bytes:
    image = _load_image(detail.poster_url).convert("RGBA")
    width, height = image.size
    strip = max(48, int(height * 0.13))
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rectangle([0, height - strip, width, height], fill=(8, 8, 12, 220))
    color = COLORS.get(detail.meter.verdict or "", (140, 140, 160))
    draw.rectangle([0, height - strip, width, height - strip + 6], fill=color + (255,))

    label = f"{detail.meter.score}% {detail.meter.verdict_label or 'Moctale'}"
    draw.text(
        (14, height - strip // 2),
        label,
        font=_font(max(13, int(width * 0.075))),
        anchor="lm",
        fill=(255, 255, 255, 255),
    )
    draw.text(
        (width - 14, height - strip // 2),
        "MOCTALE",
        font=_font(max(10, int(width * 0.045))),
        anchor="rm",
        fill=(220, 220, 230, 255),
    )

    output = BytesIO()
    Image.alpha_composite(image, overlay).convert("RGB").save(output, "PNG", optimize=True)
    return output.getvalue()
