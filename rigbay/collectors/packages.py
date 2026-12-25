"""Async installed-package inventory across Linux (APT/Snap/Flatpak/RPM/Pacman), Windows (WinReg/Scoop), macOS (Homebrew/Apps), Pip, and Cargo."""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib.metadata as importlib_metadata
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import threading
import time

from ..platform_os import NO_WINDOW_FLAGS
from .dcc import _is_link_or_reparse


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
        if num_s.rfind(",") > num_s.rfind("."):
            # European thousands dot + decimal comma (e.g. "1.234,5")
            num_s = num_s.replace(".", "").replace(",", ".")
        else:
            # US thousands separator + decimal dot (e.g. "1,234.5")
            num_s = num_s.replace(",", "")
    elif "," in num_s:
        parts = num_s.split(",")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            # Thousands separators (e.g. "1,234" or "1,234,567")
            num_s = num_s.replace(",", "")
        else:
            # European decimal comma (e.g. "412,5")
            num_s = num_s.replace(",", ".")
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
    except OSError:
        pass
    try:
        proc.wait(timeout=0.2)
        return
    except (subprocess.TimeoutExpired, OSError):
        pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=0.2)
        except (subprocess.TimeoutExpired, OSError):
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
        while True:
            if cancel is not None and cancel.is_set():
                _reap_proc(proc)
                return -1, ""
            rem = deadline - time.monotonic()
            if rem <= 0:
                _reap_proc(proc)
                return -1, ""
            try:
                out, _ = proc.communicate(timeout=min(0.08, rem))
                return int(proc.returncode or 0), out or ""
            except subprocess.TimeoutExpired:
                continue
    except (OSError, ValueError):
        return -1, ""
    finally:
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        _reap_proc(proc)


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
            if len(parts) < 7:
                continue
            status, name, arch, version, size_s, section, summary = parts[:7]
            if not status.startswith("ii"):
                continue
            try:
                size_kb = int(size_s) if size_s.strip().isdigit() else 0
            except ValueError:
                size_kb = 0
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
            name = parts[0].strip()
            app_id = parts[1].strip()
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
        except Exception:
            return entries

        for dist in dists:
            meta = dist.metadata
            name = (meta.get("Name") or "").strip()
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            version = (dist.version or "").strip()
            summary = (meta.get("Summary") or "").strip()
            entries.append(
                PackageEntry(
                    name=name,
                    version=version,
                    source="pip",
                    size_kb=0,
                    section="python",
                    summary=summary[:120],
                )
            )
        return entries

    @staticmethod
    def _collect_cargo() -> list[PackageEntry]:
        entries: list[PackageEntry] = []
        crates_json = Path.home() / ".cargo" / ".crates2.json"
        if crates_json.exists():
            try:
                data = json.loads(crates_json.read_text(encoding="utf-8"))
                installs = data.get("installs") or {}
                cargo_bin = Path.home() / ".cargo" / "bin"
                for spec, info in installs.items():
                    parts = spec.split()
                    name = parts[0]
                    ver = parts[1] if len(parts) > 1 else ""
                    bins = info.get("bins") or []
                    size_b = 0
                    for b in bins:
                        bp = cargo_bin / b
                        try:
                            size_b += bp.stat().st_size
                        except OSError:
                            pass
                    entries.append(
                        PackageEntry(
                            name=name,
                            version=ver,
                            source="cargo",
                            size_kb=size_b // 1024,
                            section="rust",
                            summary=", ".join(bins),
                        )
                    )
                return entries
            except Exception:
                pass

        # Fallback: inspect ~/.cargo/bin executables directly
        cargo_bin = Path.home() / ".cargo" / "bin"
        if cargo_bin.exists():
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
            except OSError:
                pass
        return entries

    @staticmethod
    def _collect_snap(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect installed Snap packages (Ubuntu 24.04 / 26.04 LTS)."""
        entries: list[PackageEntry] = []
        if not shutil.which("snap"):
            return entries
        rc, out = _run_cmd_cancellable(["snap", "list"], timeout=6, cancel=cancel)
        if rc != 0:
            return entries
        for line in out.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 4:
                continue
            name, ver, tracking = cols[0], cols[1], cols[3]
            pub = cols[4] if len(cols) > 4 else ""
            entries.append(
                PackageEntry(
                    name=name,
                    version=ver,
                    source="snap",
                    size_kb=0,
                    section=tracking,
                    summary=f"snap · {pub}".strip(" ·"),
                )
            )
        return entries

    @staticmethod
    def _collect_rpm(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect installed RPM packages (Fedora KDE / openSUSE)."""
        entries: list[PackageEntry] = []
        if not shutil.which("rpm"):
            return entries
        rc, out = _run_cmd_cancellable(
            ["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\t%{SIZE}\t%{GROUP}\t%{SUMMARY}\n"],
            timeout=10,
            cancel=cancel,
        )
        if rc != 0:
            return entries
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 5:
                continue
            name, ver, sz_s, grp, summary = parts[:5]
            size_kb = (int(sz_s) // 1024) if sz_s.isdigit() else 0
            entries.append(
                PackageEntry(
                    name=name,
                    version=ver,
                    source="rpm",
                    size_kb=size_kb,
                    section=grp,
                    summary=summary[:120],
                )
            )
        return entries

    @staticmethod
    def _collect_pacman(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect explicitly installed Pacman packages (Arch / CachyOS / SteamOS)."""
        entries: list[PackageEntry] = []
        if not shutil.which("pacman"):
            return entries
        rc, out = _run_cmd_cancellable(["pacman", "-Qe"], timeout=8, cancel=cancel)
        if rc != 0:
            return entries
        for line in out.splitlines():
            cols = line.split()
            if len(cols) >= 2:
                entries.append(
                    PackageEntry(
                        name=cols[0],
                        version=cols[1],
                        source="pacman",
                        size_kb=0,
                        section="pacman",
                        summary="Explicitly installed",
                    )
                )
        return entries

    @staticmethod
    def _collect_windows_apps() -> list[PackageEntry]:
        """Zero-subprocess Windows installed apps scan via HKLM & HKCU Uninstall registry."""
        if sys.platform != "win32":
            return []
        entries: list[PackageEntry] = []
        seen: set[str] = set()
        try:
            import winreg  # type: ignore[import-not-found]
        except ImportError:
            return entries

        hives = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for hive, subkey in hives:
            try:
                root = winreg.OpenKey(hive, subkey)
            except OSError:
                continue
            with root:
                count = winreg.QueryInfoKey(root)[0]
                for i in range(count):
                    try:
                        cname = winreg.EnumKey(root, i)
                        with winreg.OpenKey(root, cname) as appk:
                            try:
                                disp, _ = winreg.QueryValueEx(appk, "DisplayName")
                            except OSError:
                                continue
                            name = str(disp).strip()
                            if not name:
                                continue
                            key = name.lower()
                            if key in seen:
                                continue
                            seen.add(key)
                            ver = ""
                            pub = ""
                            size_kb = 0
                            try:
                                v, _ = winreg.QueryValueEx(appk, "DisplayVersion")
                                ver = str(v).strip()
                            except OSError:
                                pass
                            try:
                                p, _ = winreg.QueryValueEx(appk, "Publisher")
                                pub = str(p).strip()
                            except OSError:
                                pass
                            try:
                                sz, _ = winreg.QueryValueEx(appk, "EstimatedSize")
                                if isinstance(sz, int) and sz > 0:
                                    size_kb = sz
                            except OSError:
                                pass
                            entries.append(
                                PackageEntry(
                                    name=name[:48],
                                    version=ver[:24],
                                    source="win",
                                    size_kb=size_kb,
                                    section="windows",
                                    summary=pub[:80],
                                )
                            )
                    except OSError:
                        continue
        return entries

    @staticmethod
    def _collect_scoop() -> list[PackageEntry]:
        """Zero-subprocess Windows Scoop package scan (~/scoop/apps)."""
        entries: list[PackageEntry] = []
        scoop_dir = Path.home() / "scoop" / "apps"
        if not scoop_dir.is_dir():
            return entries
        try:
            for app_dir in sorted(scoop_dir.iterdir()):
                if not app_dir.is_dir() or app_dir.name == "scoop":
                    continue
                cur = app_dir / "current"
                ver = ""
                if cur.is_symlink() or _is_link_or_reparse(cur):
                    ver = os.path.basename(os.path.realpath(cur))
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
        except OSError:
            pass
        return entries

    @staticmethod
    def _collect_homebrew(cancel: threading.Event | None = None) -> list[PackageEntry]:
        """Collect Homebrew formulae & casks on macOS/Linuxbrew."""
        entries: list[PackageEntry] = []
        if not shutil.which("brew"):
            return entries
        for extra_flag, kind in (([], "formula"), (["--cask"], "cask")):
            if cancel is not None and cancel.is_set():
                return entries
            rc, out = _run_cmd_cancellable(
                ["brew", "list", "--versions", *extra_flag],
                timeout=10,
                cancel=cancel,
            )
            if rc != 0:
                continue
            for line in out.splitlines():
                cols = line.split()
                if len(cols) >= 1:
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
    def _collect_macos_apps() -> list[PackageEntry]:
        """Zero-subprocess scan of /Applications and ~/Applications .app bundles on macOS."""
        if sys.platform != "darwin":
            return []
        entries: list[PackageEntry] = []
        seen: set[str] = set()
        for app_root in (Path("/Applications"), Path.home() / "Applications"):
            if not app_root.is_dir():
                continue
            try:
                for p in sorted(app_root.iterdir()):
                    if p.suffix != ".app" or not p.is_dir():
                        continue
                    name = p.stem
                    key = name.lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    ver = ""
                    bid = ""
                    info_plist = p / "Contents" / "Info.plist"
                    if info_plist.is_file():
                        try:
                            with info_plist.open("rb") as fh:
                                meta = plistlib.load(fh)
                            ver = str(meta.get("CFBundleShortVersionString") or meta.get("CFBundleVersion") or "")
                            bid = str(meta.get("CFBundleIdentifier") or "")
                        except Exception:
                            pass
                    entries.append(
                        PackageEntry(
                            name=name[:48],
                            version=ver[:24],
                            source="app",
                            size_kb=0,
                            section="macos",
                            summary=bid[:80],
                        )
                    )
            except OSError:
                continue
        return entries

    @classmethod
    def collect_all(cls, cancel: threading.Event | None = None) -> PackageInventory:
        def _cancelled() -> bool:
            return cancel is not None and cancel.is_set()

        if _cancelled():
            return PackageInventory()

        if sys.platform == "win32":
            win_entries = cls._collect_windows_apps()
            scoop_entries = [] if _cancelled() else cls._collect_scoop()
            pip_entries = [] if _cancelled() else cls._collect_pip()
            cargo_entries = [] if _cancelled() else cls._collect_cargo()
            all_entries = win_entries + scoop_entries + pip_entries + cargo_entries
            all_entries.sort(key=lambda e: (-e.size_kb, e.name.lower()))
            counts = {
                "win": len(win_entries),
                "scoop": len(scoop_entries),
                "pip": len(pip_entries),
                "cargo": len(cargo_entries),
            }
            sizes = {
                "win": sum(e.size_kb for e in win_entries),
                "scoop": 0,
                "pip": 0,
                "cargo": sum(e.size_kb for e in cargo_entries),
            }
            return PackageInventory(entries=all_entries, counts=counts, total_size_kb=sizes)

        if sys.platform == "darwin":
            brew_entries = cls._collect_homebrew(cancel=cancel)
            app_entries = [] if _cancelled() else cls._collect_macos_apps()
            pip_entries = [] if _cancelled() else cls._collect_pip()
            cargo_entries = [] if _cancelled() else cls._collect_cargo()
            all_entries = brew_entries + app_entries + pip_entries + cargo_entries
            all_entries.sort(key=lambda e: (-e.size_kb, e.name.lower()))
            counts = {
                "brew": len(brew_entries),
                "app": len(app_entries),
                "pip": len(pip_entries),
                "cargo": len(cargo_entries),
            }
            sizes = {
                "brew": 0,
                "app": 0,
                "pip": 0,
                "cargo": sum(e.size_kb for e in cargo_entries),
            }
            return PackageInventory(entries=all_entries, counts=counts, total_size_kb=sizes)

        # Linux paths (with cooperative cancellation between managers)
        apt_entries, _ = cls._collect_apt(cancel=cancel)
        snap_entries = [] if _cancelled() else cls._collect_snap(cancel=cancel)
        flatpak_entries = [] if _cancelled() else cls._collect_flatpak(cancel=cancel)
        rpm_entries = [] if (_cancelled() or apt_entries) else cls._collect_rpm(cancel=cancel)
        pacman_entries = [] if (_cancelled() or apt_entries) else cls._collect_pacman(cancel=cancel)
        pip_entries = [] if _cancelled() else cls._collect_pip()
        cargo_entries = [] if _cancelled() else cls._collect_cargo()

        all_entries = (
            apt_entries
            + snap_entries
            + flatpak_entries
            + rpm_entries
            + pacman_entries
            + pip_entries
            + cargo_entries
        )
        all_entries.sort(key=lambda e: (-e.size_kb, e.name.lower()))

        counts: dict[str, int] = {
            "apt-manual": 0,
            "apt-all": 0,
            "snap": len(snap_entries),
            "flatpak": len(flatpak_entries),
            "rpm": len(rpm_entries),
            "pacman": len(pacman_entries),
            "pip": len(pip_entries),
            "cargo": len(cargo_entries),
        }
        sizes: dict[str, int] = {
            "apt-manual": 0,
            "apt-all": 0,
            "snap": 0,
            "flatpak": 0,
            "rpm": 0,
            "pacman": 0,
            "pip": 0,
            "cargo": 0,
        }
        for e in apt_entries:
            counts["apt-all"] += 1
            sizes["apt-all"] += e.size_kb
            if e.source == "apt-manual":
                counts["apt-manual"] += 1
                sizes["apt-manual"] += e.size_kb
        for e in flatpak_entries:
            sizes["flatpak"] += e.size_kb
        for e in rpm_entries:
            sizes["rpm"] += e.size_kb
        for e in cargo_entries:
            sizes["cargo"] += e.size_kb

        return PackageInventory(entries=all_entries, counts=counts, total_size_kb=sizes)
