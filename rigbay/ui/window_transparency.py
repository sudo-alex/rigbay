"""Transparency mode math, diagnostics formatting, and OS compositor sync helpers."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from ..config import RigbayConfig
from ..x11_effects import X11DiagInfo


def is_solid_mode(cfg: RigbayConfig) -> bool:
    """Return True when the HUD should render 100% solid opaque."""
    return cfg.opacity_mode == "off" or cfg.opacity >= 0.99


def shell_alpha(cfg: RigbayConfig) -> float:
    """Compute effective chassis alpha for Off / Glass / Window modes."""
    if is_solid_mode(cfg):
        return 1.0
    if cfg.opacity_mode == "window":
        return 0.96
    return max(0.22, min(0.95, 0.08 + cfg.opacity * 0.87))


def sync_x11_transparency(
    win: Any,
    wid: int,
    win_op: float,
    want_blur: bool,
    *,
    set_opacity_fn: Callable[[int, float], Any],
    set_blur_fn: Callable[..., Any],
) -> None:
    """Apply cached X11 window opacity and KWin blur hint without redundant X11 calls."""
    if not wid:
        return
    op_key = (wid, round(win_op, 3))
    if op_key != win._x11_applied_op:
        set_opacity_fn(wid, win_op)
        win._x11_applied_op = op_key
    blur_key = (wid, want_blur, win.width() if want_blur else 0, win.height() if want_blur else 0)
    if blur_key != win._x11_applied_blur:
        if want_blur:
            set_blur_fn(wid, True, win.width(), win.height())
        else:
            set_blur_fn(wid, False)
        win._x11_applied_blur = blur_key


def sync_windows_transparency(
    win: Any,
    wid: int,
    want_blur: bool,
    *,
    set_blur_fn: Callable[[int, bool], Any],
) -> None:
    """Apply cached Windows DWM Acrylic blur hint."""
    if not wid:
        return
    dwm_key = (wid, want_blur)
    if dwm_key != win._dwm_applied_blur:
        set_blur_fn(wid, want_blur)
        win._dwm_applied_blur = dwm_key


def format_transparency_diag(
    cfg: RigbayConfig,
    plat: str,
    x11_diag: X11DiagInfo | None,
    win_opacity: float,
    *,
    is_windows: bool,
    is_macos: bool,
    is_wayland: bool,
) -> str:
    """Format human-readable display and compositor diagnostics."""
    pct = int(round(cfg.opacity * 100))
    mode = cfg.opacity_mode.upper()
    if is_windows:
        blur_s = "ON" if cfg.kwin_blur else "OFF"
        return (
            f"Session: Native Windows DWM ({plat})\n"
            f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
            f"Mode: {mode} · Opacity: {pct}%\n"
            f"DWM Acrylic Blur: {blur_s}\nwindowOpacity(): {win_opacity:.2f}"
        )
    if is_macos:
        return (
            f"Session: Native macOS Quartz / Cocoa ({plat})\n"
            f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
            f"Mode: {mode} · Opacity: {pct}%\nwindowOpacity(): {win_opacity:.2f}"
        )
    if is_wayland:
        return (
            f"Session: Native Wayland ({plat} · WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')})\n"
            f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
            f"Mode: {mode} · Opacity: {pct}%\n\n"
            "KDE Plasma Wayland Tip:\nWayland restricts apps from forcing global position or Always-on-Top.\n"
            "To pin Rigbay permanently, add a 1-time KWin Window Rule:\n"
            "System Settings → Window Management → Window Rules → Add New:\n"
            "  Window Title (Exact): Rigbay\n"
            "  Add Properties: Keep Above Others (Force: Yes), Position (Remember)"
        )
    if x11_diag is None or not x11_diag.is_x11:
        return f"Platform: {plat}\nMode: {mode} · Opacity: {pct}%\nwindowOpacity(): {win_opacity:.2f}"
    cm_s = "ACTIVE" if x11_diag.compositor_active else "OFF / SUSPENDED"
    depth_s = "32-bit ARGB OK" if x11_diag.window_depth == 32 else "Opaque"
    return (
        f"DISPLAY: {x11_diag.display} (Qt platform: {plat})\n"
        f"X11 Compositor (_NET_WM_CM_S0): {cm_s}\n"
        f"Window Depth: {x11_diag.window_depth}-bit ({depth_s})\n"
        f"Active Mode: {mode} · Opacity: {pct}%\n\n{x11_diag.note}"
    )


def transparency_advice(
    cfg: RigbayConfig,
    x11_diag: X11DiagInfo | None,
    *,
    is_windows: bool,
    is_macos: bool,
    is_wayland: bool,
) -> tuple[str, str, str]:
    """Return (recommended_mode, human_status_banner, compact_footer_tag)."""
    native_composited = is_windows or is_macos or is_wayland
    if is_solid_mode(cfg):
        rec = "glass" if (native_composited or (x11_diag and x11_diag.compositor_active)) else "off"
        return rec, "Status: 100% Solid Opaque (Transparency Off)", " · SOLID"
    if is_windows:
        return "glass", "Status: Windows DWM Native Glass Active (Optimal)", " · DWM"
    if is_macos:
        return "glass", "Status: macOS Quartz Native Glass Active (Optimal)", " · QUARTZ"
    if is_wayland:
        return "glass", "Status: Wayland Native Glass Active (Optimal)", " · WAYLAND"
    if x11_diag is not None and x11_diag.is_x11:
        if not x11_diag.compositor_active:
            return (
                "off",
                "⚠ X11 Compositor OFF — choose Mode: Off (Solid), or enable KDE Compositor / Wayland for Glass",
                " · NO COMPOSITOR",
            )
        if x11_diag.window_depth == 32:
            return "glass", "Status: X11 32-bit Compositor Active (Optimal)", " · ARGB32"
    return "glass", "Status: Translucent Glass Mode", ""
