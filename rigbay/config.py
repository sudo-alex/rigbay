"""Persistent user configuration & composite profiles for Rigbay."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import sys
import time
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .platform_os import xdg_config_home

CONFIG_SCHEMA_VERSION = 3
MAX_CONFIG_BYTES = 2 * 1024 * 1024
VALID_DESIGNS = ("romulus", "fallout", "nerv", "lcars", "braun", "dotmatrix", "eink", "cyberdeck")
VALID_OPACITY_MODES = ("glass", "window", "off")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlertThresholds:
    """Authoritative warning thresholds derived from RigbayConfig.warn_*."""

    gpu_temp_c: float = 82.0
    cpu_temp_c: float = 86.0
    vram_pct: float = 94.0
    nvme_temp_c: float = 68.0
    ram_avail_gib: float = 4.5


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


_LEGACY_OPACITY_MAP: dict[str, str] = {
    "auto": "glass",
    "both": "glass",
    "pseudo": "glass",
    "solid": "off",
    "none": "off",
    "off": "off",
    "glass": "glass",
    "window": "window",
}


def _normalize_opacity_mode(raw_val: Any, default: str = "glass") -> str:
    if raw_val is None:
        return "off"
    if isinstance(raw_val, str):
        mapped = _LEGACY_OPACITY_MAP.get(raw_val.strip().lower())
        if mapped is not None:
            return mapped
    return default


def _canonical_bg_image(val: str) -> str:
    bi = val.strip()
    if not bi:
        return ""
    if "\x00" not in bi and "\n" not in bi and "\r" not in bi and len(bi) <= 4096:
        return os.path.abspath(os.path.expanduser(bi))
    return val


def _sanitize_llm_endpoint(val: str) -> str:
    ep = val.strip().rstrip("/")
    if not ep:
        return ""
    try:
        parsed_ep = urlparse(ep)
        scheme = (parsed_ep.scheme or "").lower()
        _ = parsed_ep.port
        if scheme in ("http", "https") and parsed_ep.hostname:
            return parsed_ep._replace(scheme=scheme).geturl().rstrip("/")
    except ValueError:
        return ""
    return ""


def _canonical_llm_endpoint(val: str) -> str:
    sanitized = _sanitize_llm_endpoint(val)
    return sanitized if sanitized or not val.strip() else val


def _is_legacy_sentinel_coord(k: str, old_ver: int, raw: dict[str, Any]) -> bool:
    return k in ("x", "y") and old_ver <= 2 and raw.get("x") == -1 and raw.get("y") == -1


def _canonical_raw_for_repair(k: str, v: Any, old_ver: int, raw: dict[str, Any]) -> tuple[bool, Any]:
    """Return (skip_repair_check, canonical_value) so benign normalizations & schema migrations avoid spurious backups."""
    if k == "config_version" or (k == "theme" and old_ver <= 2) or _is_legacy_sentinel_coord(k, old_ver, raw):
        return True, v
    if k == "opacity_mode":
        skip = v is None or (isinstance(v, str) and v.strip().lower() in _LEGACY_OPACITY_MAP)
        return skip, v
    if k == "background_image" and isinstance(v, str):
        return False, _canonical_bg_image(v)
    if k == "llm_endpoint" and isinstance(v, str):
        return False, _canonical_llm_endpoint(v)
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
    if "opacity" in raw_spec and not isinstance(raw_spec["opacity"], bool):
        op = _safe_float(raw_spec["opacity"], -1.0, 0.25, 1.0)
        if op >= 0.25:
            out["opacity"] = op
    if isinstance(raw_spec.get("opacity_mode"), str):
        mapped = _LEGACY_OPACITY_MAP.get(raw_spec["opacity_mode"].strip().lower())
        if mapped is not None:
            out["opacity_mode"] = mapped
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
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if base and os.path.isabs(base):
        return Path(base) / "rigbay"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "rigbay"
        return Path.home() / "AppData" / "Roaming" / "rigbay"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "rigbay"
    return xdg_config_home() / "rigbay"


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

    # Runtime-only fields (never serialized): prevents --snapshot / CLI overrides from overwriting user config
    _ephemeral: bool = field(default=False, repr=False, compare=False)
    _cli_baseline: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def thresholds(self) -> AlertThresholds:
        """Return authoritative warning thresholds sourced from RigbayConfig.warn_*."""
        return AlertThresholds(
            gpu_temp_c=self.warn_gpu_temp_c,
            cpu_temp_c=self.warn_cpu_temp_c,
            vram_pct=self.warn_vram_pct,
            nvme_temp_c=self.warn_nvme_temp_c,
            ram_avail_gib=self.warn_ram_avail_gib,
        )

    @staticmethod
    def _unlink_quiet(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _backup_file(src: Path, suffix: str) -> Path | None:
        """Preserve a 0600 safety copy of a legacy or corrupt config without clobbering existing backups."""
        dst = src.with_name(f"{src.stem}.{suffix}")
        if dst.exists():
            return dst
        tmp: Path | None = None
        try:
            raw_bytes = src.read_bytes()
            tmp = dst.with_name(f".{dst.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
            RigbayConfig._write_atomic_bytes(tmp, raw_bytes)
            tmp.replace(dst)
            tmp = None
            return dst
        except OSError as exc:
            _log.debug("Config backup failed for %s: %s", src, exc)
            return None
        finally:
            if tmp is not None:
                RigbayConfig._unlink_quiet(tmp)

    @classmethod
    def _resolve_load_target(cls, path: Path | None) -> tuple[Path | None, bool]:
        target = path or config_path()
        if target.exists():
            return target, False
        if path is None:
            legacy = target.parent.parent / "dashbox" / "config.json"
            if legacy.exists():
                return legacy, True
        return None, False

    @classmethod
    def _read_raw_json(cls, target: Path) -> dict[str, Any] | None:
        try:
            if target.stat().st_size > MAX_CONFIG_BYTES:
                cls._backup_file(target, f"corrupt-{int(time.time())}.bak")
                return None
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError, RecursionError) as exc:
            _log.warning("Failed to read config %s: %s", target, exc)
            cls._backup_file(target, f"corrupt-{int(time.time())}.bak")
            return None
        if not isinstance(raw, dict):
            cls._backup_file(target, f"corrupt-{int(time.time())}.bak")
            return None
        return raw

    def _apply_legacy_migrations(self, raw: dict[str, Any], old_ver: int) -> None:
        if "design" not in raw and isinstance(self.theme, str) and self.theme:
            if "vault" in self.theme or "pipboy" in self.theme:
                self.design = "fallout"
            elif "braun" in self.theme:
                self.design = "braun"
            elif "tokyo" in self.theme or "breeze" in self.theme or "catppuccin" in self.theme:
                self.design = "cyberdeck"
            else:
                self.design = "romulus"
        if "opacity_mode" in raw:
            self.opacity_mode = _normalize_opacity_mode(raw["opacity_mode"], self.opacity_mode)
        if old_ver <= 2 and raw.get("x") == -1 and raw.get("y") == -1:
            self.x = None
            self.y = None

    def _has_repaired_fields(self, filtered: dict[str, Any], old_ver: int, raw: dict[str, Any]) -> bool:
        for k, raw_val in filtered.items():
            skip, canon_val = _canonical_raw_for_repair(k, raw_val, old_ver, raw)
            if not skip and not _values_equivalent(canon_val, getattr(self, k)):
                return True
        return False

    @classmethod
    def load(cls, path: Path | None = None) -> RigbayConfig:
        target, migrated_dir = cls._resolve_load_target(path)
        if target is None:
            return cls()
        raw = cls._read_raw_json(target)
        if raw is None:
            return cls()

        old_ver = _safe_int(raw.get("config_version", 0 if migrated_dir else 1), 1, 0, 999)
        if old_ver != CONFIG_SCHEMA_VERSION and not migrated_dir:
            cls._backup_file(target, f"v{old_ver}.bak.json")

        valid = {f.name for f in fields(cls) if not f.name.startswith("_")}
        filtered = {k: v for k, v in raw.items() if k in valid}
        try:
            cfg = cls(**filtered)
        except TypeError:
            cfg = cls()
            for k, v in filtered.items():
                setattr(cfg, k, v)

        cfg._apply_legacy_migrations(raw, old_ver)
        cfg.config_version = CONFIG_SCHEMA_VERSION
        cfg.clamp()
        if not migrated_dir and cfg._has_repaired_fields(filtered, old_ver, raw):
            cls._backup_file(target, f"repaired-{int(time.time())}.bak")
        return cfg

    def _clamp_geometry_and_mode(self) -> None:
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
        self.opacity_mode = _normalize_opacity_mode(self.opacity_mode, "glass")

    def _clamp_backdrop(self) -> None:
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

    def _clamp_design_and_flags(self) -> None:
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

    def _clamp_collections(self) -> None:
        self.expanded = {str(k): bool(v) for k, v in self.expanded.items()} if isinstance(self.expanded, dict) else {}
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

    def _clamp_profile_labels(self) -> None:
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

    def _clamp_endpoints_and_thresholds(self) -> None:
        self._clamp_profile_labels()
        self.llm_endpoint = _sanitize_llm_endpoint(self.llm_endpoint) if isinstance(self.llm_endpoint, str) else ""
        if not isinstance(self.llm_api_key, str) or len(self.llm_api_key) > 512:
            self.llm_api_key = ""
        self.warn_gpu_temp_c = _safe_float(self.warn_gpu_temp_c, 82.0, 55.0, 105.0)
        self.warn_cpu_temp_c = _safe_float(self.warn_cpu_temp_c, 86.0, 60.0, 110.0)
        self.warn_vram_pct = _safe_float(self.warn_vram_pct, 94.0, 70.0, 100.0)
        self.warn_nvme_temp_c = _safe_float(self.warn_nvme_temp_c, 68.0, 45.0, 95.0)
        self.warn_ram_avail_gib = _safe_float(self.warn_ram_avail_gib, 4.5, 0.5, 32.0)

    def clamp(self) -> None:
        self._clamp_geometry_and_mode()
        self._clamp_backdrop()
        self._clamp_design_and_flags()
        self._clamp_collections()
        self._clamp_endpoints_and_thresholds()

    @staticmethod
    def _safe_close_fd(fd: int) -> None:
        try:
            os.close(fd)
        except OSError:
            pass

    @staticmethod
    def _open_fd_text(fd: int):
        try:
            return os.fdopen(fd, "w", encoding="utf-8")
        except (OSError, ValueError, TypeError):
            RigbayConfig._safe_close_fd(fd)
            raise

    @staticmethod
    def _write_atomic_bytes(tmp: Path, raw_bytes: bytes) -> None:
        if sys.platform == "win32":
            tmp.write_bytes(raw_bytes)
            return
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw_bytes)
                fh.flush()
                os.fsync(fh.fileno())
        except (OSError, ValueError, TypeError):
            RigbayConfig._safe_close_fd(fd)
            raise

    @staticmethod
    def _write_atomic_payload(tmp: Path, payload: str) -> None:
        if sys.platform == "win32":
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            return
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with RigbayConfig._open_fd_text(fd) as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())

    def _effective_save_data(self, explicit_path: Path | None) -> dict[str, Any]:
        if explicit_path is not None or not self._cli_baseline:
            return {k: v for k, v in asdict(self).items() if not k.startswith("_")}
        field_names = {f.name for f in fields(self)}
        overrides = {
            k: v for k, v in self._cli_baseline.items() if k in field_names and not k.startswith("_")
        }
        effective = replace(self, _cli_baseline={}, **overrides) if overrides else self
        effective.clamp()
        return {k: v for k, v in asdict(effective).items() if not k.startswith("_")}

    @staticmethod
    def _fsync_dir_best_effort(directory: Path) -> None:
        if sys.platform == "win32":
            return
        try:
            dir_fd = os.open(str(directory), os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)

    def save(self, path: Path | None = None) -> bool:
        self.clamp()
        if self._ephemeral and path is None:
            return True
        target = path or config_path()
        data = self._effective_save_data(path)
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
            self._write_atomic_payload(tmp, payload)
            tmp.replace(target)
            tmp = None
            self._fsync_dir_best_effort(target.parent)
            return True
        except OSError as exc:
            _log.warning("Failed to save config to %s: %s", target, exc)
            return False
        finally:
            if tmp is not None:
                self._unlink_quiet(tmp)
