"""Async installed-package inventory across Linux (APT/Snap/Flatpak/RPM/Pacman), Windows (WinReg/Scoop), macOS (Homebrew/Apps), Pip, and Cargo."""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib.metadata as importlib_metadata
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import threading
import time

from ..platform_os import IS_MACOS, IS_WINDOWS, NO_WINDOW_FLAGS
from .fs_safety import _is_link_or_reparse

logger = logging.getLogger(__name__)


@dataclass
class PackageEntry:
    name: str
    version: str
    source: str           # "apt-manual" | "apt" | "flatpak" | "pip" | "cargo"
    size_kb: int = 0
    section: str = ""
    summary: str = ""


@dataclass
class PackageInventory:
    entries: list[PackageEntry] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    total_size_kb: dict[str, int] = field(default_factory=dict)


_SIZE_RE = re.compile(r"([\d.,]+)\s*([KMGT]?i?B)", re.IGNORECASE)


def _parse_human_size_kb(raw: str) -> int:
    """Convert Flatpak size strings like '412.5 MB', '1,234.5 MB', or '1,2 GB' into KiB."""
    m = _SIZE_RE.search(raw.replace("\xa0", " "))
    if not m:
        return 0
    num_s = m.group(1)
    if "," in num_s and "." in num_s:
        num_s = num_s.replace(".", "").replace(",", ".") if num_s.rfind(",") > num_s.rfind(".") else num_s.replace(",", "")
    elif "," in num_s:
        parts = num_s.split(",")
        is_thousands = len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3)
        num_s = num_s.replace(",", "") if is_thousands else num_s.replace(",", ".")
    try:
        val = float(num_s)
    except ValueError:
        return 0
    if val <= 0:
        return 0
    unit = m.group(2).upper()
    if unit.startswith("T"):
        return int(val * 1024 * 1024 * 1024)
    if unit.startswith("G"):
        return int(val * 1024 * 1024)
    if unit.startswith("M"):
        return int(val * 1024)
    if unit.startswith("K"):
        return int(val)
    return max(1, int(val / 1024))


def _reap_proc(proc: subprocess.Popen[str]) -> None:
    """Terminate/kill and wait for a Popen handle so no zombie processes remain."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=0.2)
        return
    except (OSError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=0.2)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _poll_proc_output(
    proc: subprocess.Popen[str],
    cancel: threading.Event | None,
    deadline: float,
) -> tuple[int, str]:
    while True:
        if cancel is not None and cancel.is_set():
            return -1, ""
        rem = deadline - time.monotonic()
        if rem <= 0:
            return -1, ""
        try:
            out, _ = proc.communicate(timeout=min(0.08, rem))
            return int(proc.returncode or 0), out or ""
        except subprocess.TimeoutExpired:
            continue


def _close_proc_stdout(proc: subprocess.Popen[str]) -> None:
    if proc.stdout is None:
        return
    try:
        proc.stdout.close()
    except OSError:
        pass


def _run_cmd_cancellable(
    args: list[str],
    timeout: float,
    cancel: threading.Event | None = None,
) -> tuple[int, str]:
    """Run a command with cooperative cancellation so app shutdown never hangs on slow package managers."""
    if cancel is not None and cancel.is_set():
        return -1, ""
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if NO_WINDOW_FLAGS:
        kwargs["creationflags"] = NO_WINDOW_FLAGS
    try:
        proc = subprocess.Popen(args, **kwargs)
    except OSError:
        return -1, ""
    deadline = time.monotonic() + max(0.2, float(timeout))
    try:
        return _poll_proc_output(proc, cancel, deadline)
    except (OSError, ValueError):
        return -1, ""
    finally:
        _close_proc_stdout(proc)
        _reap_proc(proc)


def _read_winreg_uninstall_entry(winreg, appk, seen: set[str]) -> PackageEntry | None:
    try:
        disp, _ = winreg.QueryValueEx(appk, "DisplayName")
    except OSError:
        return None
    name = str(disp).strip()
    if not name or name.lower() in seen:
        return None
    seen.add(name.lower())
    ver = ""
    pub = ""
    size_kb = 0
    try:
        ver = str(winreg.QueryValueEx(appk, "DisplayVersion")[0]).strip()
    except OSError:
        pass
    try:
        pub = str(winreg.QueryValueEx(appk, "Publisher")[0]).strip()
    except OSError:
        pass
    try:
        sz = winreg.QueryValueEx(appk, "EstimatedSize")[0]
        if isinstance(sz, int) and sz > 0:
            size_kb = sz
    except OSError:
        pass
    return PackageEntry(
        name=name[:48],
        version=ver[:24],
        source="win",
        size_kb=size_kb,
        section="windows",
        summary=pub[:80],
    )


def _read_winreg_subkey_entry(winreg, root, cname: str, seen: set[str]) -> PackageEntry | None:
    try:
        with winreg.OpenKey(root, cname) as appk:
            return _read_winreg_uninstall_entry(winreg, appk, seen)
    except OSError:
        return None


def _enum_winreg_names(winreg, root) -> list[str]:
    names: list[str] = []
    for i in range(winreg.QueryInfoKey(root)[0]):
        try:
            names.append(winreg.EnumKey(root, i))
        except OSError:
            continue
    return names


def _collect_winreg_hive(winreg, hive, subkey: str, seen: set[str]) -> list[PackageEntry]:
    entries: list[PackageEntry] = []
    try:
        root = winreg.OpenKey(hive, subkey)
    except OSError:
        return entries
    with root:
        for cname in _enum_winreg_names(winreg, root):
            ent = _read_winreg_subkey_entry(winreg, root, cname, seen)
            if ent is not None:
                entries.append(ent)
    return entries


def _read_macos_plist(info_plist: Path) -> tuple[str, str]:
    if not info_plist.is_file():
        return "", ""
    try:
        with info_plist.open("rb") as fh:
            meta = plistlib.load(fh)
        ver = str(meta.get("CFBundleShortVersionString") or meta.get("CFBundleVersion") or "")
        bid = str(meta.get("CFBundleIdentifier") or "")
        return ver, bid
    except (OSError, plistlib.InvalidFileException, ValueError, TypeError, KeyError) as exc:
        logger.debug("Reading Info.plist %s failed: %s", info_plist, exc)
        return "", ""


def _cargo_bins_size(cargo_bin: Path, bins: list[str]) -> int:
    size_b = 0
    for b in bins:
        try:
            size_b += (cargo_bin / b).stat().st_size
        except OSError:
            pass
    return size_b


def _collect_cargo_crates_json(crates_json: Path, cargo_bin: Path) -> list[PackageEntry] | None:
    if not crates_json.exists():
        return None
    try:
        data = json.loads(crates_json.read_text(encoding="utf-8"))
        installs = data.get("installs") or {}
    except (OSError, json.JSONDecodeError, ValueError, TypeError, AttributeError) as exc:
        logger.debug("Parsing cargo .crates2.json failed: %s", exc)
        return None
    entries: list[PackageEntry] = []
    for spec, info in installs.items():
        parts = spec.split()
        bins = info.get("bins") or []
        entries.append(
            PackageEntry(
                name=parts[0],
                version=parts[1] if len(parts) > 1 else "",
                source="cargo",
                size_kb=_cargo_bins_size(cargo_bin, bins) // 1024,
                section="rust",
                summary=", ".join(bins),
            )
        )
    return entries


class PackageCollector:
    """Gathers installed packages from APT, Flatpak, Python, and Cargo."""

    @staticmethod
    def _collect_apt(cancel: threading.Event | None = None) -> tuple[list[PackageEntry], set[str]]:
        manual: set[str] = set()
        rc_m, out_m = _run_cmd_cancellable(["apt-mark", "showmanual"], timeout=8, cancel=cancel)
        if rc_m == 0:
            manual = {ln.strip() for ln in out_m.splitlines() if ln.strip()}

        entries: list[PackageEntry] = []
        rc, out = _run_cmd_cancellable(
            [
                "dpkg-query",
                "-W",
                "-f=${db:Status-Abbrev}\t${Package}\t${Architecture}\t${Version}\t${Installed-Size}\t${Section}\t${binary:Summary}\n",
            ],
            timeout=12,
            cancel=cancel,
        )
        if rc != 0:
            return entries, manual

        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 7 or not parts[0].startswith("ii"):
                continue
            _, name, arch, version, size_s, section, summary = parts[:7]
            size_kb = int(size_s) if size_s.strip().isdigit() else 0
            src = "apt-manual" if (name in manual or f"{name}:{arch}" in manual) else "apt"
            display_name = name if arch in ("amd64", "all", "") else f"{name}:{arch}"
            entries.append(
                PackageEntry(
                    name=display_name,
                    version=version,
                    source=src,
                    size_kb=size_kb,
                    section=section,
                    summary=summary,
                )
            )
        return entries, manual

    @staticmethod
    def _collect_flatpak(cancel: threading.Event | None = None) -> list[PackageEntry]:
        entries: list[PackageEntry] = []
        rc, out = _run_cmd_cancellable(
            ["flatpak", "list", "--app", "--columns=name,application,version,size,origin"],
            timeout=8,
            cancel=cancel,
        )
        if rc != 0:
            return entries
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            name, app_id = parts[0].strip(), parts[1].strip()
            ver = parts[2].strip() if len(parts) > 2 else ""
            sz_s = parts[3].strip() if len(parts) > 3 else ""
            origin = parts[4].strip() if len(parts) > 4 else ""
            entries.append(
                PackageEntry(
                    name=name or app_id,
                    version=ver or "latest",
                    source="flatpak",
                    size_kb=_parse_human_size_kb(sz_s),
                    section=origin,
                    summary=app_id,
                )
            )
        return entries

    @staticmethod
    def _collect_pip() -> list[PackageEntry]:
        entries: list[PackageEntry] = []
        seen: set[str] = set()
        try:
            dists = list(importlib_metadata.distributions())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.debug("Enumerating pip distributions failed: %s", exc)
            return entries

        for dist in dists:
            meta = dist.metadata
            raw_name = meta["Name"] if "Name" in meta else ""
            name = (raw_name or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            raw_summary = meta["Summary"] if "Summary" in meta else ""
            entries.append(
                PackageEntry(
                    name=name,
                    version=(dist.version or "").strip(),
                    source="pip",
                    size_kb=0,
                    section="python",
                    summary=(raw_summary or "").strip()[:120],
                )
            )
        return entries

    @staticmethod
    def _collect_cargo() -> list[PackageEntry]:
        cargo_dir = Path.home() / ".cargo"
        cargo_bin = cargo_dir / "bin"
        parsed = _collect_cargo_crates_json(cargo_dir / ".crates2.json", cargo_bin)
        if parsed is not None:
            return parsed

        entries: list[PackageEntry] = []
        if not cargo_bin.exists():
            return entries
        try:
            for p in sorted(cargo_bin.iterdir()):
                if p.is_file() and os.access(p, os.X_OK):
                    entries.append(
                        PackageEntry(
                            name=p.name,
                            version="",
                            source="cargo",
                            size_kb=p.stat().st_size // 1024,
                            section="rust",
                            summary="~/.cargo/bin",
                        )
                    )
        except OSError as exc:
            logger.debug("Scanning ~/.cargo/bin failed: %s", exc)
        return entries

    @staticmethod
    def _collect_snap(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect installed Snap packages (Ubuntu 24.04 / 26.04 LTS)."""
        if not shutil.which("snap"):
            return []
        rc, out = _run_cmd_cancellable(["snap", "list"], timeout=6, cancel=cancel)
        if rc != 0:
            return []
        entries: list[PackageEntry] = []
        for line in out.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 4:
                continue
            pub = cols[4] if len(cols) > 4 else ""
            entries.append(
                PackageEntry(
                    name=cols[0],
                    version=cols[1],
                    source="snap",
                    size_kb=0,
                    section=cols[3],
                    summary=f"snap · {pub}".strip(" ·"),
                )
            )
        return entries

    @staticmethod
    def _collect_rpm(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect installed RPM packages (Fedora KDE / openSUSE)."""
        if not shutil.which("rpm"):
            return []
        rc, out = _run_cmd_cancellable(
            ["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\t%{SIZE}\t%{GROUP}\t%{SUMMARY}\n"],
            timeout=10,
            cancel=cancel,
        )
        if rc != 0:
            return []
        entries: list[PackageEntry] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 5:
                continue
            name, ver, sz_s, grp, summary = parts[:5]
            entries.append(
                PackageEntry(
                    name=name,
                    version=ver,
                    source="rpm",
                    size_kb=(int(sz_s) // 1024) if sz_s.isdigit() else 0,
                    section=grp,
                    summary=summary[:120],
                )
            )
        return entries

    @staticmethod
    def _collect_pacman(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect explicitly installed Pacman packages (Arch / CachyOS / SteamOS)."""
        if not shutil.which("pacman"):
            return []
        rc, out = _run_cmd_cancellable(["pacman", "-Qe"], timeout=8, cancel=cancel)
        if rc != 0:
            return []
        return [
            PackageEntry(
                name=cols[0],
                version=cols[1],
                source="pacman",
                size_kb=0,
                section="pacman",
                summary="Explicitly installed",
            )
            for line in out.splitlines()
            if len(cols := line.split()) >= 2
        ]

    @staticmethod
    def _collect_windows_apps() -> list[PackageEntry]:
        """Zero-subprocess Windows installed apps scan via HKLM & HKCU Uninstall registry."""
        if sys.platform != "win32":
            return []
        try:
            import winreg
        except ImportError:
            return []
        hives = (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        )
        entries: list[PackageEntry] = []
        seen: set[str] = set()
        for hive, subkey in hives:
            entries.extend(_collect_winreg_hive(winreg, hive, subkey, seen))
        return entries

    @staticmethod
    def _collect_scoop() -> list[PackageEntry]:
        """Zero-subprocess Windows Scoop package scan (~/scoop/apps)."""
        scoop_dir = Path.home() / "scoop" / "apps"
        if not scoop_dir.is_dir():
            return []
        entries: list[PackageEntry] = []
        try:
            for app_dir in sorted(scoop_dir.iterdir()):
                if not app_dir.is_dir() or app_dir.name == "scoop":
                    continue
                cur = app_dir / "current"
                ver = os.path.basename(os.path.realpath(cur)) if (cur.is_symlink() or _is_link_or_reparse(cur)) else ""
                entries.append(
                    PackageEntry(
                        name=app_dir.name,
                        version=ver,
                        source="scoop",
                        size_kb=0,
                        section="scoop",
                        summary="Scoop package",
                    )
                )
        except OSError as exc:
            logger.debug("Scanning Scoop apps failed: %s", exc)
        return entries

    @staticmethod
    def _collect_homebrew(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect Homebrew formulae & casks on macOS/Linuxbrew."""
        if not shutil.which("brew"):
            return []
        entries: list[PackageEntry] = []
        for extra_flag, kind in (([], "formula"), (["--cask"], "cask")):
            if cancel is not None and cancel.is_set():
                return entries
            rc, out = _run_cmd_cancellable(["brew", "list", "--versions", *extra_flag], timeout=10, cancel=cancel)
            if rc != 0:
                continue
            for line in out.splitlines():
                cols = line.split()
                if cols:
                    entries.append(
                        PackageEntry(
                            name=cols[0],
                            version=cols[1] if len(cols) > 1 else "",
                            source="brew",
                            size_kb=0,
                            section=kind,
                            summary=f"Homebrew {kind}",
                        )
                    )
        return entries

    @staticmethod
    def _scan_macos_app_dir(app_root: Path, seen: set[str]) -> list[PackageEntry]:
        entries: list[PackageEntry] = []
        if not app_root.is_dir():
            return entries
        try:
            items = sorted(app_root.iterdir())
        except OSError as exc:
            logger.debug("Scanning macOS apps in %s failed: %s", app_root, exc)
            return entries
        for p in items:
            if p.suffix != ".app" or not p.is_dir() or p.stem.lower() in seen:
                continue
            seen.add(p.stem.lower())
            ver, bid = _read_macos_plist(p / "Contents" / "Info.plist")
            entries.append(
                PackageEntry(
                    name=p.stem[:48],
                    version=ver[:24],
                    source="app",
                    size_kb=0,
                    section="macos",
                    summary=bid[:80],
                )
            )
        return entries

    @classmethod
    def _collect_macos_apps(cls) -> list[PackageEntry]:
        """Zero-subprocess scan of /Applications and ~/Applications .app bundles on macOS."""
        if not IS_MACOS:
            return []
        entries: list[PackageEntry] = []
        seen: set[str] = set()
        for app_root in (Path("/Applications"), Path.home() / "Applications"):
            entries.extend(cls._scan_macos_app_dir(app_root, seen))
        return entries

    @classmethod
    def _collect_win_inventory(cls, cancel: threading.Event | None) -> PackageInventory:
        def _cancelled() -> bool:
            return cancel is not None and cancel.is_set()

        win_entries = cls._collect_windows_apps()
        scoop_entries = [] if _cancelled() else cls._collect_scoop()
        pip_entries = [] if _cancelled() else cls._collect_pip()
        cargo_entries = [] if _cancelled() else cls._collect_cargo()
        all_entries = sorted(
            win_entries + scoop_entries + pip_entries + cargo_entries,
            key=lambda e: (-e.size_kb, e.name.lower()),
        )
        return PackageInventory(
            entries=all_entries,
            counts={
                "win": len(win_entries),
                "scoop": len(scoop_entries),
                "pip": len(pip_entries),
                "cargo": len(cargo_entries),
            },
            total_size_kb={
                "win": sum(e.size_kb for e in win_entries),
                "scoop": 0,
                "pip": 0,
                "cargo": sum(e.size_kb for e in cargo_entries),
            },
        )

    @classmethod
    def _collect_macos_inventory(cls, cancel: threading.Event | None) -> PackageInventory:
        def _cancelled() -> bool:
            return cancel is not None and cancel.is_set()

        brew_entries = cls._collect_homebrew(cancel=cancel)
        app_entries = [] if _cancelled() else cls._collect_macos_apps()
        pip_entries = [] if _cancelled() else cls._collect_pip()
        cargo_entries = [] if _cancelled() else cls._collect_cargo()
        all_entries = sorted(
            brew_entries + app_entries + pip_entries + cargo_entries,
            key=lambda e: (-e.size_kb, e.name.lower()),
        )
        return PackageInventory(
            entries=all_entries,
            counts={
                "brew": len(brew_entries),
                "app": len(app_entries),
                "pip": len(pip_entries),
                "cargo": len(cargo_entries),
            },
            total_size_kb={
                "brew": 0,
                "app": 0,
                "pip": 0,
                "cargo": sum(e.size_kb for e in cargo_entries),
            },
        )

    @classmethod
    def _collect_linux_inventory(cls, cancel: threading.Event | None) -> PackageInventory:
        def _cancelled() -> bool:
            return cancel is not None and cancel.is_set()

        apt_entries, _ = cls._collect_apt(cancel=cancel)
        snap_entries = [] if _cancelled() else cls._collect_snap(cancel=cancel)
        flatpak_entries = [] if _cancelled() else cls._collect_flatpak(cancel=cancel)
        rpm_entries = [] if (_cancelled() or apt_entries) else cls._collect_rpm(cancel=cancel)
        pacman_entries = [] if (_cancelled() or apt_entries) else cls._collect_pacman(cancel=cancel)
        pip_entries = [] if _cancelled() else cls._collect_pip()
        cargo_entries = [] if _cancelled() else cls._collect_cargo()

        all_entries = sorted(
            apt_entries + snap_entries + flatpak_entries + rpm_entries + pacman_entries + pip_entries + cargo_entries,
            key=lambda e: (-e.size_kb, e.name.lower()),
        )
        apt_manual = [e for e in apt_entries if e.source == "apt-manual"]
        return PackageInventory(
            entries=all_entries,
            counts={
                "apt-manual": len(apt_manual),
                "apt-all": len(apt_entries),
                "snap": len(snap_entries),
                "flatpak": len(flatpak_entries),
                "rpm": len(rpm_entries),
                "pacman": len(pacman_entries),
                "pip": len(pip_entries),
                "cargo": len(cargo_entries),
            },
            total_size_kb={
                "apt-manual": sum(e.size_kb for e in apt_manual),
                "apt-all": sum(e.size_kb for e in apt_entries),
                "snap": 0,
                "flatpak": sum(e.size_kb for e in flatpak_entries),
                "rpm": sum(e.size_kb for e in rpm_entries),
                "pacman": 0,
                "pip": 0,
                "cargo": sum(e.size_kb for e in cargo_entries),
            },
        )

    @classmethod
    def collect_all(cls, cancel: threading.Event | None = None) -> PackageInventory:
        if cancel is not None and cancel.is_set():
            return PackageInventory()
        if IS_WINDOWS:
            return cls._collect_win_inventory(cancel)
        if IS_MACOS:
            return cls._collect_macos_inventory(cancel)
        return cls._collect_linux_inventory(cancel)
