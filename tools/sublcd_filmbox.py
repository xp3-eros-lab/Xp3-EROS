#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
"""OEM Minimal (Variant A) 176x176 4bpp film box bitmap generator for Fujifilm X-Pro3 Sub-LCD.

Matches exact TSK_COLORDOTLCD (0x010F1AF4) LPM013M126A hardware 4bpp memory layout:
- Dimensions: 176 x 176 pixels (88 bytes/row, 15,488 = 0x3C80 bytes total)
- Byte packing: even x -> high nibble (bits 4..7), odd x -> low nibble (bits 0..3)
- Hardware RGB111 nibble colors:
    0x0 = Black, 0x2 = Blue, 0x4 = Green, 0x6 = Cyan,
    0x8 = Red,   0xC = Yellow, 0xE = White
  NOTE: Nibble 0xA (Magenta) is the firmware transparent skip key (0x010F1DD4
  `cmp r2, #0xa`), so generated opaque bitmaps strictly avoid 0xA everywhere.

Safe zones measured on X-Pro3 hardware + stock glyphs (0x01510AD0, 0x015091D0):
- Y =   0..48  px: Live WB band (left flap X=0..24 under slot badge; dark d25 bed X=27..176 for WB text)
- Y =  50..111 px: Safe artwork band (brand/sub typography left + bold speed pill right)
- Y = 112..114 px: Minimal 2-3px divider accent rule
- Y = 114..175 px: 100% solid pure black (0x0) behind live ISO readout
"""

from __future__ import annotations

from dataclasses import dataclass
import pathlib
import numpy as np

try:
    from PIL import Image, ImageDraw, ImageFont

    _HAS_PIL = True
except ImportError:  # pragma: no cover
    _HAS_PIL = False

SUBLCD_WIDTH = 176
SUBLCD_HEIGHT = 176
SUBLCD_STRIDE = SUBLCD_WIDTH // 2  # 88 bytes/row
SUBLCD_BYTES = SUBLCD_STRIDE * SUBLCD_HEIGHT  # 15,488 bytes (0x3C80)

# Hardware 4-bit color nibbles (never use 0xA)
N_BLK = 0x0
N_BLU = 0x2
N_GRN = 0x4
N_CYN = 0x6
N_RED = 0x8
N_YLW = 0xC
N_WHT = 0xE

VALID_OPAQUE_NIBBLES = (N_BLK, N_BLU, N_GRN, N_CYN, N_RED, N_YLW, N_WHT)

# 2x2 Bayer pattern specs: either solid int nibble or tuple (fn_name, a, b)
Pattern = int | tuple[str, int, int]

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_OFL_FONT = str(_REPO_ROOT / "assets" / "fonts" / "Lato-Bold.ttf")

_FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "black": (
        _OFL_FONT,
        "DejaVuSans-Bold.ttf",
        "LiberationSans-Bold.ttf",
    ),
    "bold": (
        _OFL_FONT,
        "DejaVuSans-Bold.ttf",
        "LiberationSans-Bold.ttf",
    ),
    "narrow": (
        _OFL_FONT,
        "DejaVuSans-Bold.ttf",
        "LiberationSans-Bold.ttf",
    ),
}

# Fallback 5x7 crisp bitmap font when running without system TTF fonts
_FONT_5X7: dict[str, tuple[str, ...]] = {
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    ":": ("00000", "01100", "01100", "00000", "01100", "01100", "00000"),
    "/": ("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "&": ("01100", "10010", "10100", "01000", "10101", "10010", "01101"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11100", "10010", "10001", "10001", "10001", "10010", "11100"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
}


@dataclass(frozen=True)
class FilmBoxTheme:
    flap_col: Pattern
    stripe_col: Pattern
    wb_bed: Pattern
    mid_bg: Pattern
    badge_bg: Pattern
    brand_text: str
    brand_fg: Pattern
    sub_text: str
    sub_fg: Pattern
    hero_text: str
    hero_fg: Pattern
    rule_col: Pattern
    calib_bars: bool = False
    bars_palette: tuple[int, ...] = (N_RED, N_YLW, N_GRN, N_CYN, N_BLU)
    perf_strip: bool = False
    wb_line: Pattern | None = None
    badge_border: Pattern | None = None
    hero_size: int = 24
    eros_emblem: bool = False
    footer_left: str = ""
    footer_left_fg: Pattern = N_WHT
    footer_right: str = ""
    footer_right_fg: Pattern = N_CYN


_NAMED_THEMES: dict[str, FilmBoxTheme] = {
    "tungsten-hal": FilmBoxTheme(
        flap_col=N_CYN,
        stripe_col=N_YLW,
        wb_bed=("d25", N_CYN, N_BLK),
        wb_line=N_CYN,
        mid_bg=N_BLK,
        badge_bg=N_BLU,
        badge_border=N_YLW,
        brand_text="EROS",
        brand_fg=N_WHT,
        sub_text="TUNGSTEN",
        sub_fg=N_CYN,
        hero_text="T800",
        hero_fg=N_YLW,
        hero_size=22,
        rule_col=N_CYN,
        perf_strip=True,
        footer_left="3200K NIGHT",
        footer_left_fg=N_WHT,
        footer_right="HALATION ON",
        footer_right_fg=N_YLW,
    ),
    "daylight-hal": FilmBoxTheme(
        flap_col=N_CYN,
        stripe_col=N_YLW,
        wb_bed=("d12", N_YLW, N_BLK),
        wb_line=N_YLW,
        mid_bg=N_BLK,
        badge_bg=N_YLW,
        badge_border=N_WHT,
        brand_text="SOLAR",
        brand_fg=N_WHT,
        sub_text="DAYLIGHT",
        sub_fg=N_YLW,
        hero_text="800",
        hero_fg=N_BLK,
        hero_size=26,
        rule_col=N_YLW,
        perf_strip=True,
        footer_left="5500K AMBER",
        footer_left_fg=N_WHT,
        footer_right="HALATION ON",
        footer_right_fg=N_CYN,
    ),
    "cyber-teal": FilmBoxTheme(
        flap_col=N_RED,
        stripe_col=N_YLW,
        wb_bed=("d25", N_CYN, N_BLK),
        wb_line=N_RED,
        mid_bg=N_BLK,
        badge_bg=N_RED,
        badge_border=N_YLW,
        brand_text="TOKYO",
        brand_fg=N_WHT,
        sub_text="NEON NIGHT",
        sub_fg=N_CYN,
        hero_text="88",
        hero_fg=N_YLW,
        hero_size=28,
        rule_col=N_RED,
        calib_bars=True,
        bars_palette=(N_RED, N_YLW, N_CYN, N_BLU, N_RED),
        footer_left="TEAL / RED",
        footer_left_fg=N_WHT,
        footer_right="NO.03",
        footer_right_fg=N_YLW,
    ),
    "warm-portrait": FilmBoxTheme(
        flap_col=N_YLW,
        stripe_col=N_RED,
        wb_bed=("d12", N_YLW, N_BLK),
        wb_line=N_RED,
        mid_bg=N_BLK,
        badge_bg=N_YLW,
        brand_text="EROS",
        brand_fg=N_WHT,
        sub_text="SOFT SKIN",
        sub_fg=N_YLW,
        hero_text="400",
        hero_fg=N_BLK,
        hero_size=26,
        rule_col=N_YLW,
        footer_left="NATURAL SKIN",
        footer_left_fg=N_WHT,
        footer_right="NO.04",
        footer_right_fg=N_YLW,
    ),
    "slide-vivid": FilmBoxTheme(
        flap_col=N_RED,
        stripe_col=N_YLW,
        wb_bed=("d25", N_RED, N_BLK),
        wb_line=N_YLW,
        mid_bg=N_BLK,
        badge_bg=N_RED,
        badge_border=N_YLW,
        brand_text="EROS",
        brand_fg=N_WHT,
        sub_text="SLIDE POS",
        sub_fg=N_YLW,
        hero_text="64",
        hero_fg=N_YLW,
        hero_size=28,
        rule_col=N_YLW,
        calib_bars=True,
        bars_palette=(N_BLU, N_CYN, N_GRN, N_YLW, N_RED),
        footer_left="DEEP BLUE",
        footer_left_fg=N_WHT,
        footer_right="NO.05",
        footer_right_fg=N_CYN,
    ),
    "mono-contrast": FilmBoxTheme(
        flap_col=N_RED,
        stripe_col=N_WHT,
        wb_bed=N_BLK,
        wb_line=N_WHT,
        mid_bg=N_BLK,
        badge_bg=N_RED,
        badge_border=N_WHT,
        brand_text="EROS",
        brand_fg=N_WHT,
        sub_text="HI-MONO",
        sub_fg=N_WHT,
        hero_text="BW",
        hero_fg=N_WHT,
        hero_size=24,
        rule_col=N_RED,
        eros_emblem=True,
        footer_left="ORTHO STREET",
        footer_left_fg=N_WHT,
        footer_right="NO.06",
        footer_right_fg=N_RED,
    ),
    "vivid-chrome": FilmBoxTheme(
        flap_col=N_WHT,
        stripe_col=N_GRN,
        wb_bed=("d12", N_GRN, N_BLK),
        wb_line=N_GRN,
        mid_bg=N_BLK,
        badge_bg=N_GRN,
        badge_border=N_YLW,
        brand_text="CHROMA+",
        brand_fg=N_YLW,
        sub_text="VIVID POS",
        sub_fg=N_WHT,
        hero_text="100",
        hero_fg=N_BLK,
        hero_size=24,
        rule_col=N_GRN,
        calib_bars=True,
        bars_palette=(N_GRN, N_YLW, N_GRN, N_CYN, N_BLU),
        footer_left="LANDSCAPE",
        footer_left_fg=N_WHT,
        footer_right="NO.07",
        footer_right_fg=N_GRN,
    ),
    "identity-ref": FilmBoxTheme(
        flap_col=N_CYN,
        stripe_col=N_WHT,
        wb_bed=("d12", N_CYN, N_BLK),
        mid_bg=N_BLK,
        badge_bg=N_BLU,
        brand_text="IDENTITY",
        brand_fg=N_WHT,
        sub_text="12-BIT REF",
        sub_fg=N_CYN,
        hero_text="1:1",
        hero_fg=N_WHT,
        rule_col=N_CYN,
        calib_bars=True,
    ),
}

_FALLBACK_PALETTES: tuple[tuple[Pattern, Pattern, Pattern, Pattern, Pattern], ...] = (
    # (flap_col, stripe_col, wb_bed_col, badge_bg, hero_fg)
    (N_WHT, N_GRN, N_GRN, N_GRN, N_BLK),
    (N_CYN, N_BLU, N_CYN, N_BLU, N_WHT),
    (N_YLW, N_RED, N_YLW, N_YLW, N_BLK),
    (N_WHT, N_RED, N_RED, N_RED, N_WHT),
    (N_WHT, N_CYN, N_WHT, N_WHT, N_BLK),
)


def _eval_pattern(pat: Pattern, xx: np.ndarray, yy: np.ndarray) -> np.ndarray:
    if isinstance(pat, int):
        return np.full(xx.shape, pat, dtype=np.uint8)
    kind, a, b = pat
    if kind == "check":
        mask = ((xx ^ yy) & 1) == 0
        return np.where(mask, a, b).astype(np.uint8)
    if kind == "d25":
        mask = ((xx & 1) == 0) & ((yy & 1) == 0)
        return np.where(mask, a, b).astype(np.uint8)
    if kind == "d12":
        # 12.5% staggered fine dots (keeps bright primaries readable under white WB text)
        mask = ((yy & 1) == 0) & (((xx + ((yy >> 1) & 1) * 2) & 3) == 0)
        return np.where(mask, a, b).astype(np.uint8)
    raise ValueError(f"Unknown pattern kind: {kind}")


def _fill_rect(grid: np.ndarray, x0: int, y0: int, x1: int, y1: int, pat: Pattern) -> None:
    x0c = max(0, x0)
    y0c = max(0, y0)
    x1c = min(SUBLCD_WIDTH, x1)
    y1c = min(SUBLCD_HEIGHT, y1)
    if x0c >= x1c or y0c >= y1c:
        return
    yy, xx = np.mgrid[y0c:y1c, x0c:x1c]
    grid[y0c:y1c, x0c:x1c] = _eval_pattern(pat, xx, yy)


def _load_ttf(style: str, size: int) -> "ImageFont.FreeTypeFont | None":
    if not _HAS_PIL:
        return None
    for path in _FONT_CANDIDATES.get(style, _FONT_CANDIDATES["bold"]):
        if pathlib.Path(path).exists():
            return ImageFont.truetype(path, size)
    return None


def _draw_bitmap_fallback(
    grid: np.ndarray,
    text: str,
    xy: tuple[int, int],
    scale: int,
    fg: int,
    anchor: str,
) -> None:
    clean = "".join(ch if ch in _FONT_5X7 else " " for ch in text.upper())
    if not clean:
        return
    adv = 6 * scale
    total_w = len(clean) * adv - scale
    total_h = 7 * scale
    x, y = xy
    start_x = x if anchor.startswith("l") else (x - total_w // 2 if anchor.startswith("m") else x - total_w)
    start_y = y - total_h // 2
    for ci, ch in enumerate(clean):
        glyph = _FONT_5X7[ch]
        gx = start_x + ci * adv
        for r_idx, row_bits in enumerate(glyph):
            for c_idx, bit in enumerate(row_bits):
                if bit == "1":
                    _fill_rect(
                        grid,
                        gx + c_idx * scale,
                        start_y + r_idx * scale,
                        gx + (c_idx + 1) * scale,
                        start_y + (r_idx + 1) * scale,
                        fg,
                    )


def _draw_fitted_ttf_text(
    grid: np.ndarray,
    text: str,
    xy: tuple[int, int],
    max_width: int,
    font_style: str,
    max_size: int,
    min_size: int,
    fg: int,
    anchor: str = "lm",
    threshold: int = 115,
) -> None:
    """Rasterize crisp TrueType typography sized cleanly inside max_width."""
    font = _load_ttf(font_style, max_size)
    if font is None:
        scale = max(1, min(3, max_size // 8))
        _draw_bitmap_fallback(grid, text, xy, scale, fg, anchor)
        return

    probe = Image.new("L", (SUBLCD_WIDTH, SUBLCD_HEIGHT), 0)
    probe_draw = ImageDraw.Draw(probe)
    chosen = font
    for size in range(max_size, min_size - 1, -1):
        cand = _load_ttf(font_style, size)
        assert cand is not None
        bbox = probe_draw.textbbox((0, 0), text, font=cand)
        if (bbox[2] - bbox[0]) <= max_width:
            chosen = cand
            break
    else:
        chosen = _load_ttf(font_style, min_size) or font

    canvas = Image.new("L", (SUBLCD_WIDTH, SUBLCD_HEIGHT), 0)
    ImageDraw.Draw(canvas).text(xy, text, fill=255, font=chosen, anchor=anchor)
    grid[np.asarray(canvas) >= threshold] = fg


def _derive_theme(slot: int, name: str, slug: str, badge_tag: str = "") -> FilmBoxTheme:
    if slug in _NAMED_THEMES:
        return _NAMED_THEMES[slug]
    up = name.upper().strip()
    tokens = up.replace("-", " ").split()
    hero = tokens[-1][:5] if tokens else f"L{slot:02d}"
    brand = tokens[0][:10] if len(tokens) >= 2 else (badge_tag[:8] or "CUSTOM")
    sub = slug.upper().replace("-", " ")[:14]
    flap_col, stripe_col, wb_col, badge_bg, hero_fg = _FALLBACK_PALETTES[(slot - 1) % len(_FALLBACK_PALETTES)]
    return FilmBoxTheme(
        flap_col=flap_col,
        stripe_col=stripe_col,
        wb_bed=("d12" if wb_col in (N_YLW, N_WHT, N_CYN, N_GRN) else "d25", wb_col, N_BLK),
        mid_bg=N_BLK,
        badge_bg=badge_bg,
        brand_text=brand,
        brand_fg=N_WHT,
        sub_text=sub,
        sub_fg=N_YLW if badge_bg != N_YLW else N_WHT,
        hero_text=hero,
        hero_fg=hero_fg,
        rule_col=stripe_col,
    )


def pack_sublcd_4bpp(grid: np.ndarray) -> bytes:
    """Pack a (176, 176) uint8 nibble grid into X-Pro3 15,488-byte 4bpp buffer."""
    if grid.shape != (SUBLCD_HEIGHT, SUBLCD_WIDTH):
        raise ValueError(f"Expected ({SUBLCD_HEIGHT}, {SUBLCD_WIDTH}), got {grid.shape}")
    if np.any((grid < 0) | (grid > 0xE) | ((grid & 1) != 0) | (grid == 0xA)):
        bad = np.unique(grid[(grid == 0xA) | ((grid & 1) != 0) | (grid > 0xE)])
        raise ValueError(f"Invalid or transparent nibble values detected: {bad.tolist()}")
    packed = ((grid[:, 0::2] & 0x0F) << 4) | (grid[:, 1::2] & 0x0F)
    blob = packed.astype(np.uint8).tobytes()
    if len(blob) != SUBLCD_BYTES:
        raise AssertionError(f"Unexpected Sub-LCD byte size {len(blob)}")
    return blob


def unpack_sublcd_4bpp(blob: bytes) -> np.ndarray:
    """Unpack 15,488-byte X-Pro3 4bpp buffer into (176, 176) uint8 nibbles."""
    if len(blob) != SUBLCD_BYTES:
        raise ValueError(f"Expected {SUBLCD_BYTES} bytes, got {len(blob)}")
    arr = np.frombuffer(blob, dtype=np.uint8).reshape(SUBLCD_HEIGHT, SUBLCD_STRIDE)
    grid = np.empty((SUBLCD_HEIGHT, SUBLCD_WIDTH), dtype=np.uint8)
    grid[:, 0::2] = (arr >> 4) & 0x0F
    grid[:, 1::2] = arr & 0x0F
    return grid


def decode_filmbox_rgb(blob: bytes) -> np.ndarray:
    """Decode packed 4bpp blob to (176, 176, 3) uint8 RGB image for inspection/preview."""
    grid = unpack_sublcd_4bpp(blob)
    rgb = np.zeros((SUBLCD_HEIGHT, SUBLCD_WIDTH, 3), dtype=np.uint8)
    palette_vis: dict[int, tuple[int, int, int]] = {
        N_BLK: (14, 14, 16),
        N_BLU: (24, 92, 224),
        N_GRN: (32, 184, 72),
        N_CYN: (28, 198, 214),
        N_RED: (224, 42, 42),
        N_YLW: (238, 198, 28),
        N_WHT: (244, 244, 246),
    }
    for k, col in palette_vis.items():
        rgb[grid == k] = col
    return rgb


def _draw_eros_emblem(grid: np.ndarray, cx: int, cy: int, size: int, fg: int, accent: int) -> None:
    """Draw original minimal geometric Xp3 EROS aperture-diamond emblem (zero trademarks)."""
    r = size // 2
    if _HAS_PIL:
        img = Image.new("L", (SUBLCD_WIDTH, SUBLCD_HEIGHT), 0)
        d = ImageDraw.Draw(img)
        d.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=255)
        ri = max(r - 4, 2)
        d.polygon([(cx, cy - ri), (cx + ri, cy), (cx, cy + ri), (cx - ri, cy)], fill=0)
        grid[np.asarray(img) > 127] = fg

        img2 = Image.new("L", (SUBLCD_WIDTH, SUBLCD_HEIGHT), 0)
        d2 = ImageDraw.Draw(img2)
        rc = max(r // 3, 2)
        d2.line([(cx - rc - 2, cy), (cx + rc + 2, cy)], fill=255, width=1)
        d2.line([(cx, cy - rc - 2), (cx, cy + rc + 2)], fill=255, width=1)
        d2.ellipse([cx - 2, cy - 2, cx + 2, cy + 2], fill=255)
        grid[np.asarray(img2) > 127] = accent
    else:
        for yy in range(max(0, cy - r), min(SUBLCD_HEIGHT, cy + r + 1)):
            for xx in range(max(0, cx - r), min(SUBLCD_WIDTH, cx + r + 1)):
                dist = abs(xx - cx) + abs(yy - cy)
                if r - 3 <= dist <= r:
                    grid[yy, xx] = fg
                elif dist <= 2 or (xx == cx and abs(yy - cy) <= r // 2) or (yy == cy and abs(xx - cx) <= r // 2):
                    grid[yy, xx] = accent


def build_custom_filmbox_176x176(
    slot: int,
    name: str,
    slug: str,
    badge_tag: str = "",
) -> bytes:
    """Render a sharp Xp3 EROS OEM-Minimal 176x176 Sub-LCD bitmap for a custom Look slot."""
    if not (1 <= slot <= 16):
        raise ValueError(f"Expected slot in 1..16, got {slot}")
    theme = _derive_theme(slot, name, slug, badge_tag)

    grid = np.full((SUBLCD_HEIGHT, SUBLCD_WIDTH), N_BLK, dtype=np.uint8)

    # 1. Top WB zone (Y=0..48): compact 24px left flap + accent stripe + halftone WB bed
    _fill_rect(grid, 0, 0, 24, 48, theme.flap_col)
    _fill_rect(grid, 24, 0, 28, 48, theme.stripe_col)
    _fill_rect(grid, 28, 0, 176, 48, theme.wb_bed)
    if theme.wb_line is not None:
        _fill_rect(grid, 28, 44, 176, 48, theme.wb_line)

    # 2. Safe artwork band (Y=50..111): zero WB/ISO overlap
    _fill_rect(grid, 0, 50, 176, 111, theme.mid_bg)
    badge_x0 = 104
    _fill_rect(grid, badge_x0, 54, 170, 106, theme.badge_bg)
    if theme.badge_border is not None:
        bc = theme.badge_border
        _fill_rect(grid, badge_x0, 54, 170, 56, bc)
        _fill_rect(grid, badge_x0, 104, 170, 106, bc)
        _fill_rect(grid, badge_x0, 54, badge_x0 + 2, 106, bc)
        _fill_rect(grid, 168, 54, 170, 106, bc)

    if theme.eros_emblem:
        _draw_fitted_ttf_text(grid, theme.brand_text, (10, 67), 62, "bold", 19, 13, theme.brand_fg, anchor="lm")
        _draw_fitted_ttf_text(grid, theme.sub_text, (10, 94), 68, "narrow", 11, 9, theme.sub_fg, anchor="lm")
        _draw_eros_emblem(grid, 86, 78, 24, N_WHT, N_RED)
    else:
        _draw_fitted_ttf_text(grid, theme.brand_text, (10, 67), 88, "bold", 21, 13, theme.brand_fg, anchor="lm")
        _draw_fitted_ttf_text(grid, theme.sub_text, (10, 94), 88, "narrow", 12, 9, theme.sub_fg, anchor="lm")
    _draw_fitted_ttf_text(
        grid, theme.hero_text, ((badge_x0 + 170) // 2, 80), 58, "black", theme.hero_size, 14, theme.hero_fg, anchor="mm"
    )

    # 3. Divider strip (Y=111..116): 35mm sprocket perforations, 5-color strip, or crisp rule
    if theme.perf_strip:
        _fill_rect(grid, 0, 111, SUBLCD_WIDTH, 116, N_BLK)
        for x in range(4, SUBLCD_WIDTH - 4, 14):
            _fill_rect(grid, x, 112, min(x + 6, SUBLCD_WIDTH), 115, theme.rule_col)
    elif theme.calib_bars:
        bars = theme.bars_palette
        bx = 0
        for idx, col in enumerate(bars):
            next_x = ((idx + 1) * SUBLCD_WIDTH) // len(bars)
            _fill_rect(grid, bx, 111, next_x, 116, col)
            bx = next_x
    else:
        _fill_rect(grid, 0, 112, 176, 115, theme.rule_col)

    # 4. Bottom ISO zone (Y=115..176): optional top-strip spec row at Y=118..131 (clear above live ISO at Y>=138),
    #    keeping Y=135..176 100% pure black behind live ISO readout.
    if theme.footer_left:
        _draw_fitted_ttf_text(grid, theme.footer_left, (10, 126), 88, "narrow", 10, 9, theme.footer_left_fg, anchor="lm")
    if theme.footer_right:
        _draw_fitted_ttf_text(grid, theme.footer_right, (170, 126), 80, "narrow", 10, 9, theme.footer_right_fg, anchor="rm")
    return pack_sublcd_4bpp(grid)
