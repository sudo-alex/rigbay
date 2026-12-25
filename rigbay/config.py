"""Persistent user configuration & composite profiles for Rigbay."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import time
from typing import Any
from urllib.parse import urlparse


CONFIG_SCHEMA_VERSION = 3
MAX_CONFIG_BYTES = 2 * 1024 * 1024
VALID_DESIGNS = ("romulus", "fallout", "nerv", "lcars", "braun", "dotmatrix", "eink", "cyberdeck")
VALID_OPACITY_MODES = ("glass", "window", "off")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_log = logging.getLogger(__name__)


def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        if isinstance(val, bool):
            return default
        if isinstance(val, float) and not math.isfinite(val):
            return default
        return max(lo, min(hi, int(val)))
    except (ValueError, TypeError, OverflowError):
        return default


def _safe_optional_int(val: Any, lo: int, hi: int) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        if isinstance(val, float) and not math.isfinite(val):
            return None
        return max(lo, min(hi, int(val)))
    except (ValueError, TypeError, OverflowError):
        return None


def _safe_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        if isinstance(val, bool):
            return default
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))
    except (ValueError, TypeError, OverflowError):
        return default


def _values_equivalent(before: Any, after: Any) -> bool:
    """Compare raw JSON field vs clamped field without overflowing huge integers."""
    if before == after:
        return True
    if (
        isinstance(before, (int, float))
        and isinstance(after, (int, float))
        and not isinstance(before, bool)
        and not isinstance(after, bool)
    ):
        try:
            bf = float(before)
            af = float(after)
            return math.isfinite(bf) and math.isfinite(af) and bf == af
        except OverflowError:
            return False
    return False


def _canonical_raw_for_repair(k: str, v: Any, old_ver: int, raw: dict[str, Any]) -> tuple[bool, Any]:
    """Return (skip_repair_check, canonical_value) so benign normalizations & schema migrations avoid spurious backups."""
    if k == "config_version":
        return True, v
    if k in ("x", "y") and old_ver <= 2 and raw.get("x") == -1 and raw.get("y") == -1:
        return True, v
    if k == "theme" and old_ver <= 2:
        return True, v
    if k == "opacity_mode":
        if v is None:
            return True, v
        if isinstance(v, str) and v.strip().lower() in (
            "auto", "both", "pseudo", "solid", "none", "off", "glass", "window"
        ):
            return True, v
        return False, v
    if k == "background_image" and isinstance(v, str):
        bi = v.strip()
        if not bi:
            return False, ""
        if "\x00" not in bi and "\n" not in bi and "\r" not in bi and len(bi) <= 4096:
            return False, os.path.abspath(os.path.expanduser(bi))
        return False, v
    if k == "llm_endpoint" and isinstance(v, str):
        ep = v.strip().rstrip("/")
        if not ep:
            return False, ""
        try:
            parsed_ep = urlparse(ep)
            scheme = (parsed_ep.scheme or "").lower()
            _ = parsed_ep.port
            if scheme in ("http", "https") and parsed_ep.hostname:
                return False, parsed_ep._replace(scheme=scheme).geturl().rstrip("/")
        except ValueError:
            pass
        return False, v
    if k == "accent_override" and isinstance(v, str) and _HEX_COLOR_RE.match(v.strip()):
        return False, v.strip()
    return False, v


def _sanitize_profile_spec(raw_spec: dict[str, Any]) -> dict[str, Any]:
    """Sanitize every field of a custom composite profile so selecting it never throws in a Qt slot."""
    out: dict[str, Any] = {}
    if isinstance(raw_spec.get("description"), str):
        out["description"] = raw_spec["description"].strip()[:120]
    if isinstance(raw_spec.get("design"), str) and raw_spec["design"] in VALID_DESIGNS:
        out["design"] = raw_spec["design"]
    if isinstance(raw_spec.get("palette"), str) and raw_spec["palette"].strip():
        out["palette"] = raw_spec["palette"].strip()[:64]
    if isinstance(raw_spec.get("view"), str) and raw_spec["view"].strip():
        out["view"] = raw_spec["view"].strip()[:24]
    if "opacity" in raw_spec:
        raw_op = raw_spec["opacity"]
        if not isinstance(raw_op, bool):
            try:
                f = float(raw_op)
                if math.isfinite(f):
                    out["opacity"] = max(0.25, min(1.0, f))
            except (ValueError, TypeError, OverflowError):
                pass
    if isinstance(raw_spec.get("opacity_mode"), str):
        om = raw_spec["opacity_mode"].strip().lower()
        if om in ("auto", "both", "pseudo"):
            out["opacity_mode"] = "glass"
        elif om in ("solid", "none"):
            out["opacity_mode"] = "off"
        elif om in VALID_OPACITY_MODES:
            out["opacity_mode"] = om
    if raw_spec.get("window_mode") in ("top", "float", "desktop"):
        out["window_mode"] = raw_spec["window_mode"]
    if "dock_mode" in raw_spec:
        out["dock_mode"] = bool(raw_spec["dock_mode"])
    return out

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
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "rigbay"
        return Path.home() / "AppData" / "Roaming" / "rigbay"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "rigbay"
    return Path.home() / ".config" / "rigbay"


def config_path() -> Path:
    return config_dir() / "config.json"


@dataclass
class RigbayConfig:
    # Schema version for safe forward upgrades & automatic migration backups
    config_version: int = CONFIG_SCHEMA_VERSION

    # Window placement & behavior (None = unset; supports negative multi-monitor coordinates)
    x: int | None = None
    y: int | None = None
    width: int = 472
    height: int = 860
    window_mode: str = "top"     # "top" | "float" | "desktop"
    locked: bool = False
    auto_fit: bool = True
    magnetic_snap: bool = True   # Gentle 8px magnetic edge/corner snap on drag
    dock_mode: bool = False      # Slim 42px horizontal edge ticker bar
    dock_edge: str = "top"       # "top" | "bottom"

    # Transparency & optional Terminator-style Background Image / Subtle Texture
    opacity: float = 0.78        # 0.25 .. 1.00 (1.00 = true 100% solid)
    opacity_mode: str = "glass"  # "glass" | "window" | "off" (100% solid)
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

    @staticmethod
    def _backup_file(src: Path, suffix: str) -> Path | None:
        """Preserve a safety copy of a legacy or corrupt config without clobbering existing backups."""
        try:
            dst = src.with_name(f"{src.stem}.{suffix}")
            if dst.exists():
                return dst
            shutil.copy2(src, dst)
            return dst
        except OSError:
            return None

    @classmethod
    def load(cls, path: Path | None = None) -> "RigbayConfig":
        target = path or config_path()
        migrated_from_legacy_dir = False
        if not target.exists():
            # Seamless one-way migration from pre-rebrand ~/.config/dashbox/config.json
            if path is None:
                legacy = target.parent.parent / "dashbox" / "config.json"
                if legacy.exists():
                    target = legacy
                    migrated_from_legacy_dir = True
                else:
                    return cls()
            else:
                return cls()

        try:
            if target.stat().st_size > MAX_CONFIG_BYTES:
                cls._backup_file(target, f"corrupt-{int(time.time())}.bak")
                return cls()
            raw = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            cls._backup_file(target, f"corrupt-{int(time.time())}.bak")
            return cls()
        if not isinstance(raw, dict):
            cls._backup_file(target, f"corrupt-{int(time.time())}.bak")
            return cls()

        old_ver = _safe_int(raw.get("config_version", 0 if migrated_from_legacy_dir else 1), 1, 0, 999)
        if old_ver != CONFIG_SCHEMA_VERSION and not migrated_from_legacy_dir:
            cls._backup_file(target, f"v{old_ver}.bak.json")

        valid = {f.name for f in fields(cls) if not f.name.startswith("_")}
        filtered = {k: v for k, v in raw.items() if k in valid}
        try:
            cfg = cls(**filtered)
        except TypeError:
            # Fall back key-by-key so one bad key never wipes custom views/profiles
            cfg = cls()
            for k, v in filtered.items():
                setattr(cfg, k, v)

        # Migrate legacy schema fields cleanly (v0/v1 -> v3)
        if "design" not in raw and isinstance(cfg.theme, str) and cfg.theme:
            if "vault" in cfg.theme or "pipboy" in cfg.theme:
                cfg.design = "fallout"
            elif "braun" in cfg.theme:
                cfg.design = "braun"
            elif "tokyo" in cfg.theme or "breeze" in cfg.theme or "catppuccin" in cfg.theme:
                cfg.design = "cyberdeck"
            else:
                cfg.design = "romulus"

        # Migrate removed/legacy opacity modes cleanly (null / "solid" / "none" -> "off"; "auto" / "both" / "pseudo" -> "glass")
        if "opacity_mode" in raw:
            raw_om_val = raw["opacity_mode"]
            if raw_om_val is None:
                cfg.opacity_mode = "off"
            elif isinstance(raw_om_val, str):
                raw_om = raw_om_val.strip().lower()
                if raw_om in ("auto", "both", "pseudo"):
                    cfg.opacity_mode = "glass"
                elif raw_om in ("solid", "none", "off"):
                    cfg.opacity_mode = "off"

        # Migrate legacy (-1, -1) unset window coordinate sentinel to (None, None) only when old_ver <= 2
        if old_ver <= 2 and raw.get("x") == -1 and raw.get("y") == -1:
            cfg.x = None
            cfg.y = None

        cfg.config_version = CONFIG_SCHEMA_VERSION
        cfg.clamp()
        if not migrated_from_legacy_dir:
            after_map = {k: getattr(cfg, k) for k in filtered}
            repaired = False
            for k, raw_val in filtered.items():
                skip, canon_val = _canonical_raw_for_repair(k, raw_val, old_ver, raw)
                if skip:
                    continue
                if not _values_equivalent(canon_val, after_map[k]):
                    repaired = True
                    break
            if repaired:
                cls._backup_file(target, f"repaired-{int(time.time())}.bak")
        return cfg

    def clamp(self) -> None:
        self.config_version = CONFIG_SCHEMA_VERSION
        self.x = _safe_optional_int(self.x, -32768, 32768)
        self.y = _safe_optional_int(self.y, -32768, 32768)
        self.width = _safe_int(self.width, 472, 360, 1400)
        self.height = _safe_int(self.height, 860, 180, 1600)
        self.opacity = _safe_float(self.opacity, 0.78, 0.25, 1.0)
        self.refresh_ms = _safe_int(self.refresh_ms, 1000, 250, 5000)
        self.history_points = _safe_int(self.history_points, 48, 20, 120)

        if self.window_mode not in ("top", "float", "desktop"):
            self.window_mode = "top"
        if self.dock_edge not in ("top", "bottom"):
            self.dock_edge = "top"
        if self.opacity_mode in ("auto", "both", "pseudo"):
            self.opacity_mode = "glass"
        elif self.opacity_mode in ("solid", "none"):
            self.opacity_mode = "off"
        elif self.opacity_mode not in VALID_OPACITY_MODES:
            self.opacity_mode = "glass"

        if self.background_preset not in ("none", "blueprint", "hexmesh", "starfield", "topo"):
            self.background_preset = "none"
        if self.background_mode not in ("fill", "fit", "stretch", "tile"):
            self.background_mode = "fill"
        if isinstance(self.background_image, str):
            bi = self.background_image.strip()
            if not bi or "\x00" in bi or "\n" in bi or "\r" in bi or len(bi) > 4096:
                self.background_image = ""
            else:
                self.background_image = os.path.abspath(os.path.expanduser(bi))
        else:
            self.background_image = ""
        self.background_darkness = _safe_float(self.background_darkness, 0.78, 0.35, 0.95)
        self.background_blur = bool(self.background_blur)

        if self.design not in VALID_DESIGNS:
            self.design = "romulus"
        if not isinstance(self.palette, str) or not self.palette.strip():
            self.palette = "auto"
        if not isinstance(self.accent_override, str) or not _HEX_COLOR_RE.match(self.accent_override.strip()):
            self.accent_override = ""
        else:
            self.accent_override = self.accent_override.strip()

        if self.cpu_view not in ("htop", "heat", "eq"):
            self.cpu_view = "htop"
        self.locked = bool(self.locked)
        self.auto_fit = bool(self.auto_fit)
        self.magnetic_snap = bool(self.magnetic_snap)
        self.dock_mode = bool(self.dock_mode)
        self.kwin_blur = bool(self.kwin_blur)
        self.animations = bool(self.animations)
        self.boot_animation = bool(self.boot_animation)
        self.reactive_aura = bool(self.reactive_aura)
        if self.scanlines is not None:
            self.scanlines = bool(self.scanlines)
        self.show_peaks = bool(self.show_peaks)
        self.show_tray = bool(self.show_tray)
        self.auto_profile = bool(self.auto_profile)

        # Deep-sanitize collection fields so corrupted nested JSON never crashes UI
        if isinstance(self.expanded, dict):
            self.expanded = {str(k): bool(v) for k, v in self.expanded.items()}
        else:
            self.expanded = {}
        if isinstance(self.hidden_modules, list):
            self.hidden_modules = [str(x) for x in self.hidden_modules if isinstance(x, str)]
        else:
            self.hidden_modules = []
        if isinstance(self.custom_views, dict):
            self.custom_views = {
                str(vk)[:24]: {str(mk): bool(mv) for mk, mv in vv.items()}
                for vk, vv in list(self.custom_views.items())[:50]
                if isinstance(vv, dict)
            }
        else:
            self.custom_views = {}
        if isinstance(self.profiles, dict):
            self.profiles = {
                str(pk)[:24]: _sanitize_profile_spec(pv)
                for pk, pv in list(self.profiles.items())[:50]
                if isinstance(pv, dict)
            }
        else:
            self.profiles = {}

        if not isinstance(self.active_view, str) or not self.active_view.strip():
            self.active_view = "ALL"
        if not isinstance(self.active_profile, str):
            self.active_profile = ""
        if not isinstance(self.theme, str):
            self.theme = ""
        if not isinstance(self.auto_profile_game, str) or not self.auto_profile_game.strip():
            self.auto_profile_game = "GAMING HUD"
        if not isinstance(self.auto_profile_dcc, str) or not self.auto_profile_dcc.strip():
            self.auto_profile_dcc = "DCC WORKSTATION"
        if not isinstance(self.auto_profile_llm, str) or not self.auto_profile_llm.strip():
            self.auto_profile_llm = "LLM OPS"
        if isinstance(self.llm_endpoint, str):
            ep = self.llm_endpoint.strip().rstrip("/")
            if ep:
                try:
                    parsed_ep = urlparse(ep)
                    scheme = (parsed_ep.scheme or "").lower()
                    _ = parsed_ep.port
                    if scheme not in ("http", "https") or not parsed_ep.hostname:
                        ep = ""
                    else:
                        ep = parsed_ep._replace(scheme=scheme).geturl().rstrip("/")
                except ValueError:
                    ep = ""
            self.llm_endpoint = ep
        else:
            self.llm_endpoint = ""
        if not isinstance(self.llm_api_key, str) or len(self.llm_api_key) > 512:
            self.llm_api_key = ""

        self.warn_gpu_temp_c = _safe_float(self.warn_gpu_temp_c, 82.0, 55.0, 105.0)
        self.warn_cpu_temp_c = _safe_float(self.warn_cpu_temp_c, 86.0, 60.0, 110.0)
        self.warn_vram_pct = _safe_float(self.warn_vram_pct, 94.0, 70.0, 100.0)
        self.warn_nvme_temp_c = _safe_float(self.warn_nvme_temp_c, 68.0, 45.0, 95.0)
        self.warn_ram_avail_gib = _safe_float(self.warn_ram_avail_gib, 4.5, 0.5, 32.0)

    def save(self, path: Path | None = None) -> bool:
        self.clamp()
        if self._ephemeral and path is None:
            return True
        target = path or config_path()
        data = {k: v for k, v in asdict(self).items() if not k.startswith("_")}
        payload = json.dumps(data, indent=2) + "\n"
        tmp: Path | None = None
        try:
            parent_existed = target.parent.exists()
            target.parent.mkdir(parents=True, exist_ok=True)
            if sys.platform != "win32" and not parent_existed:
                try:
                    os.chmod(target.parent, 0o700)
                except OSError:
                    pass
            tmp = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
            if sys.platform == "win32":
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
            else:
                fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    fh = os.fdopen(fd, "w", encoding="utf-8")
                except BaseException:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    raise
                with fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
            tmp.replace(target)
            tmp = None
            if sys.platform != "win32":
                try:
                    dir_fd = os.open(str(target.parent), os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    pass
            return True
        except OSError as exc:
            _log.warning("Failed to save config to %s: %s", target, exc)
            return False
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
