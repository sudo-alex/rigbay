"""Cross-platform OS helpers for Rigbay (Linux primary, Windows Tier-1, macOS Tier-2).

Zero external dependencies beyond Python stdlib; every Linux path stays untouched
when running on Linux, while Windows and macOS get clean native primitives.
"""

from __future__ import annotations

import ctypes
import getpass
import logging
import os
import re
import subprocess
import sys
import threading
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _spawn_detached(cmd: list[str]) -> bool:
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    def _reap() -> None:
        try:
            proc.wait()
        except (OSError, ValueError) as exc:
            logger.debug("Reaping detached child %s failed: %s", cmd[0], exc)

    threading.Thread(target=_reap, daemon=True, name="rigbay-reap").start()
    return True


IS_LINUX: bool = sys.platform.startswith("linux")
IS_WINDOWS: bool = sys.platform == "win32"
IS_MACOS: bool = sys.platform == "darwin"
NO_WINDOW_FLAGS: int = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if IS_WINDOWS else 0


def os_display_name() -> str:
    if IS_LINUX:
        return "Linux"
    if IS_WINDOWS:
        return "Windows"
    if IS_MACOS:
        return "macOS"
    return sys.platform


def current_user_tag() -> str:
    """Return a safe per-user identifier for single-instance IPC sockets/pipes."""
    if hasattr(os, "getuid"):
        try:
            return str(os.getuid())
        except OSError:
            pass
    try:
        raw = getpass.getuser()
    except Exception:
        raw = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("_")
    return cleaned or "user"


def open_url(url: str) -> bool:
    """Open an http/https URL safely using the native OS handler."""
    try:
        if not isinstance(url, str) or not url:
            return False
        if _has_control_chars(url) or any(ch.isspace() for ch in url):
            return False
        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        hostname = parsed.hostname
        _ = parsed.port
        if (
            scheme not in ("http", "https")
            or not parsed.netloc
            or not hostname
            or _has_control_chars(hostname)
            or any(ch.isspace() for ch in hostname)
        ):
            return False
        clean_url = parsed._replace(scheme=scheme).geturl()
        if IS_WINDOWS:
            os.startfile(clean_url)  # type: ignore[attr-defined]
            return True
        opener = "open" if IS_MACOS else "xdg-open"
        return _spawn_detached([opener, clean_url])
    except (OSError, ValueError):
        return False


def open_path(target: str) -> bool:
    """Open a verified local filesystem path in the native OS file manager."""
    try:
        if not isinstance(target, str) or not target or _has_control_chars(target):
            return False
        real = os.path.realpath(target)
        if not real or not os.path.exists(real):
            return False
        if IS_WINDOWS:
            os.startfile(real)  # type: ignore[attr-defined]
            return True
        opener = "open" if IS_MACOS else "xdg-open"
        return _spawn_detached([opener, real])
    except (OSError, ValueError):
        return False


def set_windows_dwm_blur(hwnd: int, enabled: bool) -> bool:
    """Toggle Windows 11 DWM Acrylic backdrop (DWMWA_SYSTEMBACKDROP_TYPE = 38).

    Safely no-ops on Linux, macOS, and Windows 10 builds without attribute 38.
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        dwmapi = ctypes.WinDLL("dwmapi")  # type: ignore[attr-defined]
        dwm_set = dwmapi.DwmSetWindowAttribute
        dwm_set.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        dwm_set.restype = ctypes.c_long
        # DWMWA_SYSTEMBACKDROP_TYPE = 38; 3 = DWMSBT_TRANSIENTWINDOW (Acrylic), 1 = DWMSBT_NONE
        backdrop_type = ctypes.c_int(3 if enabled else 1)
        hr = dwm_set(ctypes.c_void_p(int(hwnd)), 38, ctypes.byref(backdrop_type), ctypes.sizeof(backdrop_type))
        return hr == 0
    except (OSError, AttributeError, ValueError, ctypes.ArgumentError) as exc:
        logger.debug("set_windows_dwm_blur failed: %s", exc)
        return False


def set_windows_click_through(hwnd: int, enabled: bool) -> bool:
    """Toggle Win32 WS_EX_TRANSPARENT | WS_EX_LAYERED for reliable click-through Ghost Mode."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        gwl_exstyle = -20
        ws_ex_transparent = 0x00000020
        ws_ex_layered = 0x00080000
        swp_nosize = 0x0001
        swp_nomove = 0x0002
        swp_nozorder = 0x0004
        swp_framechanged = 0x0020

        get_fn = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        set_fn = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        set_pos = user32.SetWindowPos
        get_fn.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_fn.restype = ctypes.c_ssize_t
        set_fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        set_fn.restype = ctypes.c_ssize_t
        set_pos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        set_pos.restype = ctypes.c_int

        hwnd_ptr = ctypes.c_void_p(int(hwnd))
        ctypes.set_last_error(0)
        style = int(get_fn(hwnd_ptr, gwl_exstyle))
        if style == 0 and ctypes.get_last_error() != 0:
            return False

        if enabled:
            new_style = style | ws_ex_transparent | ws_ex_layered
        else:
            new_style = style & ~ws_ex_transparent

        ctypes.set_last_error(0)
        prev = int(set_fn(hwnd_ptr, gwl_exstyle, new_style))
        if prev == 0 and ctypes.get_last_error() != 0:
            return False

        set_pos(
            hwnd_ptr,
            None,
            0,
            0,
            0,
            0,
            swp_nomove | swp_nosize | swp_nozorder | swp_framechanged,
        )
        return True
    except (OSError, AttributeError, ValueError, ctypes.ArgumentError) as exc:
        logger.debug("set_windows_click_through failed: %s", exc)
        return False


def read_windows_accent_hex() -> str | None:
    """Read Windows DWM user accent color (#RRGGBB) from HKCU registry via stdlib winreg."""
    if not IS_WINDOWS:
        return None
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
            val, _ = winreg.QueryValueEx(key, "AccentColor")
        # Windows DWM AccentColor is stored as 0xAABBGGRR
        abgr = int(val) & 0xFFFFFFFF
        r = abgr & 0xFF
        g = (abgr >> 8) & 0xFF
        b = (abgr >> 16) & 0xFF
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return None
