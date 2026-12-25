"""Architectural UI Designs (structural layouts & chrome) + Independent Color Palettes."""

from __future__ import annotations

import colorsys
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .platform_os import IS_MACOS, IS_WINDOWS, read_windows_accent_hex, xdg_config_home

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UIDesignSpec:
    """Structural & geometric specification for a genuinely distinct UI design."""

    id: str
    name: str
    subtitle: str
    default_palette: str
    window_radius: int       # Outer chassis corner radius
    card_radius: int         # Module corner radius
    button_radius: int       # Keycap / pill corner radius
    frame_style: str         # "bulkhead" | "pipboy_crt" | "nerv_chamfer" | "lcars_frame" | "braun_slab" | "dot_glass" | "eink_sheet" | "neon_glass"
    header_style: str        # "inverted" | "pipboy_notch" | "nerv_chevron" | "lcars_bar" | "studio_pill" | "dot_pill" | "eink_rule" | "glass_glow"
    bar_style: str           # "blocks" | "pipboy_ticks" | "nerv_slant" | "lcars_pills" | "led_pills" | "dot_circles" | "eink_hairline" | "smooth_glow"
    top_widget: str          # "corp_banner" | "pipboy_banner" | "magi_banner" | "lcars_elbow" | "analog_cluster" | "dot_hero" | "eink_masthead" | "cyber_pulse"
    use_dot_grid: bool
    default_scanlines: bool
    short_tag: str
    brand_glyph: str


DESIGNS: dict[str, UIDesignSpec] = {
    "romulus": UIDesignSpec(
        id="romulus",
        name="Alien: Romulus",
        subtitle="MU/TH/UR 6000 · Inverted CRT Terminal",
        default_palette="romulus-crt",
        window_radius=0,
        card_radius=0,
        button_radius=0,
        frame_style="bulkhead",
        header_style="inverted",
        bar_style="blocks",
        top_widget="corp_banner",
        use_dot_grid=False,
        default_scanlines=True,
        short_tag="CRT",
        brand_glyph="■",
    ),
    "fallout": UIDesignSpec(
        id="fallout",
        name="Fallout Pip-Boy",
        subtitle="RobCo 3000 · Curved Tube & Tick Gauges",
        default_palette="vault-pipboy",
        window_radius=18,
        card_radius=4,
        button_radius=2,
        frame_style="pipboy_crt",
        header_style="pipboy_notch",
        bar_style="pipboy_ticks",
        top_widget="pipboy_banner",
        use_dot_grid=False,
        default_scanlines=True,
        short_tag="PIP",
        brand_glyph="■",
    ),
    "nerv": UIDesignSpec(
        id="nerv",
        name="NERV / MAGI",
        subtitle="Evangelion Tactical · 45° Chamfer & Slant Cells",
        default_palette="nerv-magi",
        window_radius=0,
        card_radius=0,
        button_radius=0,
        frame_style="nerv_chamfer",
        header_style="nerv_chevron",
        bar_style="nerv_slant",
        top_widget="magi_banner",
        use_dot_grid=False,
        default_scanlines=True,
        short_tag="MAGI",
        brand_glyph="■",
    ),
    "lcars": UIDesignSpec(
        id="lcars",
        name="Star Trek LCARS",
        subtitle="Federation Computer · Swept Elbows & Pill Spine",
        default_palette="lcars-tng",
        window_radius=20,
        card_radius=11,
        button_radius=10,
        frame_style="lcars_frame",
        header_style="lcars_bar",
        bar_style="lcars_pills",
        top_widget="lcars_elbow",
        use_dot_grid=False,
        default_scanlines=False,
        short_tag="LCARS",
        brand_glyph="●",
    ),
    "braun": UIDesignSpec(
        id="braun",
        name="Braun / OP-1 Studio",
        subtitle="Analog Tach Dials · Tactile Drafting Deck",
        default_palette="braun-orange",
        window_radius=12,
        card_radius=8,
        button_radius=5,
        frame_style="braun_slab",
        header_style="studio_pill",
        bar_style="led_pills",
        top_widget="analog_cluster",
        use_dot_grid=True,
        default_scanlines=False,
        short_tag="OP1",
        brand_glyph="◈",
    ),
    "dotmatrix": UIDesignSpec(
        id="dotmatrix",
        name="Nothing Dot-Matrix",
        subtitle="Monochrome Glass · LED Pixel Digits & Dots",
        default_palette="nothing-mono",
        window_radius=16,
        card_radius=12,
        button_radius=9,
        frame_style="dot_glass",
        header_style="dot_pill",
        bar_style="dot_circles",
        top_widget="dot_hero",
        use_dot_grid=True,
        default_scanlines=False,
        short_tag="DOT",
        brand_glyph="●",
    ),
    "eink": UIDesignSpec(
        id="eink",
        name="Swiss E-Ink Studio",
        subtitle="Daylight Matte Paper · Ink Grid & Signal Orange",
        default_palette="swiss-paper",
        window_radius=6,
        card_radius=3,
        button_radius=2,
        frame_style="eink_sheet",
        header_style="eink_rule",
        bar_style="eink_hairline",
        top_widget="eink_masthead",
        use_dot_grid=True,
        default_scanlines=False,
        short_tag="INK",
        brand_glyph="■",
    ),
    "cyberdeck": UIDesignSpec(
        id="cyberdeck",
        name="Cyberdeck Glass",
        subtitle="Modern Unix Ricing · Smooth Neon Glass",
        default_palette="cyber-neon",
        window_radius=15,
        card_radius=10,
        button_radius=7,
        frame_style="neon_glass",
        header_style="glass_glow",
        bar_style="smooth_glow",
        top_widget="cyber_pulse",
        use_dot_grid=False,
        default_scanlines=False,
        short_tag="CYB",
        brand_glyph="◈",
    ),
}

DESIGN_ORDER = ["romulus", "fallout", "nerv", "lcars", "braun", "dotmatrix", "eink", "cyberdeck"]


@dataclass(frozen=True)
class ThemePalette:
    id: str
    name: str
    subtitle: str
    corp_banner: str
    unit_code: str
    bg_shell: str
    bg_card: str
    bg_card_alt: str
    bg_track: str
    bg_ink: str
    border_subtle: str
    border_outer: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent2: str
    ok: str
    warn: str
    hot: str
    glow_left: str
    glow_right: str


PRESETS: dict[str, ThemePalette] = {
    "romulus-crt": ThemePalette(
        id="romulus-crt",
        name="Romulus Seafoam",
        subtitle="Corbelan IV Phosphor",
        corp_banner="WEYLAND-YUTANI CORP // INTERFACE 2037",
        unit_code="MU/TH/UR 6000",
        bg_shell="#030806",
        bg_card="#07140e",
        bg_card_alt="#0a1c14",
        bg_track="#020504",
        bg_ink="#030a06",
        border_subtle="#1d593c",
        border_outer="#4de398",
        text_primary="#d6ffea",
        text_secondary="#7be0ad",
        text_muted="#3e8260",
        accent="#52ffa8",
        accent2="#b5ffd9",
        ok="#52ffa8",
        warn="#ffd147",
        hot="#ff3b30",
        glow_left="#52ffa8",
        glow_right="#b5ffd9",
    ),
    "muthur-amber": ThemePalette(
        id="muthur-amber",
        name="MU/TH/UR Amber",
        subtitle="Nostromo P3 Amber",
        corp_banner="WEYLAND-YUTANI CORP // MAINFRAME 2037",
        unit_code="MU/TH/UR 6000",
        bg_shell="#080603",
        bg_card="#140f06",
        bg_card_alt="#1c1508",
        bg_track="#040302",
        bg_ink="#0a0702",
        border_subtle="#634510",
        border_outer="#e09a14",
        text_primary="#ffefc7",
        text_secondary="#dbaf5c",
        text_muted="#87672b",
        accent="#ffb000",
        accent2="#ffe08a",
        ok="#ffb000",
        warn="#ff8800",
        hot="#ff3526",
        glow_left="#ffb000",
        glow_right="#ffe08a",
    ),
    "nostromo-ice": ThemePalette(
        id="nostromo-ice",
        name="Renaissance Ice",
        subtitle="Cold White-Blue CRT",
        corp_banner="RENAISSANCE STATION // BIO-LAB OS",
        unit_code="W-Y TERMINAL 09",
        bg_shell="#04080d",
        bg_card="#09131d",
        bg_card_alt="#0d1b29",
        bg_track="#020508",
        bg_ink="#03070c",
        border_subtle="#214f6e",
        border_outer="#5cc8ff",
        text_primary="#e6f7ff",
        text_secondary="#88c7e8",
        text_muted="#447691",
        accent="#6ad4ff",
        accent2="#cef0ff",
        ok="#6ad4ff",
        warn="#ffb833",
        hot="#ff473d",
        glow_left="#6ad4ff",
        glow_right="#cef0ff",
    ),
    "vault-pipboy": ThemePalette(
        id="vault-pipboy",
        name="Vault Pip-Boy Green",
        subtitle="RobCo P1 Phosphor",
        corp_banner="ROBCO INDUSTRIES UNIFIED OS",
        unit_code="PIP-BOY 3000",
        bg_shell="#030904",
        bg_card="#07160a",
        bg_card_alt="#0b2110",
        bg_track="#020502",
        bg_ink="#020a03",
        border_subtle="#1a5c28",
        border_outer="#30d95c",
        text_primary="#d6ffde",
        text_secondary="#6fd986",
        text_muted="#3a8048",
        accent="#28ff6b",
        accent2="#a8ffc2",
        ok="#28ff6b",
        warn="#ffd033",
        hot="#ff3d3d",
        glow_left="#28ff6b",
        glow_right="#a8ffc2",
    ),
    "nerv-magi": ThemePalette(
        id="nerv-magi",
        name="NERV MAGI Tactical",
        subtitle="Amber × Emergency Red × MAGI Emerald",
        corp_banner="NERV HQ // MAGI SUPERCOMPUTER",
        unit_code="MAGI-03",
        bg_shell="#0a0503",
        bg_card="#160a05",
        bg_card_alt="#211007",
        bg_track="#050201",
        bg_ink="#0c0502",
        border_subtle="#70350d",
        border_outer="#ff8c00",
        text_primary="#ffe8c4",
        text_secondary="#e39d48",
        text_muted="#915622",
        accent="#ff8c00",
        accent2="#00f59b",
        ok="#00f59b",
        warn="#ffc400",
        hot="#ff2a2a",
        glow_left="#ff8c00",
        glow_right="#ff2a2a",
    ),
    "lcars-tng": ThemePalette(
        id="lcars-tng",
        name="LCARS Federation",
        subtitle="TNG Amber × Lilac × Periwinkle",
        corp_banner="LCARS 47634 // COMPUTER CORE",
        unit_code="NCC-1701D",
        bg_shell="#040408",
        bg_card="#0c0c16",
        bg_card_alt="#141424",
        bg_track="#020205",
        bg_ink="#040408",
        border_subtle="#4b3d66",
        border_outer="#ff9900",
        text_primary="#fff2d6",
        text_secondary="#cc99ff",
        text_muted="#8899cc",
        accent="#ff9900",
        accent2="#cc99ff",
        ok="#88ccff",
        warn="#ffcc66",
        hot="#ff5555",
        glow_left="#ff9900",
        glow_right="#cc99ff",
    ),
    "swiss-paper": ThemePalette(
        id="swiss-paper",
        name="Swiss Alabaster Paper",
        subtitle="Daylight Matte Ink × Signal Orange",
        corp_banner="SWISS INSTRUMENT // STUDIO DECK",
        unit_code="EDITION 07",
        bg_shell="#f2efe9",
        bg_card="#e8e4dc",
        bg_card_alt="#ded9ce",
        bg_track="#d5cfc3",
        bg_ink="#f7f5f0",
        border_subtle="#b5aea0",
        border_outer="#1a1918",
        text_primary="#141413",
        text_secondary="#45433e",
        text_muted="#736f67",
        accent="#ff4d00",
        accent2="#0055dd",
        ok="#0f7a43",
        warn="#c46600",
        hot="#d61f2c",
        glow_left="#ff4d00",
        glow_right="#141413",
    ),
    "braun-orange": ThemePalette(
        id="braun-orange",
        name="Braun Signal Orange",
        subtitle="Dieter Rams Graphite",
        corp_banner="STUDIO TELEMETRY // FIELD INSTRUMENT",
        unit_code="DECK OP-01",
        bg_shell="#101114",
        bg_card="#191b20",
        bg_card_alt="#20232a",
        bg_track="#0a0b0d",
        bg_ink="#101114",
        border_subtle="#343842",
        border_outer="#66584f",
        text_primary="#f4f1eb",
        text_secondary="#b8b4ab",
        text_muted="#76746e",
        accent="#ff5a26",
        accent2="#58b8ff",
        ok="#48e080",
        warn="#ffb833",
        hot="#ff3855",
        glow_left="#ff5a26",
        glow_right="#58b8ff",
    ),
    "nothing-mono": ThemePalette(
        id="nothing-mono",
        name="Nothing Monochrome",
        subtitle="Obsidian Glass × Pure White × Crimson",
        corp_banner="NOTHING // TELEMETRY ENGINE",
        unit_code="DOT(1)",
        bg_shell="#09090b",
        bg_card="#131317",
        bg_card_alt="#1c1c22",
        bg_track="#050507",
        bg_ink="#09090b",
        border_subtle="#2e2e38",
        border_outer="#636373",
        text_primary="#f5f5f7",
        text_secondary="#adadb8",
        text_muted="#6a6a75",
        accent="#f5f5f7",
        accent2="#ff2828",
        ok="#e0e0e6",
        warn="#ffb833",
        hot="#ff2828",
        glow_left="#f5f5f7",
        glow_right="#ff2828",
    ),
    "cyber-neon": ThemePalette(
        id="cyber-neon",
        name="Cyberdeck Neon",
        subtitle="Plasma Cyan × Violet",
        corp_banner="NEURAL RIG // LIVE TELEMETRY",
        unit_code="DECK v4",
        bg_shell="#090d16",
        bg_card="#111828",
        bg_card_alt="#162036",
        bg_track="#060910",
        bg_ink="#060910",
        border_subtle="#243554",
        border_outer="#3a6894",
        text_primary="#edf4ff",
        text_secondary="#9cb6d9",
        text_muted="#5d7499",
        accent="#29f2e4",
        accent2="#9d7bff",
        ok="#34e89e",
        warn="#ffc233",
        hot="#ff4f79",
        glow_left="#29f2e4",
        glow_right="#9d7bff",
    ),
    "tokyo-synth": ThemePalette(
        id="tokyo-synth",
        name="Tokyo Synthwave",
        subtitle="Indigo × Magenta",
        corp_banner="NIGHT CITY // SYS MONITOR",
        unit_code="SYNTH 84",
        bg_shell="#0b0d18",
        bg_card="#14182b",
        bg_card_alt="#1a2038",
        bg_track="#070912",
        bg_ink="#080a14",
        border_subtle="#2a3359",
        border_outer="#585499",
        text_primary="#e5ecff",
        text_secondary="#a9b4db",
        text_muted="#667099",
        accent="#7aa2f7",
        accent2="#ff5cd6",
        ok="#5ef2c8",
        warn="#f0b865",
        hot="#ff5478",
        glow_left="#7aa2f7",
        glow_right="#ff5cd6",
    ),
}

THEME_ALIASES: dict[str, str] = {
    "romulus-amber": "muthur-amber",
    "amber-deck": "muthur-amber",
    "phosphor": "muthur-amber",
    "vault-green": "vault-pipboy",
    "weyland-ice": "nostromo-ice",
    "cassette-cyan": "cyber-neon",
    "breeze-neon": "cyber-neon",
    "braun-noir": "braun-orange",
    "seegson-red": "muthur-amber",
    "tokyo-vapor": "tokyo-synth",
    "tokyo-night": "tokyo-synth",
    "kde-crt": "kde-adaptive",
    "kde-terminal": "kde-adaptive",
    "kde-hip": "kde-adaptive",
}

PALETTE_ORDER = [
    "romulus-crt",
    "muthur-amber",
    "nostromo-ice",
    "vault-pipboy",
    "nerv-magi",
    "lcars-tng",
    "braun-orange",
    "nothing-mono",
    "swiss-paper",
    "cyber-neon",
    "tokyo-synth",
    "kde-adaptive",
]

# Keep THEME_ORDER exported for backwards compatibility
THEME_ORDER = PALETTE_ORDER


def get_design(design_id: str) -> UIDesignSpec:
    return DESIGNS.get(design_id) or DESIGNS["romulus"]


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    ri = max(0, min(255, int(round(r))))
    gi = max(0, min(255, int(round(g))))
    bi = max(0, min(255, int(round(b))))
    return f"#{ri:02x}{gi:02x}{bi:02x}"


def hex_rgba(hex_color: str, alpha: float) -> str:
    r, g, b = _hex_to_rgb(hex_color)
    a = max(0, min(255, int(round(alpha * 255))))
    return f"rgba({r}, {g}, {b}, {a})"


def _hsl_hex(hue: float, sat: float, lightness: float) -> str:
    r, g, b = colorsys.hls_to_rgb(hue % 1.0, max(0.0, min(1.0, lightness)), max(0.0, min(1.0, sat)))
    return _rgb_to_hex(r * 255, g * 255, b * 255)


def _parse_kde_rgb(val: str) -> tuple[int, int, int] | None:
    parts = [p.strip() for p in val.split(",")]
    if len(parts) < 3:
        return None
    try:
        r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
        if 0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255:
            return (r, g, b)
    except ValueError:
        pass
    return None


def _read_kdeglobals() -> dict[str, dict[str, str]]:
    candidates = [
        xdg_config_home() / "kdeglobals",
        Path.home() / ".kde" / "share" / "config" / "kdeglobals",
    ]
    data: dict[str, dict[str, str]] = {}
    for p in candidates:
        if not p.exists():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        section = ""
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip()
                data.setdefault(section, {})
            elif "=" in line and section:
                k, v = line.split("=", 1)
                data[section][k.strip()] = v.strip()
        if data:
            break
    return data


def _read_macos_accent_rgb() -> tuple[int, int, int] | None:
    try:
        from PyQt6.QtGui import QPalette
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return None
        c = app.palette().color(QPalette.ColorRole.Highlight)
        if not c.isValid():
            return None
        rgb = (c.red(), c.green(), c.blue())
        return rgb if all(isinstance(v, int) and not isinstance(v, bool) for v in rgb) else None
    except (ImportError, AttributeError, RuntimeError, TypeError) as exc:
        logger.debug("macOS QPalette accent lookup failed: %s", exc)
        return None


def _resolve_os_adaptive_meta(has_override: bool) -> tuple[str, str, str, tuple[int, int, int] | None]:
    if IS_WINDOWS:
        win_hex = None if has_override else read_windows_accent_hex()
        rgb = _hex_to_rgb(win_hex) if win_hex else None
        return "Windows Adaptive", ("Custom Accent" if has_override else "DWM Accent"), "WINDOWS", rgb

    if IS_MACOS:
        rgb = None if has_override else _read_macos_accent_rgb()
        return "macOS Adaptive", ("Custom Accent" if has_override else "System Accent"), "MACOS", rgb

    kde = _read_kdeglobals()
    scheme_name = kde.get("General", {}).get("ColorScheme", "")
    clean_scheme = re.sub(r"([a-z])([A-Z])", r"\1 \2", scheme_name).strip() if scheme_name else "KDE"
    if has_override:
        return "KDE Adaptive", clean_scheme, "KDE PLASMA", None
    accent_kde = _parse_kde_rgb(kde.get("General", {}).get("AccentColor", ""))
    sel_bg = _parse_kde_rgb(kde.get("Colors:Selection", {}).get("BackgroundNormal", ""))
    return "KDE Adaptive", clean_scheme, "KDE PLASMA", (accent_kde if accent_kde is not None else sel_bg)


def _build_kde_adaptive(accent_override: str = "") -> ThemePalette:
    base = PRESETS["cyber-neon"]
    has_override = bool(accent_override and re.fullmatch(r"#?[0-9a-fA-F]{6}", accent_override))
    brand_title, clean_scheme, banner_prefix, accent_rgb = _resolve_os_adaptive_meta(has_override)
    if has_override:
        accent_rgb = _hex_to_rgb(accent_override)

    if accent_rgb is None:
        return ThemePalette(**{**base.__dict__, "id": "kde-adaptive", "name": brand_title, "subtitle": "Desktop Fallback"})

    ah, al, asat = colorsys.rgb_to_hls(*(c / 255.0 for c in accent_rgb))
    ph_s = max(0.75, min(0.96, asat if asat > 0.25 else 0.85))
    ph_l = max(0.58, min(0.68, al if 0.50 <= al <= 0.72 else 0.62))
    accent_hex = _hsl_hex(ah, ph_s, ph_l)
    accent2_hex = _hsl_hex((ah + 0.14) % 1.0, min(0.92, ph_s), 0.72)

    return ThemePalette(
        id="kde-adaptive",
        name=brand_title,
        subtitle=f"{clean_scheme}",
        corp_banner=f"{banner_prefix} // {clean_scheme.upper()}",
        unit_code="LOCAL HOST",
        bg_shell=_hsl_hex(ah, 0.32, 0.038),
        bg_card=_hsl_hex(ah, 0.34, 0.082),
        bg_card_alt=_hsl_hex(ah, 0.34, 0.115),
        bg_track=_hsl_hex(ah, 0.30, 0.024),
        bg_ink=_hsl_hex(ah, 0.42, 0.03),
        border_subtle=_hsl_hex(ah, 0.46, 0.25),
        border_outer=_hsl_hex(ah, 0.64, 0.50),
        text_primary=_hsl_hex(ah, 0.65, 0.93),
        text_secondary=_hsl_hex(ah, 0.48, 0.70),
        text_muted=_hsl_hex(ah, 0.34, 0.45),
        accent=accent_hex,
        accent2=accent2_hex,
        ok="#4cf29a",
        warn="#ffd147",
        hot="#ff3b30",
        glow_left=accent_hex,
        glow_right=accent2_hex,
    )


def get_theme(palette_id: str, accent_override: str = "", design_id: str = "romulus") -> ThemePalette:
    if not palette_id or palette_id == "auto":
        palette_id = get_design(design_id).default_palette
    resolved = THEME_ALIASES.get(palette_id, palette_id)
    if resolved == "kde-adaptive":
        return _build_kde_adaptive(accent_override=accent_override)
    pal = PRESETS.get(resolved) or PRESETS["romulus-crt"]
    if accent_override and re.fullmatch(r"#?[0-9a-fA-F]{6}", accent_override):
        ov = accent_override if accent_override.startswith("#") else f"#{accent_override}"
        return ThemePalette(**{**pal.__dict__, "accent": ov, "glow_left": ov})
    return pal


def thermal_color(temp_c: float | None, palette: ThemePalette, warm: float = 68.0, hot: float = 80.0) -> str:
    if temp_c is None:
        return palette.text_muted
    if temp_c >= hot:
        return palette.hot
    if temp_c >= warm:
        return palette.warn
    return palette.accent


def load_color(pct: float, palette: ThemePalette) -> str:
    if pct >= 90.0:
        return palette.hot
    if pct >= 75.0:
        return palette.warn
    return palette.accent


_MONO_FONT_CACHE: str | None = None
if IS_WINDOWS:
    _PREFERRED_MONO_FONTS: tuple[str, ...] = (
        "Cascadia Mono",
        "JetBrains Mono",
        "Consolas",
        "Fira Code",
        "Courier New",
        "Monospace",
    )
elif IS_MACOS:
    _PREFERRED_MONO_FONTS = (
        "SF Mono",
        "JetBrains Mono",
        "Menlo",
        "Monaco",
        "Fira Code",
        "Courier New",
        "Monospace",
    )
else:
    _PREFERRED_MONO_FONTS = (
        "Hack",
        "JetBrains Mono",
        "Ubuntu Mono",
        "Fira Code",
        "Noto Sans Mono",
        "DejaVu Sans Mono",
        "Liberation Mono",
        "Monospace",
    )


def _probe_installed_mono_font() -> str | None:
    try:
        from PyQt6.QtGui import QFontDatabase
        from PyQt6.QtWidgets import QApplication
    except (ImportError, AttributeError, RuntimeError) as exc:
        logger.debug("pick_mono_font_family import fallback: %s", exc)
        return None
    if QApplication.instance() is None:
        return None
    installed = {f.lower(): f for f in QFontDatabase.families()}
    for cand in _PREFERRED_MONO_FONTS:
        hit = installed.get(cand.lower())
        if hit:
            return hit
    return None


def pick_mono_font_family() -> str:
    """Choose the sharpest installed monospace font across Debian, Ubuntu 24/26, Fedora & Arch."""
    global _MONO_FONT_CACHE
    if _MONO_FONT_CACHE is not None:
        return _MONO_FONT_CACHE
    hit = _probe_installed_mono_font()
    if hit:
        _MONO_FONT_CACHE = hit
        return hit
    if IS_WINDOWS:
        return "Consolas"
    if IS_MACOS:
        return "Menlo"
    return "DejaVu Sans Mono"


def mono_css_stack() -> str:
    """Return an OS-appropriate CSS font-family stack without missing-font lookup stalls."""
    mono_fam = pick_mono_font_family()
    if IS_WINDOWS:
        return f'"{mono_fam}", "Cascadia Mono", "Consolas", monospace'
    if IS_MACOS:
        return f'"{mono_fam}", "Menlo", "Monaco", monospace'
    return f'"{mono_fam}", "Hack", "Ubuntu Mono", "DejaVu Sans Mono", monospace'


def is_light_palette(palette: ThemePalette) -> bool:
    """Return True if palette shell background is light (e.g. Swiss E-Ink daylight paper)."""
    r, g, b = _hex_to_rgb(palette.bg_shell)
    lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return lum > 0.52


def _relative_luminance(hex_color: str) -> float:
    r, g, b = (c / 255.0 for c in _hex_to_rgb(hex_color))

    def _lin(u: float) -> float:
        return u / 12.92 if u <= 0.03928 else ((u + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _checked_button_colors(palette: ThemePalette, design: UIDesignSpec, light: bool) -> tuple[str, str]:
    accent_lum = _relative_luminance(palette.accent)
    if design.id in ("romulus", "fallout", "nerv", "lcars", "dotmatrix"):
        return palette.accent, ("#050806" if accent_lum > 0.179 else "#f5f7fa")
    if design.id == "eink" or light:
        return palette.text_primary, palette.bg_shell
    return hex_rgba(palette.accent, 0.24), (palette.accent if accent_lum > 0.179 else "#f5f7fa")


def _qss_base_and_inputs(
    palette: ThemePalette,
    br: int,
    font_stack: str,
    track_bg: str,
    border_sub: str,
    accent_med: str,
) -> str:
    return f"""
    QWidget {{
        color: {palette.text_primary};
        font-family: {font_stack};
        font-size: 10px;
        selection-background-color: {accent_med};
        selection-color: {palette.text_primary};
    }}
    QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
        background: transparent;
        border: none;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 4px;
        margin: 2px 0px 2px 0px;
    }}
    QScrollBar::handle:vertical {{
        background: {hex_rgba(palette.accent, 0.50)};
        border-radius: {min(2, br)}px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {palette.accent};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
        height: 0px;
    }}
    QLineEdit {{
        background: {track_bg};
        border: 1px solid {border_sub};
        border-radius: {br}px;
        padding: 4px 8px;
        color: {palette.text_primary};
        font-family: {font_stack};
        font-size: 10px;
    }}
    QLineEdit:focus {{
        border: 1px solid {palette.accent};
    }}
    """


def _qss_buttons(
    palette: ThemePalette,
    br: int,
    font_stack: str,
    btn_bg: str,
    border_sub: str,
    accent_soft: str,
    checked_bg: str,
    checked_fg: str,
) -> str:
    return f"""
    QPushButton {{
        background: {btn_bg};
        border: 1px solid {border_sub};
        border-radius: {br}px;
        padding: 2px 7px;
        color: {palette.text_secondary};
        font-family: {font_stack};
        font-size: 9px;
        font-weight: 700;
    }}
    QPushButton:hover {{
        background: {accent_soft};
        border-color: {palette.accent};
        color: {palette.text_primary};
    }}
    QPushButton:checked, QPushButton[active="true"] {{
        background: {checked_bg};
        border-color: {palette.accent};
        color: {checked_fg};
    }}
    """


def _qss_menus_and_dialogs(
    palette: ThemePalette,
    br: int,
    font_stack: str,
    border_sub: str,
    checked_bg: str,
    checked_fg: str,
) -> str:
    return f"""
    QMenu {{
        background: {hex_rgba(palette.bg_shell, 0.96)};
        border: 1px solid {palette.border_outer};
        border-radius: {min(6, br)}px;
        padding: 4px;
        color: {palette.text_primary};
    }}
    QMenu::item {{
        padding: 5px 16px 5px 10px;
        border-radius: {min(4, br)}px;
        font-family: {font_stack};
        font-size: 10px;
    }}
    QMenu::item:selected {{
        background: {checked_bg};
        color: {checked_fg};
    }}
    QMenu::separator {{
        height: 1px;
        background: {border_sub};
        margin: 4px 6px;
    }}
    QToolTip {{
        background: {palette.bg_shell};
        border: 1px solid {palette.accent};
        border-radius: {min(4, br)}px;
        color: {palette.text_primary};
        padding: 4px 8px;
        font-family: {font_stack};
        font-size: 9px;
    }}
    QMessageBox, QInputDialog {{
        background: {palette.bg_shell};
        color: {palette.text_primary};
    }}
    """


def build_stylesheet(palette: ThemePalette, design: UIDesignSpec | None = None) -> str:
    """Design-aware transparent QSS adapting radii, button weight, and dark/light ink contrast."""
    d = design or DESIGNS["romulus"]
    br = d.button_radius
    light = is_light_palette(palette)
    btn_bg = hex_rgba(palette.bg_card_alt, 0.72 if light else 0.42)
    track_bg = hex_rgba(palette.bg_track, 0.82 if light else 0.58)
    border_sub = hex_rgba(palette.border_subtle, 0.95 if light else 0.90)
    accent_soft = hex_rgba(palette.accent, 0.18 if light else 0.22)
    accent_med = hex_rgba(palette.accent, 0.32 if light else 0.40)
    checked_bg, checked_fg = _checked_button_colors(palette, d, light)
    font_stack = mono_css_stack()

    return (
        _qss_base_and_inputs(palette, br, font_stack, track_bg, border_sub, accent_med)
        + _qss_buttons(palette, br, font_stack, btn_bg, border_sub, accent_soft, checked_bg, checked_fg)
        + _qss_menus_and_dialogs(palette, br, font_stack, border_sub, checked_bg, checked_fg)
    )
