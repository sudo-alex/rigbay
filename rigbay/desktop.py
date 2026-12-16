"""User desktop launcher, SVG icon, and autostart integration for pip/pipx/uv installs."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys


def _xdg_data_home() -> Path:
    val = os.environ.get("XDG_DATA_HOME", "").strip()
    return Path(val) if val else (Path.home() / ".local" / "share")


def _xdg_config_home() -> Path:
    val = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(val) if val else (Path.home() / ".config")


def _quote_desktop_arg(arg: str) -> str:
    """Quote a path for FreeDesktop Exec= if it contains spaces or reserved chars."""
    if not any(ch in arg for ch in ' \t\n"\'\\$`<>~|&;()*?#'):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    return f'"{escaped}"'


def _resolve_exec_cmd() -> str:
    found = shutil.which("rigbay")
    if found:
        return _quote_desktop_arg(found)
    return f"{_quote_desktop_arg(sys.executable)} -m rigbay"


def _desktop_entry_text(exec_cmd: str) -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Rigbay\n"
        "GenericName=System Telemetry HUD\n"
        "Comment=Conky-light, multi-design Linux workstation HUD for GPUs, LLMs, VFX/DCCs & CPU cores\n"
        f"Exec={exec_cmd}\n"
        "Icon=rigbay\n"
        "Terminal=false\n"
        "Categories=System;Monitor;Utility;\n"
        "StartupNotify=false\n"
        "StartupWMClass=rigbay\n"
    )


def bundled_icon_path() -> Path:
    return Path(__file__).resolve().parent / "assets" / "rigbay.svg"


def install_desktop_integration(autostart: bool = False) -> list[Path]:
    """Install user .desktop menu entry, scalable SVG icon, and optional autostart entry."""
    written: list[Path] = []
    data_home = _xdg_data_home()
    apps_dir = data_home / "applications"
    icon_dir = data_home / "icons" / "hicolor" / "scalable" / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)
    icon_dir.mkdir(parents=True, exist_ok=True)

    icon_src = bundled_icon_path()
    icon_dst = icon_dir / "rigbay.svg"
    if icon_src.exists():
        shutil.copy2(icon_src, icon_dst)
        written.append(icon_dst)

    entry = _desktop_entry_text(_resolve_exec_cmd())
    app_desktop = apps_dir / "rigbay.desktop"
    app_desktop.write_text(entry, encoding="utf-8")
    written.append(app_desktop)

    if autostart:
        auto_dir = _xdg_config_home() / "autostart"
        auto_dir.mkdir(parents=True, exist_ok=True)
        auto_desktop = auto_dir / "rigbay.desktop"
        auto_desktop.write_text(entry, encoding="utf-8")
        written.append(auto_desktop)

    if shutil.which("update-desktop-database"):
        try:
            subprocess.run(
                ["update-desktop-database", str(apps_dir)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass

    return written


def uninstall_desktop_integration() -> list[Path]:
    """Remove user .desktop launcher, icon, and autostart entry."""
    data_home = _xdg_data_home()
    candidates = [
        data_home / "applications" / "rigbay.desktop",
        data_home / "icons" / "hicolor" / "scalable" / "apps" / "rigbay.svg",
        _xdg_config_home() / "autostart" / "rigbay.desktop",
    ]
    removed: list[Path] = []
    for p in candidates:
        if p.exists():
            try:
                p.unlink()
                removed.append(p)
            except OSError:
                pass
    return removed
