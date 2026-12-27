"""CLI entrypoint for Rigbay."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import signal
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from . import __version__
from .config import RigbayConfig, config_dir
from .desktop import (
    bundled_icon_path,
    describe_desktop_launcher,
    install_desktop_integration,
    uninstall_desktop_integration,
)
from .platform_os import IS_WINDOWS, current_user_tag, xdg_data_home
from .theme import DESIGN_ORDER, PALETTE_ORDER, THEME_ALIASES

logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    valid_palettes = ["auto"] + list(PALETTE_ORDER) + list(THEME_ALIASES.keys())
    p = argparse.ArgumentParser(
        prog="rigbay",
        description="Conky-light, auto-generated multi-design workstation HUD (Linux, Windows, macOS).",
    )
    p.add_argument("--version", action="version", version=f"rigbay {__version__}")
    p.add_argument("--profile", help="Apply a composite profile (e.g. 'LLM OPS', 'GAMING HUD', 'NERV TACTICAL', 'MINIMAL BAR')")
    p.add_argument("--design", choices=DESIGN_ORDER, help="UI Design architecture (8 styles: romulus, fallout, nerv, lcars, braun, dotmatrix, eink, cyberdeck)")
    p.add_argument("--palette", "--theme", dest="palette", choices=valid_palettes, help="Color palette override")
    p.add_argument("--accent", help="Override primary accent hex color (e.g. '#52ffa8')")
    p.add_argument("--view", help="Start with a named view preset (ALL, LLM, DCC, GAME, MINI, AUDIT, or custom)")
    p.add_argument("--bar", action="store_true", help="Launch directly in slim 42px horizontal Edge Dock Bar mode")
    p.add_argument("--cpu-view", choices=["htop", "heat", "eq"], help="CPU per-core view mode (htop, heat, eq)")
    p.add_argument("--peaks", action="store_true", help="Show the Session Benchmark Peak-Hold strip on launch")
    p.add_argument("--dock-edge", choices=["top", "bottom"], help="Edge Dock Bar snap edge (top or bottom)")
    p.add_argument("--mode", choices=["top", "float", "desktop"], help="Window position mode")
    p.add_argument("--opacity", type=float, help="Transparency level (0.25..1.0; 1.0 = solid)")
    p.add_argument(
        "--opacity-mode",
        choices=["glass", "window", "off"],
        help="Transparency mode: glass (default), window, or off (100%% solid)",
    )
    p.add_argument("--opaque", "--solid", dest="opaque", action="store_true", help="Disable transparency (100%% solid opaque window)")
    p.add_argument("--llm-endpoint", help="Explicit local LLM metrics base URL (e.g. http://127.0.0.1:8001)")
    p.add_argument("--refresh-ms", type=int, help="Telemetry polling interval in milliseconds")
    p.add_argument("--no-animations", action="store_true", help="Disable 30 FPS smooth animations")
    p.add_argument("--no-boot", action="store_true", help="Disable CRT power-on boot sequence")
    p.add_argument("--no-scanlines", action="store_true", help="Disable CRT micro-scanlines")
    p.add_argument("--tray", action="store_true", help="Enable system tray icon")
    p.add_argument("--no-tray", action="store_true", help="Disable system tray icon")
    p.add_argument("--no-blur", action="store_true", help="Disable desktop backdrop blur (KWin X11 / Windows 11 DWM)")
    p.add_argument("--bg-image", metavar="IMG_PATH", help="Set custom background image (PNG/JPG/WebP) with readability tint")
    p.add_argument(
        "--bg-preset",
        choices=["none", "blueprint", "hexmesh", "starfield", "topo"],
        help="Built-in low-noise procedural backdrop texture",
    )
    p.add_argument("--new-instance", action="store_true", help="Launch a new instance instead of raising an existing Rigbay window")
    p.add_argument("--snapshot", metavar="PNG_PATH", help="Render a headless PNG snapshot and exit")
    p.add_argument("--install-desktop", action="store_true", help="Install OS app launcher / shortcut (and optional --autostart)")
    p.add_argument("--autostart", action="store_true", help="With --install-desktop, also enable login autostart")
    p.add_argument("--uninstall-desktop", action="store_true", help="Remove user app launcher / shortcut and autostart entry")
    return p.parse_args(argv)


def _is_private_user_dir(path: Path) -> bool:
    """Return True if path is an existing non-symlink directory owned by current uid with no group/other perms."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    return (stat.S_IMODE(st.st_mode) & 0o077) == 0


def _verify_private_dir_fd(fd: int) -> bool:
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode):
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    if (stat.S_IMODE(st.st_mode) & 0o077) == 0:
        return True
    os.fchmod(fd, 0o700)
    st = os.fstat(fd)
    return (stat.S_IMODE(st.st_mode) & 0o077) == 0


def _ensure_private_subdir(path: Path) -> bool:
    """Create or verify a private 0700 user-owned directory without symlink-following chmod."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        os.mkdir(str(path), 0o700)
    except FileExistsError:
        pass
    except OSError:
        return False
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return False
    try:
        return _verify_private_dir_fd(fd)
    except OSError:
        return False
    finally:
        os.close(fd)


def _resolve_ipc_server_name() -> str:
    """Resolve a per-user IPC server name (named pipe on Windows, private absolute AF_UNIX socket on POSIX)."""
    user_tag = current_user_tag()
    if IS_WINDOWS:
        return f"rigbay-ipc-{user_tag}"

    candidates: list[Path] = []
    xdg_rt = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg_rt:
        rt_path = Path(xdg_rt)
        if _is_private_user_dir(rt_path):
            candidates.append(rt_path / "rigbay")

    candidates.append(config_dir())
    candidates.append(Path(tempfile.gettempdir()) / f"rigbay-{user_tag}")

    for base in candidates:
        sock = base / "ipc.sock"
        # macOS sockaddr_un.sun_path limit is 104 bytes (Linux 108); stay safely <= 100 bytes
        if len(str(sock).encode("utf-8")) > 100:
            continue
        if _ensure_private_subdir(base):
            return str(sock)

    return ""


def _collect_cli_baseline(cfg: RigbayConfig, args: argparse.Namespace) -> dict[str, Any]:
    """Capture original disk config values for fields overridden by CLI flags."""
    overridden: set[str] = set()
    if args.profile:
        overridden.update(
            (
                "active_profile",
                "design",
                "palette",
                "active_view",
                "expanded",
                "opacity",
                "opacity_mode",
                "window_mode",
                "dock_mode",
            )
        )
    if args.view:
        overridden.update(("active_view", "expanded"))
    flag_map = (
        (bool(args.design), ("design",)),
        (bool(args.palette), ("palette",)),
        (bool(args.accent), ("accent_override",)),
        (bool(args.mode), ("window_mode",)),
        (bool(args.dock_edge), ("dock_edge",)),
        (bool(args.bar), ("dock_mode",)),
        (bool(args.cpu_view), ("cpu_view",)),
        (bool(args.peaks), ("show_peaks",)),
        (args.opacity is not None, ("opacity", "opacity_mode")),
        (bool(args.opacity_mode), ("opacity_mode",)),
        (bool(args.opaque), ("opacity_mode", "opacity")),
        (bool(args.llm_endpoint), ("llm_endpoint",)),
        (args.refresh_ms is not None, ("refresh_ms",)),
        (bool(args.no_animations), ("animations",)),
        (bool(args.no_boot), ("boot_animation",)),
        (bool(args.no_scanlines), ("scanlines",)),
        (bool(args.tray or args.no_tray), ("show_tray",)),
        (bool(args.no_blur), ("kwin_blur",)),
        (args.bg_image is not None, ("background_image",)),
        (bool(args.bg_preset), ("background_preset",)),
    )
    for active, keys in flag_map:
        if active:
            overridden.update(keys)
    baseline: dict[str, Any] = {}
    for key in overridden:
        val = getattr(cfg, key)
        baseline[key] = dict(val) if isinstance(val, dict) else val
    return baseline


def _apply_cli_strings_and_opacity(cfg: RigbayConfig, args: argparse.Namespace) -> None:
    str_fields = (
        ("design", args.design),
        ("palette", args.palette),
        ("accent_override", args.accent),
        ("window_mode", args.mode),
        ("dock_edge", args.dock_edge),
        ("cpu_view", args.cpu_view),
        ("llm_endpoint", args.llm_endpoint),
        ("background_preset", args.bg_preset),
    )
    for attr, val in str_fields:
        if val:
            setattr(cfg, attr, val)
    if args.bg_image is not None:
        cfg.background_image = args.bg_image
    if args.opacity is not None:
        cfg.opacity = args.opacity
        if args.opacity < 0.99 and cfg.opacity_mode == "off":
            cfg.opacity_mode = "glass"
    if args.opacity_mode:
        cfg.opacity_mode = args.opacity_mode
    if args.opaque:
        cfg.opacity_mode = "off"
        cfg.opacity = 1.0


def _apply_cli_to_cfg(cfg: RigbayConfig, args: argparse.Namespace) -> None:
    """Apply explicit CLI flags onto cfg before RigbayWindow construction."""
    _apply_cli_strings_and_opacity(cfg, args)
    if args.bar:
        cfg.dock_mode = True
    if args.peaks:
        cfg.show_peaks = True
    if args.refresh_ms is not None:
        cfg.refresh_ms = args.refresh_ms
    if args.no_animations:
        cfg.animations = False
    if args.no_boot:
        cfg.boot_animation = False
    if args.no_scanlines:
        cfg.scanlines = False
    if args.tray:
        cfg.show_tray = True
    elif args.no_tray:
        cfg.show_tray = False
    if args.no_blur:
        cfg.kwin_blur = False
    if args.snapshot:
        cfg.show_tray = False
        cfg._ephemeral = True
    cfg.clamp()


def _apply_post_profile_overrides(win: Any, cfg: RigbayConfig, args: argparse.Namespace) -> None:
    """Re-apply explicit CLI flags after --profile so --profile never clobbers explicit flags."""
    if args.design:
        win.set_design(args.design, persist=False)
    if args.palette:
        win.set_palette(args.palette, persist=False)
    if args.mode:
        win.set_window_mode(args.mode, persist=False)
    if args.opacity_mode:
        win.set_opacity_mode(args.opacity_mode, persist=False)
    if args.opacity is not None:
        win.set_opacity(args.opacity, persist=False)
    if args.opaque:
        win.set_opacity_mode("off", persist=False)
    if args.bar and not cfg.dock_mode:
        win.set_dock_mode(True, persist=False)


def _ensure_runtime_deps() -> bool:
    """Verify required runtime dependencies with OS-specific install hints."""
    try:
        import psutil  # noqa: F401
        import PyQt6  # noqa: F401
        return True
    except ImportError as exc:
        print(f"Rigbay requires Python 3.10+, PyQt6, and psutil ({exc}).", file=sys.stderr)
        if shutil.which("apt"):
            print("  Ubuntu / Debian:  sudo apt install python3-pyqt6 python3-psutil", file=sys.stderr)
        elif shutil.which("dnf"):
            print("  Fedora:           sudo dnf install python3-pyqt6 python3-psutil", file=sys.stderr)
        elif shutil.which("pacman"):
            print("  Arch / CachyOS:   sudo pacman -S python-pyqt6 python-psutil", file=sys.stderr)
        print("  Or via pip:       pip install PyQt6 psutil", file=sys.stderr)
        return False


def _probe_and_raise_existing(sock_name: str, timeout_ms: int = 150) -> bool:
    from PyQt6.QtNetwork import QLocalSocket

    probe = QLocalSocket()
    probe.connectToServer(sock_name)
    if probe.waitForConnected(timeout_ms):
        probe.write(b"SHOW\n")
        probe.flush()
        probe.waitForBytesWritten(timeout_ms)
        probe.disconnectFromServer()
        return True
    probe.abort()
    return False


def _acquire_single_instance_server(app: Any, sock_name: str) -> tuple[Any | None, bool]:
    """Acquire QLockFile + QLocalServer without removeServer TOCTOU. Returns (server, exit_now)."""
    from PyQt6.QtCore import QLockFile
    from PyQt6.QtNetwork import QLocalServer

    if IS_WINDOWS or not os.path.isabs(sock_name):
        lock_dir = config_dir()
        _ensure_private_subdir(lock_dir)
        lock_path = str(lock_dir / f"{sock_name}.lock")
    else:
        lock_path = f"{sock_name}.lock"

    ipc_lock = QLockFile(lock_path)
    ipc_lock.setStaleLockTime(0)

    if ipc_lock.tryLock(250):
        if _probe_and_raise_existing(sock_name, timeout_ms=80):
            ipc_lock.unlock()
            return None, True
        QLocalServer.removeServer(sock_name)
        ipc_server = QLocalServer(app)
        ipc_server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if ipc_server.listen(sock_name):
            app._rigbay_ipc_lock = ipc_lock
            app.aboutToQuit.connect(ipc_lock.unlock)
            return ipc_server, False
        ipc_lock.unlock()
        return None, False

    for _ in range(5):
        if _probe_and_raise_existing(sock_name, timeout_ms=150):
            return None, True
        time.sleep(0.05)
    return None, False


def _handle_desktop_cli(args: argparse.Namespace) -> int | None:
    if args.uninstall_desktop:
        removed = uninstall_desktop_integration()
        for p in removed:
            print(f"Removed {p}")
        if not removed:
            print("No user desktop entries found for Rigbay.")
        return 0
    if args.install_desktop:
        for p in install_desktop_integration(autostart=args.autostart):
            print(f"Installed {p}")
        print(f"Launcher: {describe_desktop_launcher()}")
        return 0
    return None


def _try_init_ipc_server(app: Any, args: argparse.Namespace) -> tuple[Any | None, bool]:
    is_offscreen = os.environ.get("QT_QPA_PLATFORM", "").lower() in ("offscreen", "minimal")
    if args.snapshot or args.new_instance or is_offscreen:
        return None, False
    try:
        sock_name = _resolve_ipc_server_name()
        if not sock_name:
            return None, False
        return _acquire_single_instance_server(app, sock_name)
    except (OSError, RuntimeError) as exc:
        logger.debug("IPC single-instance setup skipped: %s", exc)
        return None, False


def _setup_app_and_ipc(cfg: RigbayConfig, args: argparse.Namespace, argv: list[str] | None) -> tuple[Any, Any | None, bool]:
    from PyQt6.QtGui import QIcon, QSurfaceFormat
    from PyQt6.QtWidgets import QApplication

    fmt = QSurfaceFormat.defaultFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)

    qt_argv = sys.argv if argv is None else [sys.argv[0], *argv]
    app = QApplication(qt_argv)
    app.setStyle("Fusion")
    app.setApplicationName("Rigbay")
    app.setDesktopFileName("rigbay")
    app.setQuitOnLastWindowClosed(not cfg.show_tray)

    ipc_server, should_exit = _try_init_ipc_server(app, args)
    if should_exit:
        return app, None, True

    app_icon = QIcon.fromTheme("rigbay")
    for ic_path in (bundled_icon_path(), xdg_data_home() / "icons" / "hicolor" / "scalable" / "apps" / "rigbay.svg"):
        if ic_path.exists():
            app_icon = QIcon(str(ic_path))
            break
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    return app, ipc_server, False


def _attach_ipc_handler(ipc_server: Any, win: Any, cfg: RigbayConfig) -> None:
    if ipc_server is None:
        return

    def _on_ipc_conn() -> None:
        while ipc_server.hasPendingConnections():
            conn = ipc_server.nextPendingConnection()
            if conn is None:
                break
            if conn.waitForReadyRead(50):
                conn.read(64)
            conn.close()
            conn.deleteLater()
        active_w = win.dock_bar if cfg.dock_mode else win
        active_w.showNormal()
        active_w.show()
        active_w.raise_()
        active_w.activateWindow()

    ipc_server.newConnection.connect(_on_ipc_conn)


def _run_snapshot_mode(app: Any, win: Any, cfg: RigbayConfig, out_path: str) -> int:
    for _ in range(8):
        win.tick()
        win.step_animations_once(0.05)
        app.processEvents()
    target_w = win.dock_bar if cfg.dock_mode else win
    if cfg.dock_mode:
        win.dock_bar.snap_to_edge()
    target_w.show()
    app.processEvents()
    pm = target_w.grab()
    win._quitting = True
    win.close()
    if not pm.save(out_path):
        print(f"Error: failed to write snapshot to {out_path}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    desktop_rc = _handle_desktop_cli(args)
    if desktop_rc is not None:
        return desktop_rc
    if not _ensure_runtime_deps():
        return 1

    from .ui.main_window import RigbayWindow

    cfg = RigbayConfig.load()
    cli_baseline = {} if args.snapshot else _collect_cli_baseline(cfg, args)
    was_ephemeral = cfg._ephemeral
    cfg._ephemeral = True
    _apply_cli_to_cfg(cfg, args)

    app, ipc_server, should_exit = _setup_app_and_ipc(cfg, args, argv)
    if should_exit:
        return 0

    try:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    except (ValueError, OSError, AttributeError):
        pass

    win = RigbayWindow(cfg)
    if cli_baseline:
        cfg._cli_baseline = cli_baseline
    _attach_ipc_handler(ipc_server, win, cfg)

    if args.profile:
        if not win.apply_profile(args.profile, animate=False, persist=False):
            valid_profiles = ", ".join(win.all_profiles().keys())
            print(f"Error: unknown profile {args.profile!r}. Valid profiles: {valid_profiles}", file=sys.stderr)
            win._quitting = True
            win.close()
            return 2
        _apply_post_profile_overrides(win, cfg, args)

    if args.view:
        win.apply_view(args.view.upper(), animate=False, persist=False)

    win._save_debounce_timer.stop()
    if not args.snapshot:
        cfg._ephemeral = was_ephemeral
    if args.snapshot:
        return _run_snapshot_mode(app, win, cfg, args.snapshot)

    if cfg.dock_mode:
        if not win.dock_bar.isVisible():
            win.set_dock_mode(True, persist=False)
    else:
        win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
