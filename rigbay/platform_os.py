"""Cross-platform OS helpers for Rigbay (Linux primary, Windows Tier-1, macOS Tier-2).

Zero external dependencies beyond Python stdlib; every Linux path stays untouched
when running on Linux, while Windows and macOS get clean native primitives.
"""

from __future__ import annotations

import ctypes
import getpass
import os
import re
import subprocess
import sys
from urllib.parse import urlparse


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
        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https") or not parsed.netloc:
            return False
        clean_url = parsed._replace(scheme=scheme).geturl()
        if IS_WINDOWS:
            os.startfile(clean_url)  # type: ignore[attr-defined]
            return True
        if IS_MACOS:
            subprocess.Popen(["open", clean_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        subprocess.Popen(["xdg-open", clean_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, ValueError):
        return False


def open_path(target: str) -> bool:
    """Open a verified local filesystem path in the native OS file manager."""
    try:
        if "\x00" in target:
            return False
        real = os.path.realpath(target)
        if not real or not os.path.exists(real):
            return False
        if IS_WINDOWS:
            os.startfile(real)  # type: ignore[attr-defined]
            return True
        if IS_MACOS:
            subprocess.Popen(["open", real], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        subprocess.Popen(["xdg-open", real], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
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
    except Exception:
        return False


def set_windows_click_through(hwnd: int, enabled: bool) -> bool:
    """Toggle Win32 WS_EX_TRANSPARENT | WS_EX_LAYERED for reliable click-through Ghost Mode."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        gwl_exstyle = -20
        ws_ex_transparent = 0x00000020
        ws_ex_layered = 0x00080000
        get_fn = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        set_fn = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        get_fn.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_fn.restype = ctypes.c_ssize_t
        set_fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        set_fn.restype = ctypes.c_ssize_t

        style = int(get_fn(ctypes.c_void_p(int(hwnd)), gwl_exstyle))
        if enabled:
            new_style = style | ws_ex_transparent | ws_ex_layered
        else:
            new_style = style & ~ws_ex_transparent
        set_fn(ctypes.c_void_p(int(hwnd)), gwl_exstyle, new_style)
        return True
    except Exception:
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
