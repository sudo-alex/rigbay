"""Tray icon builder and context-menu / submenu builders for RigbayWindow."""

from __future__ import annotations

import os
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QMenu

from ..theme import DESIGN_ORDER, PALETTE_ORDER, ThemePalette, build_stylesheet, get_design, get_theme

LHM_RELEASES_URL = "https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases"


def _make_tray_icon(palette: ThemePalette) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setBrush(QColor(palette.bg_shell))
    p.setPen(QPen(QColor(palette.accent), 3.0))
    p.drawRect(6, 6, 52, 52)
    p.fillRect(16, 36, 8, 12, QColor(palette.accent))
    p.fillRect(28, 22, 8, 26, QColor(palette.accent))
    p.fillRect(40, 28, 8, 20, QColor(palette.accent2))
    p.end()
    return QIcon(pm)


def _cleanup_menu_children(menu: QMenu) -> None:
    """Recursively detach and schedule deletion of submenus/actions before clearing a persistent QMenu."""
    for act in list(menu.actions()):
        sub = act.menu()
        if sub is not None:
            _cleanup_menu_children(sub)
            act.setMenu(None)
            sub.clear()
            sub.setParent(None)
            sub.deleteLater()
        menu.removeAction(act)
        act.setParent(None)
        act.deleteLater()


def _add_checked_action(menu: QMenu, label: str, checked: bool, slot) -> QAction:
    act = QAction(label, menu)
    act.setCheckable(True)
    act.setChecked(checked)
    act.triggered.connect(slot)
    menu.addAction(act)
    return act


def _build_visibility_entry(menu: QMenu, win: Any) -> None:
    active_w = win._dock_bar if win._cfg.dock_mode else win
    act_vis = QAction("Hide Rigbay" if active_w.isVisible() else "Show Rigbay", menu)

    def _toggle_vis() -> None:
        if active_w.isVisible():
            active_w.hide()
        else:
            active_w.show()
            active_w.raise_()
        win._rebuild_tray_menu()

    act_vis.triggered.connect(_toggle_vis)
    menu.addAction(act_vis)
    menu.addSeparator()


def _build_profiles_menu(menu: QMenu, win: Any) -> None:
    prof_menu = menu.addMenu("Profiles")
    for pname, pspec in win.all_profiles().items():
        desc = pspec.get("description", "")
        lbl = f"{pname}  —  {desc}" if desc else pname
        _add_checked_action(
            prof_menu,
            lbl,
            win._cfg.active_profile.upper() == pname.upper(),
            lambda _c, n=pname: win.apply_profile(n),
        )
    prof_menu.addSeparator()
    _add_checked_action(
        prof_menu,
        "Auto-Switch by Workload (Game / DCC / LLM)",
        win._cfg.auto_profile,
        win.toggle_auto_profile,
    )
    prof_menu.addSeparator()
    prof_menu.addAction("+ Save Current as Profile…", win.save_custom_profile_prompt)
    if win._cfg.profiles:
        del_sub = prof_menu.addMenu("Delete Saved Profile")
        for cname in sorted(win._cfg.profiles.keys()):
            del_sub.addAction(cname, lambda n=cname: win.delete_custom_profile(n))


def _build_designs_menu(menu: QMenu, win: Any) -> None:
    dmenu = menu.addMenu("UI Design (D)")
    for did in DESIGN_ORDER:
        spec = get_design(did)
        _add_checked_action(
            dmenu,
            f"{spec.name}  —  {spec.subtitle}",
            win._cfg.design == did,
            lambda _c, d=did: win.set_design(d),
        )


def _build_palettes_menu(menu: QMenu, win: Any) -> None:
    pmenu = menu.addMenu("Color Palette (M)")
    _add_checked_action(
        pmenu,
        "Design Default (Auto)",
        win._cfg.palette == "auto",
        lambda: win.set_palette("auto"),
    )
    pmenu.addSeparator()
    for pid in PALETTE_ORDER:
        pal = get_theme(pid, win._cfg.accent_override, win._cfg.design)
        _add_checked_action(
            pmenu,
            f"{pal.name}  —  {pal.subtitle}",
            win._cfg.palette == pid,
            lambda _c, p_id=pid: win.set_palette(p_id),
        )


def _build_views_menu(menu: QMenu, win: Any) -> None:
    vmenu = menu.addMenu("Views")
    for vname in win._all_views().keys():
        _add_checked_action(
            vmenu,
            vname,
            win._cfg.active_view == vname,
            lambda _c, n=vname: win.apply_view(n),
        )
    vmenu.addSeparator()
    vmenu.addAction("Save Current Layout as Custom View…", win.save_custom_view_prompt)
    vmenu.addAction("Expand All Sections (E)", lambda: win.set_all_expanded(True))
    vmenu.addAction("Collapse All to 1-Line Mini Bar", lambda: win.set_all_expanded(False))
    _add_checked_action(vmenu, "Auto-Fit Window Height", win._cfg.auto_fit, win.toggle_auto_fit)


def _build_modules_menu(menu: QMenu, win: Any) -> None:
    mmenu = menu.addMenu("Modules")
    for spec in win._profile.modules:
        sec = win._sections.get(spec.id)
        if sec is None:
            continue
        _add_checked_action(
            mmenu,
            f"{spec.code}  {spec.title}",
            not sec.isHidden(),
            lambda chk, mid=spec.id: win.set_module_visible(mid, chk),
        )


def _build_window_menu(menu: QMenu, win: Any, is_windows: bool, screens: list) -> None:
    wmenu = menu.addMenu("Window")
    for key, label in (
        ("top", "Always on Top"),
        ("float", "Normal Floating"),
        ("desktop", "Pin to Desktop (Behind Windows)"),
    ):
        _add_checked_action(wmenu, label, win._cfg.window_mode == key, lambda _c, k=key: win.set_window_mode(k))
    wmenu.addSeparator()
    _add_checked_action(wmenu, "Slim Edge Dock Bar (B)", win._cfg.dock_mode, win.toggle_dock_mode)
    edge_lbl = f"Dock Bar Edge: {'Top → Bottom' if win._cfg.dock_edge == 'top' else 'Bottom → Top'}"
    wmenu.addAction(edge_lbl, win.toggle_dock_edge)
    wmenu.addSeparator()

    snap_menu = wmenu.addMenu("Snap To Corner / Monitor")
    for ckey, clbl in (("tr", "Top-Right"), ("tl", "Top-Left"), ("br", "Bottom-Right"), ("bl", "Bottom-Left")):
        snap_menu.addAction(clbl, lambda k=ckey: win.snap_to_corner(k))
    if len(screens) > 1:
        snap_menu.addSeparator()
        for sidx, scr in enumerate(screens):
            sname = scr.name() or f"Monitor {sidx + 1}"
            snap_menu.addAction(f"Move to {sname} (Top-Right)", lambda i=sidx: win.snap_to_corner("tr", i))

    _add_checked_action(wmenu, "Magnetic Edge Snap on Drag", win._cfg.magnetic_snap, win.toggle_magnetic_snap)
    wmenu.addSeparator()
    _add_checked_action(wmenu, "Lock Position (L)", win._cfg.locked, win.toggle_lock)
    if win._tray is not None and win._ghost_supported():
        ghost_lbl = "Click-Through Ghost Mode (Windows)" if is_windows else "Click-Through Ghost Mode (X11)"
        _add_checked_action(wmenu, ghost_lbl, win._ghost_mode, win.toggle_ghost_mode)


def _build_bg_image_menu(tmenu: QMenu, win: Any) -> None:
    bgmenu = tmenu.addMenu("Background Image & Texture")
    bgmenu.addAction("Choose Custom Image (PNG/JPG/WebP)…", win.choose_background_image)
    if win._cfg.background_image:
        bname = os.path.basename(win._cfg.background_image)[:28]
        bgmenu.addAction(f"Clear Image ({bname})", lambda: win.set_background_image(""))
    bgmenu.addSeparator()

    pmenu_bg = bgmenu.addMenu("Built-in Subtle Texture (Low-Noise)")
    for pkey, plbl in (
        ("none", "None (Clean Glass)"),
        ("blueprint", "Blueprint Architectural Grid"),
        ("hexmesh", "NERV Tactical Hex Mesh"),
        ("starfield", "Starfield & Subtle Nebula"),
        ("topo", "Topographic Contours"),
    ):
        _add_checked_action(
            pmenu_bg, plbl, win._cfg.background_preset == pkey, lambda _c, k=pkey: win.set_background_preset(k)
        )

    fmenu_bg = bgmenu.addMenu("Image Fit Mode")
    for fkey, flbl in (("fill", "Scale & Crop (Fill)"), ("fit", "Scale & Fit"), ("stretch", "Stretch"), ("tile", "Tile")):
        _add_checked_action(
            fmenu_bg, flbl, win._cfg.background_mode == fkey, lambda _c, k=fkey: win.set_background_mode(k)
        )

    dmenu_bg = bgmenu.addMenu("Image Darkness / Readability Tint")
    for dpct, dlbl in (
        (55, "55% Tint (Vivid Artwork)"),
        (68, "68% Tint (Balanced)"),
        (78, "78% Tint (Clean Readability · Default)"),
        (86, "86% Tint (Subtle Mood)"),
        (92, "92% Tint (Ultra-Subtle)"),
    ):
        _add_checked_action(
            dmenu_bg,
            dlbl,
            abs(win._cfg.background_darkness - dpct / 100.0) < 0.04,
            lambda _c, v=dpct / 100.0: win.set_background_darkness(v),
        )

    _add_checked_action(
        bgmenu, "Soft Readability Blur on Custom Images", win._cfg.background_blur, win.toggle_background_blur
    )


def _build_transparency_menu(
    menu: QMenu, win: Any, is_linux: bool, is_windows: bool, is_wayland: bool
) -> None:
    tmenu = menu.addMenu("Transparency & Background")
    rec_mode, status_banner, _ = win._transparency_advice()
    act_status = QAction(status_banner, tmenu)
    act_status.setEnabled(False)
    tmenu.addAction(act_status)
    tmenu.addSeparator()

    solid_now = win._is_solid_mode()
    for pct in (35, 50, 65, 78, 90, 100):
        plbl = "100% Solid (Transparency Off)" if pct == 100 else f"{pct}% Opacity"
        is_cur = (pct == 100 and solid_now) or (
            pct < 100 and not solid_now and abs(win._cfg.opacity - pct / 100.0) < 0.04
        )
        _add_checked_action(
            tmenu,
            plbl,
            is_cur,
            lambda _c, v=pct / 100.0, solid=(pct == 100): (
                win.set_opacity_mode("off") if solid else win.set_opacity(v)
            ),
        )
    tmenu.addSeparator()

    for mkey, mlbl in (
        ("off", "Mode: Off (100% Solid — No Compositor Needed)"),
        ("glass", "Mode: Glass (Per-Pixel Translucent)"),
        ("window", "Mode: Window (Full Window Fade)"),
    ):
        lbl = f"{mlbl}  ★ Recommended" if mkey == rec_mode else mlbl
        _add_checked_action(tmenu, lbl, win._cfg.opacity_mode == mkey, lambda _c, mk=mkey: win.set_opacity_mode(mk))

    tmenu.addSeparator()
    _build_bg_image_menu(tmenu, win)
    tmenu.addSeparator()

    if is_linux and not is_wayland:
        tmenu.addAction("Resume KDE KWin Compositor", win._resume_kwin_action)
        _add_checked_action(tmenu, "KWin Frosted Blur (X11)", win._cfg.kwin_blur, win.toggle_kwin_blur)
    elif is_windows:
        _add_checked_action(tmenu, "Windows 11 DWM Acrylic Blur", win._cfg.kwin_blur, win.toggle_kwin_blur)

    diag_lbl = (
        "Wayland Diagnostics & KWin Rule Tip…"
        if is_wayland
        else ("Live X11 Diagnostics…" if is_linux else "Display & Transparency Diagnostics…")
    )
    tmenu.addAction(diag_lbl, win.show_transparency_diagnostics)


def _build_display_speed_menu(menu: QMenu, win: Any, is_windows: bool) -> None:
    smenu = menu.addMenu("Display & Speed")
    for ms, lbl in (
        (500, "Refresh: 0.5s (Fast)"),
        (1000, "Refresh: 1.0s (Balanced)"),
        (2000, "Refresh: 2.0s (Ultra-Light)"),
    ):
        _add_checked_action(smenu, lbl, win._cfg.refresh_ms == ms, lambda _c, m=ms: win.set_refresh_ms(m))
    smenu.addSeparator()

    _add_checked_action(smenu, "Smooth 30 FPS Animations (A)", win._cfg.animations, win.toggle_animations)
    _add_checked_action(smenu, "CRT Scanlines (S)", win._scanlines_enabled(), win.toggle_scanlines)
    _add_checked_action(
        smenu, "Reactive Telemetry Aura (Tok/s + Thermal)", win._cfg.reactive_aura, win.toggle_reactive_aura
    )
    _add_checked_action(smenu, "Show System Tray Icon", win._cfg.show_tray, win.toggle_tray)
    smenu.addSeparator()

    cmenu = smenu.addMenu("CPU Core Meter")
    for ckey, clbl in (
        ("htop", "htop Bars (USR / SYS / IOWait)"),
        ("heat", "High-Core Heatmap Grid (32–256T+)"),
        ("eq", "Compact Spectrum Equalizer"),
    ):
        _add_checked_action(cmenu, clbl, win._cfg.cpu_view == ckey, lambda _c, k=ckey: win.set_cpu_view(k))
    smenu.addSeparator()

    _add_checked_action(smenu, "Session Benchmark Peaks Strip (P)", win._cfg.show_peaks, win.toggle_peaks)
    smenu.addAction("Copy Session Peak Report (Markdown)", win.copy_peak_report)
    smenu.addAction("Set Local LLM API Key…", win.set_llm_api_key_prompt)
    if is_windows:
        smenu.addAction("Setup Windows Temps & Fans (LibreHardwareMonitor)…", win.show_windows_lhm_setup)


def populate_context_menu(menu: QMenu, win: Any, include_show_hide: bool = False) -> None:
    """Populate a context or persistent tray QMenu for RigbayWindow."""
    from . import main_window as mw

    is_linux = bool(mw.IS_LINUX)
    is_windows = bool(mw.IS_WINDOWS)
    is_wayland = bool(mw.is_wayland_platform())
    screens = mw.QApplication.screens()

    _cleanup_menu_children(menu)
    menu.clear()
    menu.setStyleSheet(build_stylesheet(win._palette, win._design))

    if include_show_hide:
        _build_visibility_entry(menu, win)
    _build_profiles_menu(menu, win)
    menu.addSeparator()
    _build_designs_menu(menu, win)
    _build_palettes_menu(menu, win)
    menu.addSeparator()
    _build_views_menu(menu, win)
    _build_modules_menu(menu, win)
    _build_window_menu(menu, win, is_windows, screens)
    _build_transparency_menu(menu, win, is_linux, is_windows, is_wayland)
    _build_display_speed_menu(menu, win, is_windows)
    menu.addSeparator()
    menu.addAction("Command Palette (/ or Ctrl+K)", win.open_command_palette)
    menu.addAction("Keybindings & Help (?)", win.toggle_help_overlay)
    menu.addSeparator()
    menu.addAction("Quit Rigbay", win.quit_app)
