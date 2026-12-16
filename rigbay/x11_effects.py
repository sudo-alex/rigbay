"""
Direct X11 (libX11.so.6) helpers for Rigbay transparency, compositor detection,
KWin blur, taskbar hints, and Conky-style _XROOTPMAP_ID pseudo-transparency.
Zero external Python dependencies; safely no-ops on Wayland or offscreen platforms.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os

from PyQt6.QtGui import QImage


def active_qt_platform() -> str:
    """Return active Qt QPA platform name ('xcb', 'wayland', 'offscreen', etc.)."""
    try:
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            pname = (app.platformName() or "").lower()
            if pname:
                return pname
    except Exception:
        pass
    env_plat = os.environ.get("QT_QPA_PLATFORM", "").lower().strip()
    if env_plat:
        return env_plat.split(";", 1)[0].strip()
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "xcb"
    return "unknown"


def is_wayland_platform() -> bool:
    """True when Rigbay is running natively on Wayland (even if XWayland sets DISPLAY)."""
    return active_qt_platform().startswith("wayland")


def _x11_active() -> bool:
    """True ONLY when Qt is running on native X11 (xcb), NEVER on Wayland/XWayland or offscreen."""
    plat = active_qt_platform()
    if plat != "xcb":
        return False
    return bool(os.environ.get("DISPLAY"))


def _load_x11() -> ctypes.CDLL | None:
    if not _x11_active():
        return None
    try:
        lib = ctypes.CDLL("libX11.so.6")
    except OSError:
        return None
    return lib


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("c_class", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


@dataclass
class X11DiagInfo:
    is_x11: bool
    display: str
    compositor_active: bool
    compositor_owner_id: int
    window_depth: int
    opacity_atom_pct: float | None
    root_pixmap_id: int
    note: str = ""


def _open_display(x11: ctypes.CDLL) -> int:
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    return int(x11.XOpenDisplay(None) or 0)


def _intern(x11: ctypes.CDLL, dpy: int, name: bytes) -> int:
    x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x11.XInternAtom.restype = ctypes.c_ulong
    return int(x11.XInternAtom(ctypes.c_void_p(dpy), name, 0))


def is_compositor_active() -> tuple[bool, int]:
    """Query X11 _NET_WM_CM_S<screen> selection owner to check if KWin/picom compositing is live."""
    x11 = _load_x11()
    if x11 is None:
        return False, 0
    dpy = _open_display(x11)
    if not dpy:
        return False, 0
    try:
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XGetSelectionOwner.restype = ctypes.c_ulong

        scr = x11.XDefaultScreen(ctypes.c_void_p(dpy))
        atom = _intern(x11, dpy, f"_NET_WM_CM_S{scr}".encode("ascii"))
        owner = int(x11.XGetSelectionOwner(ctypes.c_void_p(dpy), ctypes.c_ulong(atom)))
        return (owner != 0), owner
    except Exception:
        return False, 0
    finally:
        x11.XCloseDisplay(ctypes.c_void_p(dpy))


def set_x11_window_opacity(win_id: int, opacity: float) -> bool:
    """Write _NET_WM_WINDOW_OPACITY directly via Xlib so KWin/X11 compositors always honor it."""
    if not win_id:
        return False
    x11 = _load_x11()
    if x11 is None:
        return False
    dpy = _open_display(x11)
    if not dpy:
        return False
    try:
        x11.XChangeProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        x11.XDeleteProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
        x11.XFlush.argtypes = [ctypes.c_void_p]

        atom_op = _intern(x11, dpy, b"_NET_WM_WINDOW_OPACITY")
        atom_card = _intern(x11, dpy, b"CARDINAL")
        op = max(0.05, min(1.0, float(opacity)))
        if op >= 0.995:
            x11.XDeleteProperty(ctypes.c_void_p(dpy), ctypes.c_ulong(win_id), ctypes.c_ulong(atom_op))
        else:
            val = ctypes.c_ulong(int(round(op * 0xFFFFFFFF)))
            x11.XChangeProperty(
                ctypes.c_void_p(dpy),
                ctypes.c_ulong(win_id),
                ctypes.c_ulong(atom_op),
                ctypes.c_ulong(atom_card),
                32,
                0,  # PropModeReplace
                ctypes.byref(val),
                1,
            )
        x11.XFlush(ctypes.c_void_p(dpy))
        return True
    except Exception:
        return False
    finally:
        x11.XCloseDisplay(ctypes.c_void_p(dpy))


def set_kwin_blur(win_id: int, enabled: bool, width: int = 0, height: int = 0) -> bool:
    """Toggle KWin _KDE_NET_WM_BLUR_BEHIND_REGION on X11."""
    if not win_id:
        return False
    x11 = _load_x11()
    if x11 is None:
        return False
    dpy = _open_display(x11)
    if not dpy:
        return False
    try:
        x11.XChangeProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        x11.XDeleteProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
        x11.XFlush.argtypes = [ctypes.c_void_p]

        atom_blur = _intern(x11, dpy, b"_KDE_NET_WM_BLUR_BEHIND_REGION")
        atom_card = _intern(x11, dpy, b"CARDINAL")
        if enabled:
            if width > 8 and height > 8:
                region = (ctypes.c_ulong * 4)(2, 2, width - 4, height - 4)
                x11.XChangeProperty(
                    ctypes.c_void_p(dpy),
                    ctypes.c_ulong(win_id),
                    ctypes.c_ulong(atom_blur),
                    ctypes.c_ulong(atom_card),
                    32,
                    0,
                    ctypes.byref(region),
                    4,
                )
            else:
                empty = (ctypes.c_ulong * 1)(0)
                x11.XChangeProperty(
                    ctypes.c_void_p(dpy),
                    ctypes.c_ulong(win_id),
                    ctypes.c_ulong(atom_blur),
                    ctypes.c_ulong(atom_card),
                    32,
                    0,
                    ctypes.byref(empty),
                    0,
                )
        else:
            x11.XDeleteProperty(ctypes.c_void_p(dpy), ctypes.c_ulong(win_id), ctypes.c_ulong(atom_blur))
        x11.XFlush(ctypes.c_void_p(dpy))
        return True
    except Exception:
        return False
    finally:
        x11.XCloseDisplay(ctypes.c_void_p(dpy))


def _get_cardinal_prop(x11: ctypes.CDLL, dpy: int, win_id: int, atom_name: bytes) -> int | None:
    x11.XGetWindowProperty.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_long,
        ctypes.c_long,
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    x11.XFree.argtypes = [ctypes.c_void_p]

    atom = _intern(x11, dpy, atom_name)
    actual_type = ctypes.c_ulong(0)
    actual_fmt = ctypes.c_int(0)
    nitems = ctypes.c_ulong(0)
    bytes_after = ctypes.c_ulong(0)
    prop = ctypes.c_void_p(0)

    rc = x11.XGetWindowProperty(
        ctypes.c_void_p(dpy),
        ctypes.c_ulong(win_id),
        ctypes.c_ulong(atom),
        0,
        1,
        0,
        0,  # AnyPropertyType
        ctypes.byref(actual_type),
        ctypes.byref(actual_fmt),
        ctypes.byref(nitems),
        ctypes.byref(bytes_after),
        ctypes.byref(prop),
    )
    if rc != 0 or nitems.value == 0 or not prop.value:
        if prop.value:
            x11.XFree(prop)
        return None
    try:
        val = ctypes.cast(prop, ctypes.POINTER(ctypes.c_ulong)).contents.value
        # Format-32 X11 CARDINALs live in the low 32 bits even when Xlib returns a 64-bit unsigned long
        return int(val & 0xFFFFFFFF)
    finally:
        x11.XFree(prop)


def inspect_x11_window(win_id: int) -> X11DiagInfo:
    """Return live X11 diagnostic metadata for a mapped window (depth, compositor, opacity, root pmap)."""
    disp = os.environ.get("DISPLAY", "")
    x11 = _load_x11()
    if x11 is None:
        plat = active_qt_platform()
        wl = plat.startswith("wayland")
        note = (
            "Native Wayland session (compositing always ON — true 32-bit ARGB glass active; "
            "for permanent Always-on-Top / saved position in KDE Plasma Wayland, add a Window Rule: "
            "System Settings → Window Management → Window Rules → Window Title = Rigbay)."
            if wl
            else f"Not running on X11 (platform={plat})"
        )
        return X11DiagInfo(
            is_x11=False,
            display=os.environ.get("WAYLAND_DISPLAY", "") if wl else disp,
            compositor_active=wl,
            compositor_owner_id=0,
            window_depth=32 if wl else 0,
            opacity_atom_pct=None,
            root_pixmap_id=0,
            note=note,
        )

    dpy = _open_display(x11)
    if not dpy:
        return X11DiagInfo(False, disp, False, 0, 0, None, 0, "XOpenDisplay failed")
    try:
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XRootWindow.restype = ctypes.c_ulong
        x11.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XGetSelectionOwner.restype = ctypes.c_ulong
        x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XWindowAttributes)]
        x11.XGetWindowAttributes.restype = ctypes.c_int

        scr = x11.XDefaultScreen(ctypes.c_void_p(dpy))
        root = int(x11.XRootWindow(ctypes.c_void_p(dpy), scr))
        cm_atom = _intern(x11, dpy, f"_NET_WM_CM_S{scr}".encode("ascii"))
        cm_owner = int(x11.XGetSelectionOwner(ctypes.c_void_p(dpy), ctypes.c_ulong(cm_atom)))

        depth = 0
        op_pct: float | None = None
        if win_id:
            attrs = _XWindowAttributes()
            if x11.XGetWindowAttributes(ctypes.c_void_p(dpy), ctypes.c_ulong(win_id), ctypes.byref(attrs)) != 0:
                depth = int(attrs.depth)
            raw_op = _get_cardinal_prop(x11, dpy, win_id, b"_NET_WM_WINDOW_OPACITY")
            if raw_op is not None:
                op_pct = round((raw_op / 0xFFFFFFFF) * 100.0, 1)

        root_pmap = (
            _get_cardinal_prop(x11, dpy, root, b"_XROOTPMAP_ID")
            or _get_cardinal_prop(x11, dpy, root, b"ESETROOT_PMAP_ID")
            or 0
        )

        notes: list[str] = []
        if cm_owner == 0:
            notes.append("X11 compositor is INACTIVE (_NET_WM_CM_S0 has no owner — e.g. Unreal/Game blocked KWin; press Alt+Shift+F12 in KDE)")
        if depth and depth != 32:
            notes.append(f"Window depth is {depth}-bit (not 32-bit ARGB)")
        if cm_owner != 0 and depth == 32:
            notes.append("X11 32-bit ARGB + active compositor OK")

        return X11DiagInfo(
            is_x11=True,
            display=disp,
            compositor_active=(cm_owner != 0),
            compositor_owner_id=cm_owner,
            window_depth=depth,
            opacity_atom_pct=op_pct,
            root_pixmap_id=root_pmap,
            note="; ".join(notes),
        )
    except Exception as exc:
        return X11DiagInfo(True, disp, False, 0, 0, None, 0, f"inspect error: {exc}")
    finally:
        x11.XCloseDisplay(ctypes.c_void_p(dpy))


def resume_kwin_compositor() -> tuple[bool, str]:
    """Attempt to resume KDE KWin X11 compositing via qdbus6/qdbus."""
    import shutil
    import subprocess

    if is_wayland_platform():
        return True, "Running on Wayland — KWin compositing is always natively active."
    for cmd_bin in ("qdbus6", "qdbus"):
        if not shutil.which(cmd_bin):
            continue
        try:
            proc = subprocess.run(
                [cmd_bin, "org.kde.KWin", "/Compositor", "resume"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            active, _ = is_compositor_active()
            if active:
                return True, "KWin compositor resumed."
            return False, (
                "Sent KWin resume, but compositing is still inactive — an app (e.g. Unreal Editor) "
                "may be blocking compositing, or it is disabled in KDE System Settings → Compositor."
            )
    return False, "qdbus6/qdbus not found — press Alt+Shift+F12 in KDE or check System Settings → Compositor."


def get_physical_window_rect(win_id: int) -> tuple[int, int, int, int] | None:
    """Return exact physical X11 root coordinates (abs_x, abs_y, width, height) for win_id."""
    if not win_id:
        return None
    x11 = _load_x11()
    if x11 is None:
        return None
    dpy = _open_display(x11)
    if not dpy:
        return None
    try:
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XRootWindow.restype = ctypes.c_ulong
        x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XWindowAttributes)]
        x11.XGetWindowAttributes.restype = ctypes.c_int
        x11.XTranslateCoordinates.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong),
        ]
        x11.XTranslateCoordinates.restype = ctypes.c_int

        scr = x11.XDefaultScreen(ctypes.c_void_p(dpy))
        root = int(x11.XRootWindow(ctypes.c_void_p(dpy), scr))
        attrs = _XWindowAttributes()
        if x11.XGetWindowAttributes(ctypes.c_void_p(dpy), ctypes.c_ulong(win_id), ctypes.byref(attrs)) == 0:
            return None
        dest_x = ctypes.c_int(0)
        dest_y = ctypes.c_int(0)
        child = ctypes.c_ulong(0)
        if x11.XTranslateCoordinates(
            ctypes.c_void_p(dpy),
            ctypes.c_ulong(win_id),
            ctypes.c_ulong(root),
            0,
            0,
            ctypes.byref(dest_x),
            ctypes.byref(dest_y),
            ctypes.byref(child),
        ) == 0:
            return None
        return (int(dest_x.value), int(dest_y.value), int(attrs.width), int(attrs.height))
    except Exception:
        return None
    finally:
        x11.XCloseDisplay(ctypes.c_void_p(dpy))


def grab_x11_root_region(x: int, y: int, width: int, height: int) -> QImage | None:
    """Grab exact physical pixel region directly from the X11 root framebuffer via XGetImage."""
    if width <= 0 or height <= 0:
        return None
    x11 = _load_x11()
    if x11 is None:
        return None
    dpy = _open_display(x11)
    if not dpy:
        return None
    try:
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XRootWindow.restype = ctypes.c_ulong
        x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XWindowAttributes)]
        x11.XGetWindowAttributes.restype = ctypes.c_int
        x11.XGetImage.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_int,
        ]
        x11.XGetImage.restype = ctypes.POINTER(_XImage)
        x11.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]

        scr = x11.XDefaultScreen(ctypes.c_void_p(dpy))
        root = int(x11.XRootWindow(ctypes.c_void_p(dpy), scr))
        rattrs = _XWindowAttributes()
        if x11.XGetWindowAttributes(ctypes.c_void_p(dpy), ctypes.c_ulong(root), ctypes.byref(rattrs)) == 0:
            return None

        cx = max(0, min(int(rattrs.width) - 1, x))
        cy = max(0, min(int(rattrs.height) - 1, y))
        cw = max(1, min(width, int(rattrs.width) - cx))
        ch = max(1, min(height, int(rattrs.height) - cy))

        ximg_ptr = x11.XGetImage(
            ctypes.c_void_p(dpy),
            ctypes.c_ulong(root),
            cx,
            cy,
            cw,
            ch,
            ctypes.c_ulong(0xFFFFFFFF),
            2,  # ZPixmap
        )
        if not ximg_ptr:
            return None
        try:
            ximg = ximg_ptr.contents
            if ximg.bits_per_pixel != 32 or not ximg.data:
                return None
            nbytes = ximg.bytes_per_line * ximg.height
            buf = ctypes.string_at(ximg.data, nbytes)
            img = QImage(buf, ximg.width, ximg.height, ximg.bytes_per_line, QImage.Format.Format_RGB32)
            return img.copy()
        finally:
            x11.XDestroyImage(ximg_ptr)
    except Exception:
        return None
    finally:
        x11.XCloseDisplay(ctypes.c_void_p(dpy))


def grab_root_wallpaper_patch(x: int, y: int, width: int, height: int) -> QImage | None:
    """
    Conky-style X11 root wallpaper patch capture via _XROOTPMAP_ID (zero flicker!).
    Used for Pseudo-Glass mode or automatically when X11 compositing is disabled/blocked.
    """
    if width <= 0 or height <= 0:
        return None
    x11 = _load_x11()
    if x11 is None:
        return None
    dpy = _open_display(x11)
    if not dpy:
        return None
    try:
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XRootWindow.restype = ctypes.c_ulong
        x11.XGetGeometry.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
        ]
        x11.XGetGeometry.restype = ctypes.c_int
        x11.XGetImage.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_int,
        ]
        x11.XGetImage.restype = ctypes.POINTER(_XImage)
        x11.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]

        scr = x11.XDefaultScreen(ctypes.c_void_p(dpy))
        root = int(x11.XRootWindow(ctypes.c_void_p(dpy), scr))
        pmap = (
            _get_cardinal_prop(x11, dpy, root, b"_XROOTPMAP_ID")
            or _get_cardinal_prop(x11, dpy, root, b"ESETROOT_PMAP_ID")
            or 0
        )
        if not pmap:
            return None

        r_root = ctypes.c_ulong(0)
        rx = ctypes.c_int(0)
        ry = ctypes.c_int(0)
        rw = ctypes.c_uint(0)
        rh = ctypes.c_uint(0)
        rbw = ctypes.c_uint(0)
        rdepth = ctypes.c_uint(0)
        if x11.XGetGeometry(
            ctypes.c_void_p(dpy),
            ctypes.c_ulong(pmap),
            ctypes.byref(r_root),
            ctypes.byref(rx),
            ctypes.byref(ry),
            ctypes.byref(rw),
            ctypes.byref(rh),
            ctypes.byref(rbw),
            ctypes.byref(rdepth),
        ) == 0:
            return None

        cx = max(0, min(int(rw.value) - 1, x))
        cy = max(0, min(int(rh.value) - 1, y))
        cw = max(1, min(width, int(rw.value) - cx))
        ch = max(1, min(height, int(rh.value) - cy))

        # ZPixmap = 2, AllPlanes = ~0UL
        ximg_ptr = x11.XGetImage(
            ctypes.c_void_p(dpy),
            ctypes.c_ulong(pmap),
            cx,
            cy,
            cw,
            ch,
            ctypes.c_ulong(0xFFFFFFFF),
            2,
        )
        if not ximg_ptr:
            return None
        try:
            ximg = ximg_ptr.contents
            if ximg.bits_per_pixel != 32 or not ximg.data:
                return None
            nbytes = ximg.bytes_per_line * ximg.height
            buf = ctypes.string_at(ximg.data, nbytes)
            img = QImage(buf, ximg.width, ximg.height, ximg.bytes_per_line, QImage.Format.Format_RGB32)
            return img.copy()
        finally:
            x11.XDestroyImage(ximg_ptr)
    except Exception:
        return None
    finally:
        x11.XCloseDisplay(ctypes.c_void_p(dpy))
