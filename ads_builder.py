"""Dynamic ChurchTools Events + Transparent-PNG Canva Overlay Ads Slide Builder.

Generates 1920x1080 JPEG slides for WorshipTools Presenter ("Werbung" presentation):
- Optional Canva PDF/PPTX special ad slides (rendered externally via pdftoppm/LibreOffice).
- ChurchTools upcoming events overview slide(s) ("Nächste Termine").
- ChurchTools per-event detail slides (with uncropped event flyer & optional QR code).
- Transparent-PNG social/info overlays (Website, WhatsApp Community, Instagram) alpha-composited
  directly onto the current Sunday's logo-free background slide.
"""

from __future__ import annotations

import base64
import copy
import html
import io
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

try:
    import qrcode
    from qrcode.constants import ERROR_CORRECT_M
except ImportError:  # pragma: no cover - optional graceful fallback
    qrcode = None
    ERROR_CORRECT_M = None

logger = logging.getLogger(__name__)

SLIDE_WIDTH = 1920
SLIDE_HEIGHT = 1080

GERMAN_WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
GERMAN_MONTHS_SHORT = (
    "", "Jan", "Feb", "Mär", "Apr", "Mai", "Jun",
    "Jul", "Aug", "Sep", "Okt", "Nov", "Dez",
)

DEFAULT_ADS_CONFIG: Dict[str, Any] = {
    "default_mode": "canva",
    "calendars": [],
    "exclude_calendars": [],
    "days_ahead": 21,
    "exclude_internal": True,
    "exclude_ical_calendars": True,
    "exclude_titles": [],
    "exclude_current_service": True,
    "deduplicate": True,
    "include_overview": True,
    "overview_eyebrow": "TERMINE",
    "overview_title": "Nächste Termine",
    "overview_max_per_slide": 5,
    "overview_max_slides": 3,
    "detail_mode": "rich",  # "rich" | "all" | "image_only" | "none"
    "max_events": 15,
    "max_detail_slides": 6,
    "slide_order": ["canva", "ct_overview", "ct_details", "overlays"],
    "overlay_webhook_url": "",
    "use_n8n_overlay_webhook": False,
    "overlay_cache_seconds": 300,
    "overlay_dir": "",
    "clear_corner_retouch": False,
    "logo_mask_box": [0.84, 0.80, 1.0, 1.0],
    "background_blur_radius": 24,
    "timezone": "Europe/Berlin",
    "default_theme": "dark",
    "service_calendar_name": "Gottesdienst",
}

_BUNDLED_ANTON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Anton-Regular.ttf")

_FONT_CANDIDATES: Dict[str, List[str]] = {
    "regular": [
        "/usr/share/fonts/truetype/lato/Lato-Regular.ttf",
        "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Regular.ttf",
        "/usr/share/fonts/truetype/roboto/Roboto-Regular.ttf",
        "/usr/share/fonts/truetype/open-sans/OpenSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\calibri.ttf",
    ],
    "bold": [
        _BUNDLED_ANTON,
        "/usr/share/fonts/truetype/anton/Anton-Regular.ttf",
        "/app/fonts/Anton-Regular.ttf",
        r"C:\Windows\Fonts\Anton-Regular.ttf",
        "/usr/share/fonts/truetype/lato/Lato-Bold.ttf",
        "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Bold.ttf",
        "/usr/share/fonts/truetype/roboto/Roboto-Bold.ttf",
        "/usr/share/fonts/truetype/open-sans/OpenSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\calibrib.ttf",
    ],
    "black": [
        _BUNDLED_ANTON,
        "/usr/share/fonts/truetype/anton/Anton-Regular.ttf",
        "/app/fonts/Anton-Regular.ttf",
        r"C:\Windows\Fonts\Anton-Regular.ttf",
        "/usr/share/fonts/truetype/lato/Lato-Black.ttf",
        "/usr/share/fonts/truetype/lato/Lato-Bold.ttf",
        "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Black.ttf",
        "/usr/share/fonts/truetype/roboto/Roboto-Bold.ttf",
        "/usr/share/fonts/truetype/open-sans/OpenSans-ExtraBold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
    ],
}

_NAMED_COLORS: Dict[str, Tuple[int, int, int]] = {
    "black": (71, 85, 105),
    "white": (226, 232, 240),
    "red": (239, 68, 68),
    "blue": (59, 130, 246),
    "green": (16, 185, 129),
    "yellow": (245, 158, 11),
    "orange": (249, 115, 22),
    "purple": (139, 92, 246),
    "pink": (236, 72, 153),
    "teal": (20, 184, 166),
    "gray": (100, 116, 139),
    "grey": (100, 116, 139),
}


def merge_ads_config(full_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Merge config.yaml ads_builder section onto defaults."""
    cfg = copy.deepcopy(DEFAULT_ADS_CONFIG)
    if not isinstance(full_config, dict):
        return cfg
    ct_cfg = full_config.get("churchtools") or {}
    if isinstance(ct_cfg, dict):
        if ct_cfg.get("sync_timezone"):
            cfg["timezone"] = str(ct_cfg["sync_timezone"])
        if ct_cfg.get("calendar"):
            cfg["service_calendar_name"] = str(ct_cfg["calendar"])

    ads_section = full_config.get("ads_builder") or {}
    if isinstance(ads_section, dict):
        for k, v in ads_section.items():
            if v is not None:
                cfg[k] = copy.deepcopy(v)

    raw_mode = str(cfg.get("default_mode") or "canva").strip().lower()
    cfg["default_mode"] = raw_mode if raw_mode in ("canva", "churchtools", "hybrid") else "canva"
    raw_detail = str(cfg.get("detail_mode") or "rich").strip().lower()
    cfg["detail_mode"] = raw_detail if raw_detail in ("rich", "all", "image_only", "none") else "rich"
    if not isinstance(cfg.get("slide_order"), list) or not cfg["slide_order"]:
        cfg["slide_order"] = list(DEFAULT_ADS_CONFIG["slide_order"])
    return cfg


def extract_date_from_title(title: str) -> Optional[date]:
    """Extract DD.MM.YYYY or YYYY-MM-DD date from a title string."""
    text = str(title or "")
    m = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    m_iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass
    return None


def _get_tz(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or "Europe/Berlin")
    except Exception:
        return ZoneInfo("Europe/Berlin")


def parse_ct_datetime(raw: str, tz_name: str = "Europe/Berlin") -> Tuple[Optional[datetime], bool]:
    """Parse a ChurchTools date/timestamp into local timezone. Returns (dt, is_date_only)."""
    text = str(raw or "").strip()
    if not text:
        return None, False
    tz = _get_tz(tz_name)
    if len(text) == 10 and "T" not in text:
        try:
            d = date.fromisoformat(text)
            return datetime(d.year, d.month, d.day, tzinfo=tz), True
        except ValueError:
            return None, False
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz), False
    except ValueError:
        return None, False


def format_event_date_short(event: Dict[str, Any], tz_name: str = "Europe/Berlin") -> str:
    dt, date_only = parse_ct_datetime(event.get("start_raw") or "", tz_name)
    if not dt:
        return ""
    wd = GERMAN_WEEKDAYS[dt.weekday()]
    return f"{wd}, {dt.day:02d}.{dt.month:02d}."


def format_event_time_label(event: Dict[str, Any], tz_name: str = "Europe/Berlin") -> str:
    dt, date_only = parse_ct_datetime(event.get("start_raw") or "", tz_name)
    if not dt:
        return ""
    if event.get("all_day") or date_only:
        return "Ganztägig"
    return f"{dt.hour:02d}:{dt.minute:02d} Uhr"


def format_event_datetime_long(event: Dict[str, Any], tz_name: str = "Europe/Berlin") -> str:
    dt_start, start_date_only = parse_ct_datetime(event.get("start_raw") or "", tz_name)
    if not dt_start:
        return ""
    wd = GERMAN_WEEKDAYS[dt_start.weekday()]
    mon = GERMAN_MONTHS_SHORT[dt_start.month]
    if event.get("all_day") or start_date_only:
        dt_end, _ = parse_ct_datetime(event.get("end_raw") or "", tz_name)
        if dt_end and dt_end.date() > dt_start.date():
            return f"{wd}, {dt_start.day}. {mon} – {GERMAN_WEEKDAYS[dt_end.weekday()]}, {dt_end.day}. {GERMAN_MONTHS_SHORT[dt_end.month]}"
        return f"{wd}, {dt_start.day}. {mon} {dt_start.year} · Ganztägig"
    base = f"{wd}, {dt_start.day}. {mon} · {dt_start.hour:02d}:{dt_start.minute:02d}"
    dt_end, end_date_only = parse_ct_datetime(event.get("end_raw") or "", tz_name)
    if dt_end and not end_date_only and dt_end.date() == dt_start.date() and dt_end > dt_start:
        return f"{base}–{dt_end.hour:02d}:{dt_end.minute:02d} Uhr"
    return f"{base} Uhr"


def _parse_accent_color(raw: Optional[str], fallback: Tuple[int, int, int]) -> Tuple[int, int, int]:
    text = str(raw or "").strip().lower()
    if not text:
        return fallback
    if text in _NAMED_COLORS:
        return _NAMED_COLORS[text]
    hex_str = text.lstrip("#")
    if len(hex_str) == 3:
        hex_str = "".join(c * 2 for c in hex_str)
    if len(hex_str) == 6:
        try:
            r, g, b = int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16)
            # Avoid near-invisible dark accents on dark backgrounds
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            if lum < 30:
                return fallback
            return (r, g, b)
        except ValueError:
            pass
    return fallback


def _short_url_label(url: str) -> str:
    try:
        parsed = urlparse(url)
        host = (parsed.netloc or "").replace("www.", "")
        path = (parsed.path or "").rstrip("/")
        if len(path) > 22:
            path = path[:20] + "…"
        return f"{host}{path}" if host else url[:34]
    except Exception:
        return url[:34]


class FontBook:
    """Lazy-cached font resolver supporting Linux Docker and Windows font directories."""

    def __init__(self) -> None:
        self._paths: Dict[str, Optional[str]] = {}
        self._cache: Dict[Tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
        for weight, candidates in _FONT_CANDIDATES.items():
            found = next((p for p in candidates if os.path.exists(p)), None)
            self._paths[weight] = found

    def get(self, size: int, weight: str = "regular") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        key = (weight, int(size))
        if key in self._cache:
            return self._cache[key]
        path = self._paths.get(weight) or self._paths.get("bold") or self._paths.get("regular")
        if path:
            try:
                font = ImageFont.truetype(path, size=int(size))
                self._cache[key] = font
                return font
            except Exception:
                pass
        font = ImageFont.load_default()
        self._cache[key] = font
        return font


def create_default_background(theme: str = "dark") -> Image.Image:
    """Generate a smooth 1920x1080 gradient background when no Sunday background is supplied."""
    w, h = SLIDE_WIDTH, SLIDE_HEIGHT
    if theme == "light":
        top_left = (244, 246, 251)
        bottom_right = (218, 226, 240)
        glow_color = (99, 102, 241, 32)
    else:
        top_left = (15, 23, 42)
        bottom_right = (30, 41, 59)
        glow_color = (56, 189, 248, 42)

    grad = Image.new("RGB", (w, h))
    px = Image.new("RGB", (2, 2))
    px.putdata([
        top_left,
        tuple(int((top_left[i] * 0.6 + bottom_right[i] * 0.4)) for i in range(3)),
        tuple(int((top_left[i] * 0.4 + bottom_right[i] * 0.6)) for i in range(3)),
        bottom_right,
    ])
    grad = px.resize((w, h), Image.Resampling.BILINEAR).convert("RGBA")

    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-260, -280, 960, 820), fill=glow_color)
    gd.ellipse((1180, 420, 2240, 1380), fill=glow_color)
    glow = glow.filter(ImageFilter.GaussianBlur(140))
    return Image.alpha_composite(grad, glow).convert("RGB")


def _retouch_corner_logo(img: Image.Image, box_norm: List[float]) -> Image.Image:
    """Smoothly soften/cover the bottom-right corner logo region when falling back to Clear."""
    if not box_norm or len(box_norm) != 4:
        return img
    w, h = img.size
    x0 = max(0, min(w - 2, int(round(float(box_norm[0]) * w))))
    y0 = max(0, min(h - 2, int(round(float(box_norm[1]) * h))))
    x1 = max(x0 + 2, min(w, int(round(float(box_norm[2]) * w))))
    y1 = max(y0 + 2, min(h, int(round(float(box_norm[3]) * h))))
    bw, bh = x1 - x0, y1 - y0
    if bw < 8 or bh < 8:
        return img

    # Sample strips immediately left and above the logo box to estimate local background color/gradient
    strip_w = max(8, min(32, x0))
    strip_h = max(8, min(32, y0))
    left_strip = img.crop((max(0, x0 - strip_w), y0, x0, y1)).resize((bw, bh), Image.Resampling.BILINEAR)
    top_strip = img.crop((x0, max(0, y0 - strip_h), x1, y0)).resize((bw, bh), Image.Resampling.BILINEAR)
    patch = Image.blend(left_strip, top_strip, 0.5).filter(ImageFilter.GaussianBlur(18))

    # Feather the top and left edges of the patch so it blends smoothly without a hard seam
    mask = Image.new("L", (bw, bh), 255)
    feather = min(36, bw // 3, bh // 3)
    md = ImageDraw.Draw(mask)
    for i in range(feather):
        alpha = int(255 * (i + 1) / feather)
        md.line([(i, 0), (i, bh)], fill=alpha)
    for j in range(feather):
        alpha = int(255 * (j + 1) / feather)
        for i in range(bw):
            cur = mask.getpixel((i, j))
            if alpha < cur:
                mask.putpixel((i, j), alpha)

    out = img.copy()
    out.paste(patch, (x0, y0), mask)
    return out


def prepare_background(
    background_bytes: Optional[bytes],
    is_clear_fallback: bool = False,
    clear_corner_retouch: bool = False,
    logo_mask_box: Optional[List[float]] = None,
    default_theme: str = "dark",
    blur_radius: float = DEFAULT_ADS_CONFIG["background_blur_radius"],
) -> Image.Image:
    """Load, cover-crop, and optionally soft-blur the Sunday background image to 1920x1080 RGB."""
    if background_bytes:
        try:
            with Image.open(io.BytesIO(background_bytes)) as raw:
                if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                    base = Image.new("RGBA", raw.size, (15, 23, 42, 255))
                    rgb = Image.alpha_composite(base, raw.convert("RGBA")).convert("RGB")
                else:
                    rgb = raw.convert("RGB")
                bg = ImageOps.fit(rgb, (SLIDE_WIDTH, SLIDE_HEIGHT), method=Image.Resampling.LANCZOS)
        except Exception as e:
            logger.warning("Could not decode ads background image (%s); using default gradient", e)
            bg = create_default_background(theme=default_theme)
    else:
        bg = create_default_background(theme=default_theme)

    if is_clear_fallback and clear_corner_retouch and background_bytes:
        bg = _retouch_corner_logo(bg, logo_mask_box or DEFAULT_ADS_CONFIG["logo_mask_box"])

    radius = max(0.0, float(blur_radius or 0.0))
    if radius > 0.0:
        bg = bg.filter(ImageFilter.GaussianBlur(radius=radius))
    return bg


def analyze_background_theme(bg_img: Image.Image) -> Dict[str, Any]:
    """Select a background-harmonized light-on-dark or dark-on-light palette without clashing colors."""
    sample = bg_img.crop((120, 100, SLIDE_WIDTH - 120, SLIDE_HEIGHT - 100)).resize((64, 36)).convert("RGB")
    pixels = list(sample.get_flattened_data()) if hasattr(sample, "get_flattened_data") else list(sample.getdata())
    n_px = max(len(pixels), 1)
    avg_r = sum(r for r, _, _ in pixels) / n_px
    avg_g = sum(g for _, g, _ in pixels) / n_px
    avg_b = sum(b for _, _, b in pixels) / n_px
    avg_lum = 0.2126 * avg_r + 0.7152 * avg_g + 0.0722 * avg_b
    is_dark = avg_lum < 140.0

    if is_dark:
        # Tint frosted glass subtly from the background's own hue so cards belong to the slide
        card_r = max(10, min(48, int(round(avg_r * 0.42))))
        card_g = max(12, min(48, int(round(avg_g * 0.42))))
        card_b = max(12, min(48, int(round(avg_b * 0.42))))
        accent_r = min(255, int(round(avg_r * 0.28 + 185)))
        accent_g = min(255, int(round(avg_g * 0.28 + 185)))
        accent_b = min(255, int(round(avg_b * 0.28 + 185)))
        return {
            "name": "dark",
            "luminance": round(avg_lum, 1),
            "scrim": (0, 0, 0, 28),
            "card_fill": (card_r, card_g, card_b, 170),
            "card_border": (255, 255, 255, 44),
            "text_primary": (250, 251, 252, 255),
            "text_secondary": (218, 224, 230, 255),
            "text_muted": (176, 184, 192, 255),
            "accent": (accent_r, accent_g, accent_b),
            "divider": (255, 255, 255, 38),
        }

    accent_r = max(20, int(round(avg_r * 0.25)))
    accent_g = max(24, int(round(avg_g * 0.25)))
    accent_b = max(28, int(round(avg_b * 0.25)))
    return {
        "name": "light",
        "luminance": round(avg_lum, 1),
        "scrim": (255, 255, 255, 44),
        "card_fill": (255, 255, 255, 200),
        "card_border": (15, 23, 42, 28),
        "text_primary": (18, 22, 28, 255),
        "text_secondary": (64, 72, 82, 255),
        "text_muted": (110, 118, 128, 255),
        "accent": (accent_r, accent_g, accent_b),
        "divider": (15, 23, 42, 26),
    }


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: Any) -> float:
    bbox = draw.textbbox((0, 0), text, font=font)
    return float(bbox[2] - bbox[0])


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    max_width: int,
    max_lines: int = 3,
) -> List[str]:
    """Word-wrap text respecting explicit newlines, truncating the last line with an ellipsis."""
    cleaned = re.sub(r"\r\n?", "\n", str(text or "")).strip()
    if not cleaned or max_lines <= 0:
        return []

    paragraphs = [p.strip() for p in cleaned.split("\n")]
    lines: List[str] = []
    truncated = False

    for para in paragraphs:
        if not para:
            if lines and lines[-1] != "" and len(lines) < max_lines:
                lines.append("")
            continue
        words = para.split()
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if _text_width(draw, candidate, font) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                    if len(lines) >= max_lines:
                        truncated = True
                        current = ""
                        break
                # Hard-break an overly long single word
                if _text_width(draw, word, font) > max_width:
                    part = ""
                    for ch in word:
                        if _text_width(draw, part + ch + "…", font) <= max_width:
                            part += ch
                        else:
                            lines.append(part + "…")
                            truncated = True
                            part = ""
                            break
                    current = part
                    if truncated and len(lines) >= max_lines:
                        break
                else:
                    current = word
        if truncated and len(lines) >= max_lines:
            break
        if current:
            lines.append(current)
            if len(lines) >= max_lines:
                truncated = (para != paragraphs[-1])
                break

    if truncated and lines:
        last = lines[-1].rstrip(" .,;:-–…")
        while last and _text_width(draw, last + "…", font) > max_width:
            last = last[:-1].rstrip()
        lines[-1] = (last + "…") if last else "…"
    return lines[:max_lines]


def _draw_alpha_line(
    canvas: Image.Image,
    xy: List[Tuple[int, int]],
    fill: Tuple[int, int, int, int],
    width: int = 2,
) -> None:
    """Alpha-composite a soft translucent line cleanly onto an RGBA canvas."""
    x0, y0 = xy[0]
    x1, y1 = xy[1]
    pad = max(4, width + 2)
    lx0 = max(0, min(x0, x1) - pad)
    ly0 = max(0, min(y0, y1) - pad)
    lx1 = min(canvas.width, max(x0, x1) + pad)
    ly1 = min(canvas.height, max(y0, y1) + pad)
    if lx1 <= lx0 or ly1 <= ly0:
        return
    layer = Image.new("RGBA", (lx1 - lx0, ly1 - ly0), (0, 0, 0, 0))
    ImageDraw.Draw(layer).line([(x0 - lx0, y0 - ly0), (x1 - lx0, y1 - ly0)], fill=fill, width=width)
    canvas.alpha_composite(layer, (lx0, ly0))


def _draw_frosted_card(
    canvas: Image.Image,
    raw_bg: Image.Image,
    box: Tuple[int, int, int, int],
    radius: int,
    fill_rgba: Tuple[int, int, int, int],
    border_rgba: Tuple[int, int, int, int],
    blur_radius: int = 18,
    accent_bar_rgb: Optional[Tuple[int, int, int]] = None,
) -> None:
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w <= 2 or h <= 2:
        return

    # Subtle drop shadow
    shadow_pad = 18
    shadow_layer = Image.new("RGBA", (w + shadow_pad * 2, h + shadow_pad * 2), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    sd.rounded_rectangle(
        (shadow_pad, shadow_pad + 6, shadow_pad + w, shadow_pad + h + 6),
        radius=radius,
        fill=(0, 0, 0, 52),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(12))
    canvas.alpha_composite(shadow_layer, (max(0, x0 - shadow_pad), max(0, y0 - shadow_pad)))

    # Frosted blurred background patch
    crop = raw_bg.crop((x0, y0, x1, y1)).convert("RGBA")
    blurred = crop.filter(ImageFilter.GaussianBlur(blur_radius))
    tint = Image.new("RGBA", (w, h), fill_rgba)
    panel = Image.alpha_composite(blurred, tint)

    # Optional left accent bar clipped cleanly inside rounded card
    if accent_bar_rgb:
        bar = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bd = ImageDraw.Draw(bar)
        bd.rectangle((0, 0, 10, h), fill=(*accent_bar_rgb, 255))
        panel = Image.alpha_composite(panel, bar)

    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    canvas.paste(panel, (x0, y0), mask)

    border_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(border_layer).rounded_rectangle(box, radius=radius, outline=border_rgba, width=2)
    canvas.alpha_composite(border_layer)


def _draw_calendar_icon(
    draw: ImageDraw.ImageDraw, x: int, y: int, size: int, color: Tuple[int, int, int, int]
) -> None:
    stroke = max(2, size // 11)
    top = y + size // 5
    draw.rounded_rectangle((x, top, x + size, y + size), radius=max(3, size // 7), outline=color, width=stroke)
    draw.line([(x, top + size // 4), (x + size, top + size // 4)], fill=color, width=stroke)
    p1 = x + size // 4
    p2 = x + size - size // 4
    draw.line([(p1, y), (p1, top + stroke)], fill=color, width=stroke)
    draw.line([(p2, y), (p2, top + stroke)], fill=color, width=stroke)


def _draw_pin_icon(
    draw: ImageDraw.ImageDraw, x: int, y: int, size: int, color: Tuple[int, int, int, int]
) -> None:
    stroke = max(2, size // 11)
    cx = x + size // 2
    r = size // 3
    cy = y + r + stroke
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=stroke)
    draw.line([(cx - r + 2, cy + r - 3), (cx, y + size)], fill=color, width=stroke)
    draw.line([(cx + r - 2, cy + r - 3), (cx, y + size)], fill=color, width=stroke)
    ir = max(2, r // 3)
    draw.ellipse((cx - ir, cy - ir, cx + ir, cy + ir), fill=color)


def _image_to_jpeg_tuple(img: Image.Image) -> Tuple[bytes, int, int]:
    rgb = img.convert("RGB")
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=92, subsampling=0)
    return (buf.getvalue(), rgb.width, rgb.height)


def make_qr_image(url: str, size: int = 220) -> Optional[Image.Image]:
    """Generate a crisp high-contrast QR code RGBA image, or None if unavailable."""
    target = str(url or "").strip()
    if not target or qrcode is None:
        return None
    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=ERROR_CORRECT_M,
            box_size=8,
            border=2,
        )
        qr.add_data(target)
        qr.make(fit=True)
        qr_img = qr.make_image(fill_color="#0f172a", back_color="white").convert("RGBA")
        return qr_img.resize((size, size), Image.Resampling.NEAREST)
    except Exception as e:
        logger.warning("QR generation failed for %s: %s", target, e)
        return None


def _round_image(img: Image.Image, radius: int) -> Image.Image:
    rgba = img.convert("RGBA")
    mask = Image.new("L", rgba.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, rgba.width - 1, rgba.height - 1), radius=radius, fill=255)
    out = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    out.paste(rgba, (0, 0), mask)
    return out


def _fit_event_poster(img_bytes: bytes, target_size: Tuple[int, int]) -> Optional[Image.Image]:
    """Display an event flyer/poster UNCROPPED inside a rounded frame with a soft blurred backing."""
    tw, th = target_size
    try:
        with Image.open(io.BytesIO(img_bytes)) as raw:
            if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                bg_white = Image.new("RGBA", raw.size, (255, 255, 255, 255))
                src = Image.alpha_composite(bg_white, raw.convert("RGBA")).convert("RGB")
            else:
                src = raw.convert("RGB")
            # Blurred ambient cover backing (only visible if image aspect differs from frame)
            backing = ImageOps.fit(src, (tw, th), method=Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(26))
            overlay = Image.new("RGBA", (tw, th), (15, 23, 42, 60))
            frame = Image.alpha_composite(backing.convert("RGBA"), overlay)
            fg = ImageOps.contain(src, (tw, th), method=Image.Resampling.LANCZOS)
            ox = (tw - fg.width) // 2
            oy = (th - fg.height) // 2
            frame.paste(fg, (ox, oy))
            return _round_image(frame, radius=28)
    except Exception as e:
        logger.warning("Failed to prepare event poster image: %s", e)
        return None


def _fit_thumbnail(img_bytes: bytes, size: int, focus: Tuple[float, float] = (0.5, 0.5)) -> Optional[Image.Image]:
    try:
        with Image.open(io.BytesIO(img_bytes)) as raw:
            src = raw.convert("RGB")
            thumb = ImageOps.fit(src, (size, size), method=Image.Resampling.LANCZOS, centering=focus)
            return _round_image(thumb, radius=16)
    except Exception:
        return None


def render_overview_slides(
    bg_img: Image.Image,
    theme: Dict[str, Any],
    events: List[Dict[str, Any]],
    config: Dict[str, Any],
    image_cache: Optional[Dict[str, Optional[bytes]]] = None,
    window_label: str = "",
) -> List[Tuple[bytes, int, int]]:
    """Render 1..N overview slides ('Nächste Termine') onto the Sunday background."""
    if not events:
        return []
    fonts = FontBook()
    tz_name = str(config.get("timezone") or "Europe/Berlin")
    per_slide = max(1, min(6, int(config.get("overview_max_per_slide", 5))))
    max_slides = max(1, int(config.get("overview_max_slides", 3)))
    title_text = str(config.get("overview_title") or "Nächste Termine")

    chunks = [events[i:i + per_slide] for i in range(0, len(events), per_slide)][:max_slides]
    total_pages = len(chunks)
    slides_out: List[Tuple[bytes, int, int]] = []

    margin_x = 96
    content_w = SLIDE_WIDTH - margin_x * 2

    for page_idx, chunk in enumerate(chunks, start=1):
        canvas = bg_img.convert("RGBA")
        scrim = Image.new("RGBA", canvas.size, theme["scrim"])
        canvas = Image.alpha_composite(canvas, scrim)
        draw = ImageDraw.Draw(canvas, "RGBA")

        # Clean header (no blue eyebrow)
        f_title = fonts.get(84, "black")
        f_meta = fonts.get(32, "bold")
        draw.text((margin_x, 66), title_text, font=f_title, fill=theme["text_primary"])

        # Right-aligned date window / page counter
        right_parts = []
        if window_label:
            right_parts.append(window_label)
        if total_pages > 1:
            right_parts.append(f"{page_idx} / {total_pages}")
        if right_parts:
            meta_text = "   ·   ".join(right_parts)
            mw = _text_width(draw, meta_text, f_meta)
            draw.text(
                (SLIDE_WIDTH - margin_x - mw, 114),
                meta_text,
                font=f_meta,
                fill=theme["text_muted"],
            )

        # Subtle header underline
        _draw_alpha_line(canvas, [(margin_x, 186), (margin_x + content_w, 186)], fill=theme["divider"], width=2)
        draw = ImageDraw.Draw(canvas, "RGBA")

        # Dynamic card proportions based on how many rows appear on this slide
        list_top = 224
        bottom_limit = SLIDE_HEIGHT - 84
        available_h = bottom_limit - list_top
        n_rows = len(chunk)

        if n_rows == 1:
            card_h = 370
            gap = 0
            f_date = fonts.get(58, "black")
            f_time = fonts.get(30, "regular")
            f_event_title = fonts.get(66, "bold")
            f_event_sub = fonts.get(30, "regular")
            f_desc = fonts.get(26, "regular")
            date_col_w = 270
            radius = 32
        elif n_rows == 2:
            card_h = 250
            gap = 32
            f_date = fonts.get(48, "black")
            f_time = fonts.get(27, "regular")
            f_event_title = fonts.get(52, "bold")
            f_event_sub = fonts.get(27, "regular")
            f_desc = fonts.get(24, "regular")
            date_col_w = 250
            radius = 28
        elif n_rows == 3:
            card_h = 200
            gap = 24
            f_date = fonts.get(42, "black")
            f_time = fonts.get(25, "regular")
            f_event_title = fonts.get(44, "bold")
            f_event_sub = fonts.get(25, "regular")
            f_desc = None
            date_col_w = 236
            radius = 26
        else:
            gap = 18
            card_h = min(158, max(124, (available_h - gap * max(0, n_rows - 1)) // max(1, n_rows)))
            f_date = fonts.get(38, "black")
            f_time = fonts.get(24, "regular")
            f_event_title = fonts.get(40, "bold")
            f_event_sub = fonts.get(24, "regular")
            f_desc = None
            date_col_w = 228
            radius = 24

        total_cards_h = card_h * n_rows + gap * max(0, n_rows - 1)
        start_y = list_top + max(0, (available_h - total_cards_h) // 2) if n_rows <= 3 else list_top

        for row_idx, ev in enumerate(chunk):
            cy0 = start_y + row_idx * (card_h + gap)
            cy1 = cy0 + card_h
            cx0, cx1 = margin_x, margin_x + content_w

            _draw_frosted_card(
                canvas,
                bg_img,
                (cx0, cy0, cx1, cy1),
                radius=radius,
                fill_rgba=theme["card_fill"],
                border_rgba=theme["card_border"],
                accent_bar_rgb=None,
            )
            draw = ImageDraw.Draw(canvas, "RGBA")

            # Date column
            date_str = format_event_date_short(ev, tz_name)
            time_str = format_event_time_label(ev, tz_name)
            date_col_x = cx0 + 48
            db = draw.textbbox((0, 0), date_str, font=f_date)
            tb_time = draw.textbbox((0, 0), time_str, font=f_time)
            date_block_h = (db[3] - db[1]) + 14 + (tb_time[3] - tb_time[1])
            dy = cy0 + (card_h - date_block_h) // 2
            draw.text((date_col_x, dy - db[1]), date_str, font=f_date, fill=theme["text_primary"])
            draw.text((date_col_x, dy + (db[3] - db[1]) + 14 - tb_time[1]), time_str, font=f_time, fill=theme["text_secondary"])

            # Vertical hairline divider
            div_x = date_col_x + date_col_w + 20
            vpad = max(26, card_h // 6)
            _draw_alpha_line(canvas, [(div_x, cy0 + vpad), (div_x, cy1 - vpad)], fill=theme["divider"], width=2)
            draw = ImageDraw.Draw(canvas, "RGBA")

            # Right accessory: thumbnail if cached
            right_reserve = 48
            img_url = ev.get("image_url")
            thumb_img = None
            if img_url and image_cache and image_cache.get(img_url):
                thumb_pad = max(18, min(36, card_h // 9))
                thumb_size = card_h - thumb_pad * 2
                thumb_img = _fit_thumbnail(
                    image_cache[img_url] or b"",
                    thumb_size,
                    focus=ev.get("image_focus") or (0.5, 0.5),
                )
            if thumb_img is not None:
                thumb_pad = (card_h - thumb_img.height) // 2
                tx = cx1 - thumb_pad - thumb_img.width
                ty = cy0 + thumb_pad
                canvas.alpha_composite(thumb_img, (tx, ty))
                right_reserve = thumb_img.width + thumb_pad + 36
                draw = ImageDraw.Draw(canvas, "RGBA")

            # Title, subtitle/location, and optional description preview on 1-2 event hero cards
            text_x = div_x + 40
            text_max_w = max(260, (cx1 - right_reserve) - text_x)
            title_lines = wrap_text(draw, ev.get("title") or "Termin", f_event_title, text_max_w, max_lines=1)
            sub_parts = []
            if ev.get("subtitle"):
                sub_parts.append(ev["subtitle"])
            if ev.get("location"):
                sub_parts.append(ev["location"])
            sub_text = "  ·  ".join(sub_parts)
            sub_lines = wrap_text(draw, sub_text, f_event_sub, text_max_w, max_lines=1) if sub_text else []

            desc_lines: List[str] = []
            if f_desc is not None and ev.get("description"):
                desc_lines = wrap_text(draw, ev["description"], f_desc, text_max_w, max_lines=2 if n_rows == 1 else 1)

            # Measure block height to center vertically cleanly
            et_bbox = draw.textbbox((0, 0), title_lines[0], font=f_event_title)
            et_h = et_bbox[3] - et_bbox[1]
            sub_h = 0
            if sub_lines:
                sb_bbox = draw.textbbox((0, 0), sub_lines[0], font=f_event_sub)
                sub_h = 12 + (sb_bbox[3] - sb_bbox[1])
            desc_h = (20 + len(desc_lines) * 34) if desc_lines else 0
            total_text_h = et_h + sub_h + desc_h
            ty_cur = cy0 + (card_h - total_text_h) // 2

            draw.text((text_x, ty_cur - et_bbox[1]), title_lines[0], font=f_event_title, fill=theme["text_primary"])
            ty_cur += et_h
            if sub_lines:
                sb_bbox = draw.textbbox((0, 0), sub_lines[0], font=f_event_sub)
                ty_cur += 12
                draw.text((text_x, ty_cur - sb_bbox[1]), sub_lines[0], font=f_event_sub, fill=theme["text_secondary"])
                ty_cur += (sb_bbox[3] - sb_bbox[1])
            if desc_lines and f_desc is not None:
                ty_cur += 20
                for dl in desc_lines:
                    draw.text((text_x, ty_cur), dl, font=f_desc, fill=theme["text_muted"])
                    ty_cur += 34

        slides_out.append(_image_to_jpeg_tuple(canvas))

    return slides_out


def render_detail_slide(
    bg_img: Image.Image,
    theme: Dict[str, Any],
    event: Dict[str, Any],
    config: Dict[str, Any],
    event_image_bytes: Optional[bytes] = None,
) -> Tuple[bytes, int, int]:
    """Render an individual event detail slide with content-fitted height and harmonized colors."""
    fonts = FontBook()
    tz_name = str(config.get("timezone") or "Europe/Berlin")
    poster = _fit_event_poster(event_image_bytes, (720, 720)) if event_image_bytes else None
    link = str(event.get("link") or "").strip()

    canvas = bg_img.convert("RGBA")
    canvas = Image.alpha_composite(canvas, Image.new("RGBA", canvas.size, theme["scrim"]))
    measure = ImageDraw.Draw(canvas, "RGBA")

    margin_x = 96
    title_text = str(event.get("title") or "Termin").strip()
    subtitle_text = str(event.get("subtitle") or "").strip()
    desc_text = str(event.get("description") or "").strip()
    dt_label = format_event_datetime_long(event, tz_name)
    loc_label = " · ".join(
        p for p in (event.get("location_name") or "", event.get("location_address") or "") if p
    )

    if poster is not None:
        card_x0, card_x1 = margin_x, 1068
        pad_x_left = 56
        pad_x_right = 52
        tx = card_x0 + pad_x_left
        inner_w = card_x1 - tx - pad_x_right
        qr_size = 128
        has_qr = bool(link and qrcode is not None)
    else:
        card_x0, card_x1 = margin_x + 48, SLIDE_WIDTH - margin_x - 48
        pad_x_left = 72
        tx = card_x0 + pad_x_left
        has_qr = bool(link and qrcode is not None)
        qr_panel_w = 300 if has_qr else 0
        inner_w = (card_x1 - 72 - qr_panel_w) - tx - (48 if qr_panel_w else 0)
        qr_size = 224

    # Scale typography smoothly when text is concise so cards feel rich and intentional
    is_compact = len(desc_text) < 120
    title_font = fonts.get(74 if poster is None else (72 if is_compact else 62), "black")
    title_lines = wrap_text(measure, title_text, title_font, inner_w, max_lines=2)
    if len(title_lines) > 2 or (title_lines and title_lines[-1].endswith("…")):
        title_font = fonts.get(52, "black")
        title_lines = wrap_text(measure, title_text, title_font, inner_w, max_lines=2)
    title_line_h = int(getattr(title_font, "size", 60) * 1.14)

    f_sub = fonts.get(34 if is_compact else 30, "bold")
    sub_lines = wrap_text(measure, subtitle_text, f_sub, inner_w, max_lines=2) if subtitle_text else []

    f_info = fonts.get(30, "bold")
    f_loc = fonts.get(26, "regular")
    loc_lines = wrap_text(measure, loc_label, f_loc, inner_w - 44, max_lines=2) if loc_label else []

    f_desc = fonts.get(28 if is_compact else 26, "regular")
    desc_line_h = 40 if is_compact else 38
    desc_lines = wrap_text(measure, desc_text, f_desc, inner_w, max_lines=7) if desc_text else []

    # Calculate natural content height for tight, balanced vertical centering
    content_h = len(title_lines) * title_line_h
    if sub_lines:
        content_h += 8 + len(sub_lines) * 40
    content_h += 48  # divider spacing
    if dt_label:
        content_h += 48
    if loc_lines:
        content_h += len(loc_lines) * 38 + 8
    if desc_lines:
        content_h += 16 + len(desc_lines) * desc_line_h
    if poster is not None and has_qr:
        content_h += 32 + (qr_size + 24)

    pad_y = 62
    min_card_h = 430
    max_card_h = SLIDE_HEIGHT - 200  # 880
    card_h = max(min_card_h, min(max_card_h, content_h + pad_y * 2))

    # Clamp description lines if card hit max height
    if content_h + pad_y * 2 > max_card_h and desc_lines:
        overflow_lines = (content_h + pad_y * 2 - max_card_h + desc_line_h - 1) // desc_line_h
        keep = max(1, len(desc_lines) - overflow_lines)
        desc_lines = wrap_text(measure, desc_text, f_desc, inner_w, max_lines=keep)

    card_y0 = (SLIDE_HEIGHT - card_h) // 2
    card_y1 = card_y0 + card_h
    card_box = (card_x0, card_y0, card_x1, card_y1)

    _draw_frosted_card(
        canvas, bg_img, card_box, radius=32,
        fill_rgba=theme["card_fill"], border_rgba=theme["card_border"],
        accent_bar_rgb=None,
    )

    if poster is not None:
        px = 1104
        py = (SLIDE_HEIGHT - poster.height) // 2
        ps = Image.new("RGBA", (poster.width + 48, poster.height + 48), (0, 0, 0, 0))
        ImageDraw.Draw(ps).rounded_rectangle(
            (24, 30, 24 + poster.width, 30 + poster.height), radius=28, fill=(0, 0, 0, 88)
        )
        ps = ps.filter(ImageFilter.GaussianBlur(18))
        canvas.alpha_composite(ps, (px - 24, py - 24))
        canvas.alpha_composite(poster, (px, py))

    draw = ImageDraw.Draw(canvas, "RGBA")
    y = card_y0 + pad_y

    # Title
    for line in title_lines:
        draw.text((tx, y), line, font=title_font, fill=theme["text_primary"])
        y += title_line_h

    # Subtitle
    if sub_lines:
        y += 8
        for line in sub_lines:
            draw.text((tx, y), line, font=f_sub, fill=theme["text_secondary"])
            y += 40

    y += 22
    _draw_alpha_line(canvas, [(tx, y), (tx + inner_w, y)], fill=theme["divider"], width=2)
    draw = ImageDraw.Draw(canvas, "RGBA")
    y += 26

    # Date & time row
    if dt_label:
        _draw_calendar_icon(draw, tx, y + 7, 26, (*theme["accent"], 255))
        draw.text((tx + 44, y), dt_label, font=f_info, fill=theme["text_primary"])
        y += 48

    # Location row
    if loc_lines:
        _draw_pin_icon(draw, tx, y + 5, 26, (*theme["accent"], 255))
        for i, line in enumerate(loc_lines):
            draw.text((tx + 44, y), line, font=f_loc, fill=theme["text_secondary"])
            y += 38 if i < len(loc_lines) - 1 else 46

    # Wrapped description
    if desc_lines:
        y += 14
        for line in desc_lines:
            draw.text((tx, y), line, font=f_desc, fill=theme["text_secondary"])
            y += desc_line_h

    # QR Code block when link is present
    qr_img = make_qr_image(link, size=qr_size) if has_qr else None
    if qr_img is not None:
        if poster is not None:
            pad = 12
            qx = tx
            qy = card_y1 - pad_y - (qr_size + pad * 2)
            draw.rounded_rectangle(
                (qx, qy, qx + qr_size + pad * 2, qy + qr_size + pad * 2),
                radius=16, fill=(255, 255, 255, 255),
            )
            canvas.alpha_composite(qr_img, (qx + pad, qy + pad))
            draw = ImageDraw.Draw(canvas, "RGBA")
            lx = qx + qr_size + pad * 2 + 28
            draw.text((lx, qy + 30), "Mehr Infos & Anmeldung", font=fonts.get(28, "bold"), fill=theme["text_primary"])
            draw.text((lx, qy + 78), _short_url_label(link), font=fonts.get(22, "regular"), fill=theme["text_muted"])
        else:
            pad = 16
            panel_w = qr_size + pad * 2
            qx = card_box[2] - 72 - panel_w
            qy = card_y0 + (card_h - (panel_w + 76)) // 2
            draw.rounded_rectangle(
                (qx, qy, qx + panel_w, qy + panel_w),
                radius=22, fill=(255, 255, 255, 255),
            )
            canvas.alpha_composite(qr_img, (qx + pad, qy + pad))
            draw = ImageDraw.Draw(canvas, "RGBA")
            label1 = "Mehr Infos"
            l1w = _text_width(draw, label1, fonts.get(26, "bold"))
            draw.text((qx + (panel_w - l1w) / 2, qy + panel_w + 18), label1, font=fonts.get(26, "bold"), fill=theme["text_primary"])
            label2 = _short_url_label(link)
            l2w = _text_width(draw, label2, fonts.get(20, "regular"))
            draw.text((qx + (panel_w - l2w) / 2, qy + panel_w + 52), label2, font=fonts.get(20, "regular"), fill=theme["text_muted"])

    return _image_to_jpeg_tuple(canvas)


def render_overlay_slide(bg_img: Image.Image, overlay_png_bytes: bytes) -> Optional[Tuple[bytes, int, int]]:
    """Alpha-composite a transparent PNG overlay directly onto the untouched logo-free background."""
    try:
        with Image.open(io.BytesIO(overlay_png_bytes)) as raw:
            overlay = raw.convert("RGBA")
    except Exception as e:
        logger.warning("Could not decode transparent overlay PNG: %s", e)
        return None

    target_ratio = SLIDE_WIDTH / SLIDE_HEIGHT
    ov_ratio = overlay.width / max(overlay.height, 1)
    overlay_canvas = Image.new("RGBA", (SLIDE_WIDTH, SLIDE_HEIGHT), (0, 0, 0, 0))
    if abs(ov_ratio - target_ratio) <= 0.02:
        resized = overlay.resize((SLIDE_WIDTH, SLIDE_HEIGHT), Image.Resampling.LANCZOS)
        overlay_canvas.paste(resized, (0, 0))
    else:
        fitted = ImageOps.contain(overlay, (SLIDE_WIDTH, SLIDE_HEIGHT), method=Image.Resampling.LANCZOS)
        ox = (SLIDE_WIDTH - fitted.width) // 2
        oy = (SLIDE_HEIGHT - fitted.height) // 2
        overlay_canvas.paste(fitted, (ox, oy))

    composited = Image.alpha_composite(bg_img.convert("RGBA"), overlay_canvas).convert("RGB")
    return _image_to_jpeg_tuple(composited)


@dataclass
class AdsBuildResult:
    slides: List[Tuple[bytes, int, int]] = field(default_factory=list)
    labels: List[str] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)
    stats: Dict[str, Any] = field(default_factory=dict)


class AdsSlideBuilder:
    """Fetches ChurchTools events, manages transparent-PNG overlays, and composes Presenter ad decks."""

    def __init__(self) -> None:
        self._overlay_cache: Dict[str, Tuple[float, List[Tuple[str, bytes]]]] = {}

    @staticmethod
    def _last_bg_path(data_dir: str) -> str:
        return os.path.join(data_dir, "ads_last_background.png")

    @staticmethod
    def _overlay_cache_dir(data_dir: str) -> str:
        return os.path.join(data_dir, "ads_overlays_cache")

    @staticmethod
    def get_overlay_dir(config: Dict[str, Any], data_dir: str) -> str:
        custom = str(config.get("overlay_dir") or "").strip()
        return custom if custom else os.path.join(data_dir, "ads_overlays")

    def save_last_background(self, bg_bytes: bytes, data_dir: str) -> None:
        if not bg_bytes:
            return
        try:
            os.makedirs(data_dir, exist_ok=True)
            with open(self._last_bg_path(data_dir), "wb") as fp:
                fp.write(bg_bytes)
        except Exception as e:
            logger.warning("Failed to persist last ads background: %s", e)

    def load_last_background(self, data_dir: str) -> Optional[bytes]:
        path = self._last_bg_path(data_dir)
        if os.path.exists(path):
            try:
                with open(path, "rb") as fp:
                    return fp.read()
            except Exception as e:
                logger.warning("Failed to load last ads background: %s", e)
        return None

    def _load_pngs_from_dir(self, folder: str) -> List[Tuple[str, bytes]]:
        if not folder or not os.path.isdir(folder):
            return []
        items: List[Tuple[str, bytes]] = []
        for fname in sorted(os.listdir(folder)):
            if not fname.lower().endswith(".png"):
                continue
            fpath = os.path.join(folder, fname)
            if os.path.isfile(fpath):
                try:
                    with open(fpath, "rb") as fp:
                        items.append((fname, fp.read()))
                except Exception as e:
                    logger.warning("Failed to read overlay %s: %s", fpath, e)
        return items

    def _save_disk_overlay_cache(self, data_dir: str, items: List[Tuple[str, bytes]]) -> None:
        cache_dir = self._overlay_cache_dir(data_dir)
        try:
            os.makedirs(cache_dir, exist_ok=True)
            for fname in os.listdir(cache_dir):
                if fname.lower().endswith(".png"):
                    try:
                        os.unlink(os.path.join(cache_dir, fname))
                    except OSError:
                        pass
            for idx, (label, data) in enumerate(items, start=1):
                safe = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_") or f"overlay_{idx}.png"
                if not safe.lower().endswith(".png"):
                    safe += ".png"
                with open(os.path.join(cache_dir, f"{idx:02d}_{safe}"), "wb") as fp:
                    fp.write(data)
        except Exception as e:
            logger.warning("Failed to cache overlays on disk: %s", e)

    def load_overlays(
        self,
        config: Dict[str, Any],
        data_dir: str,
        explicit_bytes: Optional[List[Tuple[str, bytes]]] = None,
        explicit_urls: Optional[List[Any]] = None,
        n8n_base_url: str = "",
        n8n_secret: str = "",
        force_refresh: bool = False,
    ) -> Tuple[List[Tuple[str, bytes]], str]:
        """Resolve transparent-PNG overlays. Returns ([(name, png_bytes), ...], source_label)."""
        # 1. Explicit bytes passed inline in request
        if explicit_bytes:
            return list(explicit_bytes), "request_files"

        # 2. Explicit URLs passed in request
        if explicit_urls:
            downloaded: List[Tuple[str, bytes]] = []
            for idx, entry in enumerate(explicit_urls, start=1):
                if isinstance(entry, dict):
                    url = str(entry.get("url") or "").strip()
                    name = str(entry.get("name") or f"overlay_{idx}.png").strip()
                else:
                    url = str(entry or "").strip()
                    name = f"overlay_{idx}.png"
                if not url:
                    continue
                try:
                    resp = requests.get(url, timeout=45)
                    resp.raise_for_status()
                    downloaded.append((name, resp.content))
                except Exception as e:
                    logger.warning("Failed to download explicit overlay %s: %s", name, e)
            if downloaded:
                return downloaded, "request_urls"

        # 3. Configured webhook URL (or n8n /canva-static-ads when opted in)
        webhook_url = (
            str(config.get("overlay_webhook_url") or "").strip()
            or os.environ.get("ADS_OVERLAY_WEBHOOK_URL", "").strip()
        )
        if not webhook_url and config.get("use_n8n_overlay_webhook") and n8n_base_url:
            webhook_url = f"{n8n_base_url.rstrip('/')}/canva-static-ads"

        if webhook_url:
            ttl = max(0, int(config.get("overlay_cache_seconds", 300)))
            now = time.monotonic()
            cached = self._overlay_cache.get(webhook_url)
            if not force_refresh and cached and (now - cached[0]) < ttl:
                return list(cached[1]), "webhook_cache"
            try:
                headers = {}
                if n8n_secret:
                    headers["X-Portal-Secret"] = n8n_secret
                resp = requests.get(webhook_url, headers=headers, timeout=60)
                resp.raise_for_status()
                payload = resp.json()
                raw_urls = payload.get("urls") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
                downloaded = []
                for idx, entry in enumerate(raw_urls or [], start=1):
                    if isinstance(entry, dict):
                        url = str(entry.get("url") or "").strip()
                        label = str(entry.get("name") or f"social_{idx}.png").strip()
                    else:
                        url = str(entry or "").strip()
                        label = f"social_{idx}.png"
                    if not url:
                        continue
                    img_resp = requests.get(url, timeout=45)
                    img_resp.raise_for_status()
                    downloaded.append((label, img_resp.content))
                if downloaded:
                    self._overlay_cache[webhook_url] = (now, downloaded)
                    self._save_disk_overlay_cache(data_dir, downloaded)
                    return downloaded, "webhook"
            except Exception as e:
                logger.warning("Overlay webhook %s failed (%s); checking cache/local folder", webhook_url, e)
                disk_cached = self._load_pngs_from_dir(self._overlay_cache_dir(data_dir))
                if disk_cached:
                    return disk_cached, "webhook_disk_fallback"

        # 4. Local fallback overlay directory
        local_items = self._load_pngs_from_dir(self.get_overlay_dir(config, data_dir))
        if local_items:
            return local_items, "local_dir"

        return [], "none"

    def fetch_events(
        self,
        ct_client: Any,
        config: Dict[str, Any],
        reference_date: Optional[date] = None,
        overrides: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Fetch, filter, and deduplicate upcoming ChurchTools events."""
        eff = copy.deepcopy(config)
        if overrides:
            for k, v in overrides.items():
                if v is not None:
                    eff[k] = v

        tz_name = str(eff.get("timezone") or "Europe/Berlin")
        tz = _get_tz(tz_name)
        ref = reference_date or datetime.now(tz).date()
        days_ahead = max(1, int(eff.get("days_ahead", 21)))
        from_date = ref.isoformat()
        to_date = (ref + timedelta(days=days_ahead)).isoformat()

        cal_refs = eff.get("calendars") or []
        exclude_cal_refs = {str(x).strip().lower() for x in (eff.get("exclude_calendars") or []) if str(x).strip()}
        exclude_ical = bool(eff.get("exclude_ical_calendars", True))
        include_internal = not bool(eff.get("exclude_internal", True))

        calendar_ids: Optional[List[int]] = None
        if cal_refs:
            calendar_ids = ct_client.resolve_calendar_ids(cal_refs)
            if not calendar_ids:
                return [], {
                    "from_date": from_date,
                    "to_date": to_date,
                    "calendars_used": [],
                    "raw_count": 0,
                    "filtered_count": 0,
                }

        raw_events = ct_client.get_appointments(
            calendar_ids=calendar_ids,
            from_date=from_date,
            to_date=to_date,
            include_internal=include_internal,
            exclude_ical_calendars=exclude_ical,
        ) or []

        exclude_patterns = [str(p).strip().lower() for p in (eff.get("exclude_titles") or []) if str(p).strip()]
        exclude_current_service = bool(eff.get("exclude_current_service", True))
        service_cal_name = str(eff.get("service_calendar_name") or "Gottesdienst").strip().lower()
        deduplicate = bool(eff.get("deduplicate", True))
        max_events = max(1, int(eff.get("max_events", 15)))

        filtered: List[Dict[str, Any]] = []
        seen_keys = set()
        calendars_used = set()

        for ev in raw_events:
            title = str(ev.get("title") or "").strip()
            title_low = title.lower()
            cal_name = str(ev.get("calendar_name") or "").strip()
            cal_id_str = str(ev.get("calendar_id") or "")

            if exclude_cal_refs and (cal_name.lower() in exclude_cal_refs or cal_id_str in exclude_cal_refs):
                continue
            if exclude_patterns and any(pat in title_low for pat in exclude_patterns):
                continue

            dt, date_only = parse_ct_datetime(ev.get("start_raw") or "", tz_name)
            if exclude_current_service and reference_date is not None and dt is not None:
                if dt.date() == reference_date and cal_name.lower() == service_cal_name:
                    if not ev.get("all_day") and not date_only and dt.hour < 13:
                        continue

            date_key = dt.date().isoformat() if dt else str(ev.get("start_raw") or "")[:10]
            if deduplicate:
                key = (title_low, date_key)
                if key in seen_keys:
                    continue
                seen_keys.add(key)

            ev_copy = dict(ev)
            ev_copy["date_short"] = format_event_date_short(ev, tz_name)
            ev_copy["time_label"] = format_event_time_label(ev, tz_name)
            ev_copy["datetime_long"] = format_event_datetime_long(ev, tz_name)
            filtered.append(ev_copy)
            if cal_name:
                calendars_used.add(cal_name)
            if len(filtered) >= max_events:
                break

        meta = {
            "from_date": from_date,
            "to_date": to_date,
            "calendars_used": sorted(calendars_used),
            "raw_count": len(raw_events),
            "filtered_count": len(filtered),
        }
        return filtered, meta

    def _select_detail_events(self, events: List[Dict[str, Any]], config: Dict[str, Any]) -> List[Dict[str, Any]]:
        detail_mode = str(config.get("detail_mode") or "rich").strip().lower()
        max_details = max(0, int(config.get("max_detail_slides", 6)))
        if detail_mode == "none" or max_details == 0:
            return []
        selected: List[Dict[str, Any]] = []
        for ev in events:
            if detail_mode == "all":
                ok = True
            elif detail_mode == "image_only":
                ok = bool(ev.get("image_url"))
            else:  # "rich"
                ok = bool(ev.get("image_url") or (ev.get("description") or "").strip() or ev.get("link"))
            if ok:
                selected.append(ev)
            if len(selected) >= max_details:
                break
        return selected

    def build_deck(
        self,
        events: List[Dict[str, Any]],
        background_bytes: Optional[bytes],
        canva_slides: Optional[List[Tuple[bytes, int, int]]] = None,
        overlay_images: Optional[List[Tuple[str, bytes]]] = None,
        config: Optional[Dict[str, Any]] = None,
        image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
        is_clear_fallback: bool = False,
        default_theme: str = "dark",
        window_label: str = "",
    ) -> AdsBuildResult:
        """Render and assemble all slide sections in configured slide_order."""
        cfg = merge_ads_config({"ads_builder": config or {}}) if config else merge_ads_config()
        if config and "timezone" in config:
            cfg["timezone"] = config["timezone"]

        try:
            blur_radius = max(0.0, float(cfg.get("background_blur_radius", DEFAULT_ADS_CONFIG["background_blur_radius"])))
        except (TypeError, ValueError):
            blur_radius = float(DEFAULT_ADS_CONFIG["background_blur_radius"])

        bg_img = prepare_background(
            background_bytes=background_bytes,
            is_clear_fallback=is_clear_fallback,
            clear_corner_retouch=bool(cfg.get("clear_corner_retouch", False)),
            logo_mask_box=cfg.get("logo_mask_box"),
            default_theme=default_theme or str(cfg.get("default_theme") or "dark"),
            blur_radius=blur_radius,
        )
        theme = analyze_background_theme(bg_img)

        # Prefetch unique event images once (shared between overview thumbnails & detail slides)
        image_cache: Dict[str, Optional[bytes]] = {}
        detail_events = self._select_detail_events(events, cfg)
        if image_fetcher:
            needed_urls = set()
            for ev in events:
                if ev.get("image_url"):
                    needed_urls.add(str(ev["image_url"]))
            for ev in detail_events:
                if ev.get("image_url"):
                    needed_urls.add(str(ev["image_url"]))
            for url in needed_urls:
                image_cache[url] = image_fetcher(url)

        sections: Dict[str, List[Tuple[bytes, int, int]]] = {
            "canva": [],
            "ct_overview": [],
            "ct_details": [],
            "overlays": [],
        }
        section_labels: Dict[str, List[str]] = {
            "canva": [],
            "ct_overview": [],
            "ct_details": [],
            "overlays": [],
        }

        if canva_slides:
            for idx, slide_tuple in enumerate(canva_slides, start=1):
                sections["canva"].append(slide_tuple)
                section_labels["canva"].append(f"Canva Folie {idx}")

        if cfg.get("include_overview", True) and events:
            ov_slides = render_overview_slides(
                bg_img=bg_img,
                theme=theme,
                events=events,
                config=cfg,
                image_cache=image_cache,
                window_label=window_label,
            )
            for idx, s in enumerate(ov_slides, start=1):
                sections["ct_overview"].append(s)
                section_labels["ct_overview"].append(
                    f"Übersicht ({idx}/{len(ov_slides)})" if len(ov_slides) > 1 else "Übersicht"
                )

        for ev in detail_events:
            img_bytes = image_cache.get(str(ev.get("image_url") or "")) if ev.get("image_url") else None
            s = render_detail_slide(
                bg_img=bg_img,
                theme=theme,
                event=ev,
                config=cfg,
                event_image_bytes=img_bytes,
            )
            sections["ct_details"].append(s)
            section_labels["ct_details"].append(f"Event: {ev.get('title') or 'Termin'}")

        if overlay_images:
            for idx, (label, png_bytes) in enumerate(overlay_images, start=1):
                s = render_overlay_slide(bg_img, png_bytes)
                if s is not None:
                    sections["overlays"].append(s)
                    clean_label = os.path.splitext(str(label or f"Overlay {idx}"))[0]
                    section_labels["overlays"].append(f"Overlay: {clean_label}")

        slides: List[Tuple[bytes, int, int]] = []
        labels: List[str] = []
        order = cfg.get("slide_order") or list(DEFAULT_ADS_CONFIG["slide_order"])
        seen_sections = set()
        for key in list(order) + list(sections.keys()):
            if key in seen_sections or key not in sections:
                continue
            seen_sections.add(key)
            slides.extend(sections[key])
            labels.extend(section_labels[key])

        stats = {
            "total_slides": len(slides),
            "canva_slides": len(sections["canva"]),
            "ct_overview_slides": len(sections["ct_overview"]),
            "ct_detail_slides": len(sections["ct_details"]),
            "overlay_slides": len(sections["overlays"]),
            "events_included": len(events),
            "theme": theme["name"],
            "background_luminance": theme["luminance"],
            "background_blur_radius": blur_radius,
            "background_is_clear_fallback": bool(is_clear_fallback),
            "background_used_default": background_bytes is None,
        }
        return AdsBuildResult(slides=slides, labels=labels, events=events, stats=stats)


def render_ads_preview_html(
    result: AdsBuildResult,
    meta: Dict[str, Any],
    overlay_source: str,
    background_source: str,
    query_params: Optional[Dict[str, str]] = None,
) -> str:
    """Render a self-contained HTML preview gallery for visually inspecting generated ad slides."""
    qp = query_params or {}
    days_val = html.escape(str(qp.get("days_ahead", "")))
    detail_mode = str(qp.get("detail_mode", "rich"))
    cards_html = []
    for idx, ((jpg_bytes, w, h), label) in enumerate(zip(result.slides, result.labels), start=1):
        b64 = base64.b64encode(jpg_bytes).decode("ascii")
        cards_html.append(
            f'<figure class="slide-card">'
            f'<img src="data:image/jpeg;base64,{b64}" alt="{html.escape(label)}" loading="lazy" />'
            f'<figcaption><span class="idx">#{idx}</span> {html.escape(label)}'
            f'<span class="dim">{w}×{h}</span></figcaption>'
            f'</figure>'
        )

    grid_html = "\n".join(cards_html) if cards_html else '<div class="empty">Keine Folien erzeugt. Prüfe Kalender-Filter oder Overlays.</div>'
    stats = result.stats
    cals = ", ".join(meta.get("calendars_used") or []) or "–"
    window_str = f"{meta.get('from_date', '')} bis {meta.get('to_date', '')}"

    def _opt(val: str, lbl: str) -> str:
        sel = " selected" if detail_mode == val else ""
        return f'<option value="{val}"{sel}>{html.escape(lbl)}</option>'

    return f"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Werbefolien-Vorschau</title>
<style>
  :root {{
    --bg: #0f172a; --card: #1e293b; --border: #334155;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #38bdf8;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 24px; background: var(--bg); color: var(--text); font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }}
  .wrap {{ max-width: 1480px; margin: 0 auto; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 16px; margin-bottom: 18px; }}
  h1 {{ margin: 0; font-size: 1.5rem; }}
  .sub {{ color: var(--muted); font-size: 0.9rem; margin-top: 4px; }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 18px; }}
  .pill {{ background: var(--card); border: 1px solid var(--border); border-radius: 999px; padding: 6px 12px; font-size: 0.82rem; color: var(--muted); }}
  .pill strong {{ color: var(--text); }}
  form {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
  input, select, button {{
    background: var(--card); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 10px; font-size: 0.88rem;
  }}
  button {{ background: var(--accent); color: #0f172a; border-color: var(--accent); font-weight: 700; cursor: pointer; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(460px, 1fr)); gap: 18px; }}
  .slide-card {{ margin: 0; background: var(--card); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }}
  .slide-card img {{ width: 100%; aspect-ratio: 16 / 9; object-fit: cover; display: block; background: #000; }}
  figcaption {{ padding: 10px 14px; font-size: 0.88rem; display: flex; align-items: center; gap: 8px; }}
  .idx {{ color: var(--accent); font-weight: 700; }}
  .dim {{ margin-left: auto; color: var(--muted); font-size: 0.78rem; }}
  .empty {{ padding: 48px; text-align: center; background: var(--card); border: 1px dashed var(--border); border-radius: 12px; color: var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Werbefolien-Vorschau</h1>
      <div class="sub">Zeitraum: {html.escape(window_str)} · Kalender: {html.escape(cals)}</div>
    </div>
    <form method="get">
      <input type="number" name="days_ahead" min="1" max="120" value="{days_val}" placeholder="Tage voraus" style="width: 115px;" />
      <select name="detail_mode">
        {_opt("rich", "Details: Bild / Text / Link")}
        {_opt("image_only", "Details: Nur mit Bild")}
        {_opt("all", "Details: Alle Events")}
        {_opt("none", "Keine Detail-Folien")}
      </select>
      <label style="font-size:0.84rem;color:var(--muted);display:flex;align-items:center;gap:5px;">
        <input type="checkbox" name="refresh" value="1" /> Overlays neu laden
      </label>
      <button type="submit">Aktualisieren</button>
    </form>
  </header>
  <div class="pills">
    <span class="pill">Folien: <strong>{stats.get('total_slides', 0)}</strong></span>
    <span class="pill">Übersicht: <strong>{stats.get('ct_overview_slides', 0)}</strong></span>
    <span class="pill">Events: <strong>{stats.get('ct_detail_slides', 0)}</strong> / {stats.get('events_included', 0)}</span>
    <span class="pill">Overlays: <strong>{stats.get('overlay_slides', 0)}</strong> ({html.escape(overlay_source)})</span>
    <span class="pill">Hintergrund: <strong>{html.escape(background_source)}</strong> · Theme: <strong>{html.escape(str(stats.get('theme', '')))}</strong> (Lum {stats.get('background_luminance', '')})</span>
  </div>
  <div class="grid">
    {grid_html}
  </div>
</div>
</body>
</html>"""
