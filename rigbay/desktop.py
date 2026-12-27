"""Cross-platform user desktop launcher, icon, and autostart integration (Linux, Windows, macOS)."""

from __future__ import annotations

import argparse
import logging
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__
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


def _in_virtualenv() -> bool:
    """Return True when the running Python interpreter belongs to a virtualenv/pipx/uv venv."""
    return sys.prefix != sys.base_prefix or hasattr(sys, "real_prefix")


def _resolve_posix_exec_argv() -> list[str]:
    """Resolve the active venv/install rigbay launcher without dereferencing venv Python symlinks."""
    sibling = Path(sys.executable).parent / "rigbay"
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return [str(sibling)]
    if not _in_virtualenv():
        found = shutil.which("rigbay")
        if found:
            return [found]
    return [sys.executable, "-m", "rigbay"]


def _resolve_exec_cmd() -> str:
    return " ".join(_quote_desktop_arg(arg) for arg in _resolve_posix_exec_argv())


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
    """Return (executable, arguments) for windowless launch on Windows, preferring active venv."""
    if getattr(sys, "frozen", False):
        return sys.executable, ""
    py = Path(sys.executable)
    scripts_dir = py.parent
    for name in ("rigbayw.exe", "rigbayw", "rigbay.exe", "rigbay"):
        cand = scripts_dir / name
        if cand.is_file():
            return str(cand), ""
    if not _in_virtualenv():
        for name in ("rigbayw", "rigbayw.exe", "rigbay", "rigbay.exe"):
            found = shutil.which(name)
            if found:
                return found, ""
    pyw = py.with_name("pythonw.exe")
    return str(pyw if pyw.exists() else py), "-m rigbay"


def describe_desktop_launcher() -> str:
    """Return a human-readable string showing the exact executable wired by --install-desktop."""
    if IS_WINDOWS:
        exe, args = _resolve_windows_launch()
        return f"{exe} {args}".strip()
    return " ".join(_resolve_posix_exec_argv())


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
        "$sc.WorkingDirectory = $env:RIGBAY_WORKDIR; "
        "$sc.Description = 'Rigbay Workstation HUD'; "
        "$sc.Save()"
    )
    ps_env = os.environ.copy()
    ps_env["RIGBAY_LNK"] = str(lnk_path)
    ps_env["RIGBAY_EXE"] = exe
    ps_env["RIGBAY_ARGS"] = args
    ps_env["RIGBAY_WORKDIR"] = str(Path.home())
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


_MACOS_LSREGISTER = Path(
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
)
_MACOS_ICONSET_SIZES: tuple[tuple[str, int], ...] = (
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
)


def _resolve_macos_exec_argv() -> list[str]:
    return _resolve_posix_exec_argv()


def _build_macos_icns(icon_svg: Path, dst_icns: Path) -> bool:
    """Render bundled SVG into a native macOS .icns bundle icon using built-in macOS tools."""
    if not icon_svg.is_file():
        return False
    qlm, sips, iconutil = shutil.which("qlmanage"), shutil.which("sips"), shutil.which("iconutil")
    if not (qlm and sips and iconutil):
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="rigbay-icns-") as td:
            td_path = Path(td)
            subprocess.run(
                [qlm, "-t", "-s", "512", "-o", str(td_path), str(icon_svg)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            png_src = td_path / f"{icon_svg.name}.png"
            if not png_src.is_file():
                return False
            iconset = td_path / "rigbay.iconset"
            iconset.mkdir()
            for fname, size in _MACOS_ICONSET_SIZES:
                subprocess.run(
                    [sips, "-z", str(size), str(size), str(png_src), "--out", str(iconset / fname)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            rc = subprocess.run(
                [iconutil, "-c", "icns", str(iconset), "-o", str(dst_icns)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            return rc.returncode == 0 and dst_icns.is_file()
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("macOS .icns generation failed: %s", exc)
        return False


def _register_macos_app(app_dir: Path) -> None:
    if not _MACOS_LSREGISTER.is_file():
        return
    try:
        subprocess.run(
            [str(_MACOS_LSREGISTER), "-f", str(app_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("macOS lsregister failed: %s", exc)


def _install_macos(autostart: bool = False) -> list[Path]:
    written: list[Path] = []
    app_dir = Path.home() / "Applications" / "Rigbay.app"
    contents_dir = app_dir / "Contents"
    macos_dir = contents_dir / "MacOS"
    res_dir = contents_dir / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    exec_cmd = " ".join(shlex.quote(arg) for arg in _resolve_macos_exec_argv())
    launcher = macos_dir / "Rigbay"
    launcher.write_text(
        "#!/bin/sh\n"
        'export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"\n'
        f'exec {exec_cmd} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)

    icns_path = res_dir / "rigbay.icns"
    has_icon = _build_macos_icns(bundled_icon_path(), icns_path)
    info_plist: dict[str, object] = {
        "CFBundleName": "Rigbay",
        "CFBundleDisplayName": "Rigbay",
        "CFBundleIdentifier": "com.rigbay.hud",
        "CFBundleVersion": __version__,
        "CFBundleShortVersionString": __version__,
        "CFBundleExecutable": "Rigbay",
        "CFBundlePackageType": "APPL",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
    }
    if has_icon:
        info_plist["CFBundleIconFile"] = "rigbay.icns"
    with (contents_dir / "Info.plist").open("wb") as fh:
        plistlib.dump(info_plist, fh)
    _register_macos_app(app_dir)
    written.append(app_dir)

    if autostart:
        agents_dir = Path.home() / "Library" / "LaunchAgents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        plist_path = agents_dir / "com.rigbay.hud.plist"
        payload = {
            "Label": "com.rigbay.hud",
            "ProgramArguments": [str(launcher)],
            "RunAtLoad": True,
            "KeepAlive": False,
            "ProcessType": "Interactive",
        }
        with plist_path.open("wb") as fh:
            plistlib.dump(payload, fh)
        written.append(plist_path)
    return written


def _uninstall_macos() -> list[Path]:
    removed: list[Path] = []
    app_dir = Path.home() / "Applications" / "Rigbay.app"
    if app_dir.exists():
        try:
            shutil.rmtree(app_dir)
            removed.append(app_dir)
        except OSError as exc:
            logger.debug("Failed removing %s: %s", app_dir, exc)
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
