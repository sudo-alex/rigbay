"""Cross-platform user desktop launcher, icon, and autostart integration (Linux, Windows, macOS)."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

from .platform_os import IS_MACOS, IS_WINDOWS, NO_WINDOW_FLAGS, xdg_config_home, xdg_data_home

logger = logging.getLogger(__name__)


def _quote_desktop_arg(arg: str) -> str:
    """Two-pass FreeDesktop Exec= escaping: (1) quote/escape arg, (2) escape % -> %%."""
    needs_quote = any(ch in arg for ch in ' \t\n"\'\\$`<>~|&;()*?#')
    if needs_quote:
        escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
        quoted = f'"{escaped}"'
    else:
        quoted = arg
    return quoted.replace("%", "%%")


def _resolve_exec_cmd() -> str:
    found = shutil.which("rigbay")
    if found:
        return _quote_desktop_arg(found)
    return f"{_quote_desktop_arg(sys.executable)} -m rigbay"


def generate_desktop_entry(
    exec_cmd: str,
    *,
    generic_name: str = "System Telemetry HUD",
    comment: str = "Conky-light, multi-design workstation HUD for GPUs, LLMs, VFX/DCCs & CPU cores",
    keywords: str = "monitor;gpu;nvidia;amd;conky;hud;temps;iops;llm;dcc;htop;wayland;",
) -> str:
    """Build canonical FreeDesktop .desktop entry content."""
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Rigbay\n"
        f"GenericName={generic_name}\n"
        f"Comment={comment}\n"
        f"Exec={exec_cmd}\n"
        "Icon=rigbay\n"
        "Terminal=false\n"
        "Categories=System;Monitor;Utility;\n"
        f"Keywords={keywords}\n"
        "StartupNotify=false\n"
        "StartupWMClass=rigbay\n"
    )


_desktop_entry_text = generate_desktop_entry


def bundled_icon_path() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "rigbay" / "assets" / "rigbay.svg"
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent / "assets" / "rigbay.svg"


def _resolve_windows_launch() -> tuple[str, str]:
    """Return (executable, arguments) for windowless launch on Windows."""
    if getattr(sys, "frozen", False):
        return sys.executable, ""
    for name in ("rigbayw", "rigbayw.exe", "rigbay", "rigbay.exe"):
        found = shutil.which(name)
        if found:
            return found, ""
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    return str(pyw if pyw.exists() else py), "-m rigbay"


def _install_windows(autostart: bool = False) -> list[Path]:
    written: list[Path] = []
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    programs_dir = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    programs_dir.mkdir(parents=True, exist_ok=True)
    lnk_path = programs_dir / "Rigbay.lnk"

    exe, args = _resolve_windows_launch()
    # Pass paths via environment variables instead of interpolating into PowerShell code
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:RIGBAY_LNK); "
        "$sc.TargetPath = $env:RIGBAY_EXE; "
        "$sc.Arguments = $env:RIGBAY_ARGS; "
        "$sc.Description = 'Rigbay Workstation HUD'; "
        "$sc.Save()"
    )
    ps_env = os.environ.copy()
    ps_env["RIGBAY_LNK"] = str(lnk_path)
    ps_env["RIGBAY_EXE"] = exe
    ps_env["RIGBAY_ARGS"] = args
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            env=ps_env,
            capture_output=True,
            timeout=8,
            check=False,
            creationflags=NO_WINDOW_FLAGS,
        )
        if proc.returncode == 0 and lnk_path.exists():
            written.append(lnk_path)
    except (OSError, subprocess.TimeoutExpired):
        pass

    if autostart and sys.platform == "win32":
        try:
            import winreg

            run_val = f'"{exe}" {args}'.strip() if args else f'"{exe}"'
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(key, "Rigbay", 0, winreg.REG_SZ, run_val)
            written.append(Path(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run\Rigbay"))
        except (OSError, ImportError, ValueError) as exc:
            logger.debug("Windows autostart registry write failed: %s", exc)
    return written


def _uninstall_windows() -> list[Path]:
    removed: list[Path] = []
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    lnk_path = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Rigbay.lnk"
    if lnk_path.exists():
        try:
            lnk_path.unlink()
            removed.append(lnk_path)
        except OSError as exc:
            logger.debug("Failed removing %s: %s", lnk_path, exc)
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.DeleteValue(key, "Rigbay")
            removed.append(Path(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run\Rigbay"))
        except (OSError, ImportError, ValueError) as exc:
            logger.debug("Windows autostart registry cleanup skipped: %s", exc)
    return removed


def _install_macos(autostart: bool = False) -> list[Path]:
    written: list[Path] = []
    agents_dir = Path.home() / "Library" / "LaunchAgents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    plist_path = agents_dir / "com.rigbay.hud.plist"
    found = shutil.which("rigbay")
    prog_args = [found] if found else [sys.executable, "-m", "rigbay"]
    payload = {
        "Label": "com.rigbay.hud",
        "ProgramArguments": prog_args,
        "RunAtLoad": bool(autostart),
        "KeepAlive": False,
        "ProcessType": "Interactive",
    }
    with plist_path.open("wb") as fh:
        plistlib.dump(payload, fh)
    written.append(plist_path)
    return written


def _uninstall_macos() -> list[Path]:
    removed: list[Path] = []
    plist_path = Path.home() / "Library" / "LaunchAgents" / "com.rigbay.hud.plist"
    if plist_path.exists():
        try:
            plist_path.unlink()
            removed.append(plist_path)
        except OSError as exc:
            logger.debug("Failed removing %s: %s", plist_path, exc)
    return removed


def _update_desktop_database(apps_dir: Path) -> None:
    if not shutil.which("update-desktop-database") or not apps_dir.is_dir():
        return
    try:
        subprocess.run(
            ["update-desktop-database", str(apps_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("update-desktop-database failed: %s", exc)


def install_desktop_integration(autostart: bool = False) -> list[Path]:
    """Install OS-native user app launcher/shortcut and optional login autostart."""
    if IS_WINDOWS:
        return _install_windows(autostart=autostart)
    if IS_MACOS:
        return _install_macos(autostart=autostart)

    written: list[Path] = []
    data_home = xdg_data_home()
    apps_dir = data_home / "applications"
    icon_dir = data_home / "icons" / "hicolor" / "scalable" / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)
    icon_dir.mkdir(parents=True, exist_ok=True)

    icon_src = bundled_icon_path()
    icon_dst = icon_dir / "rigbay.svg"
    if icon_src.exists():
        shutil.copy2(icon_src, icon_dst)
        written.append(icon_dst)

    entry = generate_desktop_entry(_resolve_exec_cmd())
    app_desktop = apps_dir / "rigbay.desktop"
    app_desktop.write_text(entry, encoding="utf-8")
    written.append(app_desktop)

    if autostart:
        auto_dir = xdg_config_home() / "autostart"
        auto_dir.mkdir(parents=True, exist_ok=True)
        auto_desktop = auto_dir / "rigbay.desktop"
        auto_desktop.write_text(entry, encoding="utf-8")
        written.append(auto_desktop)

    _update_desktop_database(apps_dir)
    return written


def uninstall_desktop_integration() -> list[Path]:
    """Remove OS-native user app launcher/shortcut and autostart entry."""
    if IS_WINDOWS:
        return _uninstall_windows()
    if IS_MACOS:
        return _uninstall_macos()

    data_home = xdg_data_home()
    apps_dir = data_home / "applications"
    candidates = [
        apps_dir / "rigbay.desktop",
        data_home / "icons" / "hicolor" / "scalable" / "apps" / "rigbay.svg",
        xdg_config_home() / "autostart" / "rigbay.desktop",
    ]
    removed: list[Path] = []
    for p in candidates:
        if p.exists():
            try:
                p.unlink()
                removed.append(p)
            except OSError as exc:
                logger.debug("Failed removing %s: %s", p, exc)
    if removed:
        _update_desktop_database(apps_dir)
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rigbay.desktop", description="Rigbay desktop entry helper.")
    parser.add_argument("--print-desktop", metavar="EXEC", required=True, help="Print .desktop file for executable")
    args = parser.parse_args(argv)
    sys.stdout.write(generate_desktop_entry(_quote_desktop_arg(args.print_desktop)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
