"""Persistent user configuration & composite profiles for Rigbay."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path
from typing import Any


VALID_DESIGNS = ("romulus", "fallout", "nerv", "lcars", "braun", "dotmatrix", "eink", "cyberdeck")

# Built-in one-click composite profiles binding Design + Palette + View + Opacity + Mode + Dock
BUILTIN_PROFILES: dict[str, dict[str, Any]] = {
    "LLM OPS": {
        "description": "Romulus CRT · Dual GPU/VRAM + Live LLM Tok/s",
        "design": "romulus",
        "palette": "romulus-crt",
        "view": "LLM",
        "opacity": 0.72,
        "window_mode": "top",
        "dock_mode": False,
    },
    "DCC WORKSTATION": {
        "description": "Braun OP-1 · Nuke/Houdini/Unreal + RAM/Swap/IOPS + Processes",
        "design": "braun",
        "palette": "braun-orange",
        "view": "DCC",
        "opacity": 0.76,
        "window_mode": "top",
        "dock_mode": False,
    },
    "GAMING HUD": {
        "description": "Cyberdeck Glass · Translucent GPU0 + CPU + Thermals",
        "design": "cyberdeck",
        "palette": "cyber-neon",
        "view": "GAME",
        "opacity": 0.58,
        "window_mode": "top",
        "dock_mode": False,
    },
    "DESKTOP CONKY": {
        "description": "Braun OP-1 Dials · Pinned to Desktop Wallpaper",
        "design": "braun",
        "palette": "braun-orange",
        "view": "ALL",
        "opacity": 0.68,
        "window_mode": "desktop",
        "dock_mode": False,
    },
    "NERV TACTICAL": {
        "description": "Evangelion MAGI · Chamfered Tactical Full Telemetry",
        "design": "nerv",
        "palette": "nerv-magi",
        "view": "ALL",
        "opacity": 0.76,
        "window_mode": "top",
        "dock_mode": False,
    },
    "LCARS BRIDGE": {
        "description": "Star Trek LCARS · Swept Elbows & Pill Gauges",
        "design": "lcars",
        "palette": "lcars-tng",
        "view": "ALL",
        "opacity": 0.78,
        "window_mode": "top",
        "dock_mode": False,
    },
    "SWISS DAYLIGHT": {
        "description": "Swiss E-Ink Matte Paper · Crisp Light-Mode Studio Deck",
        "design": "eink",
        "palette": "swiss-paper",
        "view": "DCC",
        "opacity": 0.86,
        "window_mode": "float",
        "dock_mode": False,
    },
    "NOTHING STUDIO": {
        "description": "Nothing Dot-Matrix · Minimalist Monochrome Glass",
        "design": "dotmatrix",
        "palette": "nothing-mono",
        "view": "ALL",
        "opacity": 0.70,
        "window_mode": "float",
        "dock_mode": False,
    },
    "MINIMAL BAR": {
        "description": "Slim 42px Edge Ticker Bar · Always on Top",
        "design": "dotmatrix",
        "palette": "nothing-mono",
        "view": "MINI",
        "opacity": 0.78,
        "window_mode": "top",
        "dock_mode": True,
    },
}


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / "rigbay"
    return Path.home() / ".config" / "rigbay"


def config_path() -> Path:
    return config_dir() / "config.json"


@dataclass
class RigbayConfig:
    # Window placement & behavior
    x: int = -1
    y: int = -1
    width: int = 472
    height: int = 860
    window_mode: str = "top"     # "top" | "float" | "desktop"
    locked: bool = False
    auto_fit: bool = True
    magnetic_snap: bool = True   # Gentle 8px magnetic edge/corner snap on drag
    dock_mode: bool = False      # Slim 42px horizontal edge ticker bar
    dock_edge: str = "top"       # "top" | "bottom"

    # Transparency & optional Terminator-style Background Image / Subtle Texture
    opacity: float = 0.72        # 0.25 .. 1.00
    opacity_mode: str = "auto"   # "auto" | "both" | "glass" | "window" | "pseudo"
    kwin_blur: bool = False
    background_image: str = ""   # Optional path to custom PNG/JPG/WebP backdrop
    background_preset: str = "none"  # "none" | "blueprint" | "hexmesh" | "starfield" | "topo"
    background_mode: str = "fill"    # "fill" | "fit" | "stretch" | "tile"
    background_darkness: float = 0.78  # 0.35 .. 0.95 (overlay tint keeping telemetry clean)
    background_blur: bool = True       # Subtle blur on custom images to prevent visual noise

    # Architectural UI Design + Independent Color Palette
    design: str = "romulus"
    palette: str = "auto"        # "auto" (design signature) | any palette ID in PALETTE_ORDER
    accent_override: str = ""
    animations: bool = True
    boot_animation: bool = True  # CRT power-on beam sequence for CRT designs
    reactive_aura: bool = True   # Dynamic scan velocity with tok/s + warm rim aura on high thermals
    scanlines: bool | None = None  # None = follow active UI Design default; True/False = override

    # Legacy alias kept only for seamless config migration
    theme: str = ""

    # Collapsible modules, custom views, session peaks & composite profiles
    active_view: str = "ALL"
    active_profile: str = ""
    cpu_view: str = "htop"       # "htop" | "heat" | "eq"
    show_peaks: bool = False
    expanded: dict[str, bool] = field(default_factory=dict)
    hidden_modules: list[str] = field(default_factory=list)
    custom_views: dict[str, dict[str, bool]] = field(default_factory=dict)
    profiles: dict[str, dict[str, Any]] = field(default_factory=dict)

    # Optional Workload Auto-Profile Switching
    auto_profile: bool = False
    auto_profile_game: str = "GAMING HUD"
    auto_profile_dcc: str = "DCC WORKSTATION"
    auto_profile_llm: str = "LLM OPS"

    # Local LLM Telemetry endpoint override (empty = auto-discover localhost)
    llm_endpoint: str = ""
    llm_api_key: str = ""

    # Thermal & memory caution banner thresholds
    warn_gpu_temp_c: float = 82.0
    warn_cpu_temp_c: float = 86.0
    warn_vram_pct: float = 94.0
    warn_nvme_temp_c: float = 68.0
    warn_ram_avail_gib: float = 4.5

    # Polling & tray
    refresh_ms: int = 1000
    history_points: int = 48
    show_tray: bool = True

    # Runtime-only flag (never serialized): prevents --snapshot / rigbay-verify from overwriting user config
    _ephemeral: bool = field(default=False, repr=False, compare=False)

    @classmethod
    def load(cls, path: Path | None = None) -> "RigbayConfig":
        target = path or config_path()
        if not target.exists():
            # Seamless one-way migration from pre-rebrand ~/.config/dashbox/config.json
            if path is None:
                legacy = target.parent.parent / "dashbox" / "config.json"
                if legacy.exists():
                    target = legacy
                else:
                    return cls()
            else:
                return cls()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        if not isinstance(raw, dict):
            return cls()
        valid = {f.name for f in fields(cls) if not f.name.startswith("_")}
        filtered = {k: v for k, v in raw.items() if k in valid}
        try:
            cfg = cls(**filtered)
        except TypeError:
            return cls()
        # Migrate legacy configs cleanly
        if "design" not in raw and cfg.theme:
            if "vault" in cfg.theme or "pipboy" in cfg.theme:
                cfg.design = "fallout"
            elif "braun" in cfg.theme:
                cfg.design = "braun"
            elif "tokyo" in cfg.theme or "breeze" in cfg.theme or "catppuccin" in cfg.theme:
                cfg.design = "cyberdeck"
            else:
                cfg.design = "romulus"
        try:
            cfg.clamp()
        except (ValueError, TypeError):
            return cls()
        return cfg

    def clamp(self) -> None:
        self.width = max(360, min(1400, int(self.width)))
        self.height = max(180, min(1600, int(self.height)))
        self.opacity = max(0.25, min(1.0, float(self.opacity)))
        self.refresh_ms = max(250, min(5000, int(self.refresh_ms)))
        self.history_points = max(20, min(120, int(self.history_points)))
        if self.window_mode not in ("top", "float", "desktop"):
            self.window_mode = "top"
        if self.dock_edge not in ("top", "bottom"):
            self.dock_edge = "top"
        if self.opacity_mode not in ("auto", "both", "glass", "window", "pseudo"):
            self.opacity_mode = "auto"
        if self.background_preset not in ("none", "blueprint", "hexmesh", "starfield", "topo"):
            self.background_preset = "none"
        if self.background_mode not in ("fill", "fit", "stretch", "tile"):
            self.background_mode = "fill"
        self.background_darkness = max(0.35, min(0.95, float(self.background_darkness)))
        self.background_blur = bool(self.background_blur)
        if self.design not in VALID_DESIGNS:
            self.design = "romulus"
        if self.cpu_view not in ("htop", "heat", "eq"):
            self.cpu_view = "htop"
        self.warn_gpu_temp_c = max(55.0, min(105.0, float(self.warn_gpu_temp_c)))
        self.warn_cpu_temp_c = max(60.0, min(110.0, float(self.warn_cpu_temp_c)))
        self.warn_vram_pct = max(70.0, min(100.0, float(self.warn_vram_pct)))
        self.warn_nvme_temp_c = max(45.0, min(95.0, float(self.warn_nvme_temp_c)))
        self.warn_ram_avail_gib = max(0.5, min(32.0, float(self.warn_ram_avail_gib)))

    def save(self, path: Path | None = None) -> None:
        self.clamp()
        if self._ephemeral and path is None:
            return
        target = path or config_path()
        data = {k: v for k, v in asdict(self).items() if not k.startswith("_")}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            if self.llm_api_key:
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            tmp.replace(target)
        except OSError:
            pass
