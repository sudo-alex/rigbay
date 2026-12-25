"""Main frameless multi-design HUD window (8 UI Designs) + Edge Dock Bar + Composite Profiles + real transparency."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QImage, QKeySequence, QPainter, QPixmap, QScreen, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from ..collectors import (
    GpuCollector,
    GpuMetrics,
    LlmCollector,
    LlmMetrics,
    NetworkCollector,
    NetworkSnapshot,
    ProcessDccCollector,
    ProcessDccSnapshot,
    SessionPeakTracker,
    StorageCollector,
    StorageSnapshot,
    SystemCollector,
    SystemSnapshot,
)
from ..collectors.llm import _normalize_explicit_endpoint
from ..collectors.system import set_hwmon_poll_interval, stop_hwmon_readers
from ..config import BUILTIN_PROFILES, AlertThresholds, RigbayConfig
from ..hardware import HardwareProfile, ModuleSpec, probe_hardware
from ..platform_os import (
    IS_LINUX,
    IS_MACOS,
    IS_WINDOWS,
    open_url,
    set_windows_click_through,
    set_windows_dwm_blur,
)
from ..theme import (
    DESIGN_ORDER,
    PALETTE_ORDER,
    ThemePalette,
    UIDesignSpec,
    build_stylesheet,
    get_design,
    get_theme,
)
from ..x11_effects import (
    X11DiagInfo,
    active_qt_platform,
    inspect_x11_window,
    is_wayland_platform,
    resume_kwin_compositor,
    set_kwin_blur,
    set_x11_window_opacity,
)
from .dock_bar import EdgeDockBar
from .menus import LHM_RELEASES_URL, _cleanup_menu_children, _make_tray_icon, populate_context_menu
from .modules import (
    BatteryModuleBody,
    CpuModuleBody,
    DiskBreakdownModuleBody,
    GpuModuleBody,
    MemoryModuleBody,
    NetworkModuleBody,
    PackagesModuleBody,
    StorageIoModuleBody,
    ThermalsModuleBody,
    TopProcessesDccModuleBody,
)
from .shell_painter import (
    _CrtBootOverlay,
    build_static_shell_pixmap,
    load_bg_image,
    paint_reactive_aura,
    paint_top_comet,
)
from .widgets import (
    CautionBanner,
    CommandPaletteOverlay,
    DesignHeroBanner,
    HelpOverlay,
    OpacityBar,
    SessionPeakStrip,
    TerminalCursor,
    TerminalSection,
    mono_font,
    schedule_once,
)

__all__ = [
    "IS_LINUX",
    "IS_MACOS",
    "IS_WINDOWS",
    "LHM_RELEASES_URL",
    "QApplication",
    "QInputDialog",
    "QMessageBox",
    "QSystemTrayIcon",
    "RigbayWindow",
    "_CrtBootOverlay",
    "_flags_for_mode",
    "_format_uptime",
    "_make_tray_icon",
    "is_wayland_platform",
    "open_url",
    "set_kwin_blur",
    "set_windows_dwm_blur",
    "set_x11_window_opacity",
]

_LOG = logging.getLogger(__name__)


def _format_uptime(seconds: float) -> str:
    mins = int(seconds // 60)
    days, rem = divmod(mins, 1440)
    hours, mins = divmod(rem, 60)
    if days > 0:
        return f"UP {days}d{hours:02d}h"
    return f"UP {hours}h{mins:02d}m"


def _flags_for_mode(mode: str, ghost: bool = False) -> Qt.WindowType:
    flags = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
    if mode == "top":
        flags |= Qt.WindowType.WindowStaysOnTopHint
    elif mode == "desktop":
        flags |= Qt.WindowType.WindowStaysOnBottomHint
    if ghost:
        flags |= Qt.WindowType.WindowTransparentForInput
    return flags


def _safe_win_id(widget: QWidget) -> int:
    try:
        return int(widget.winId())
    except (RuntimeError, ValueError, TypeError) as exc:
        _LOG.debug("winId lookup failed: %s", exc)
        return 0


_PALETTE_SIMPLE_ACTS: dict[str, Callable[[RigbayWindow], Any]] = {
    "act:bar": lambda w: w.toggle_dock_mode(),
    "act:peaks": lambda w: w.toggle_peaks(),
    "act:copy_peaks": lambda w: w.copy_peak_report(),
    "act:reset_peaks": lambda w: w.reset_peaks(),
    "act:reclaim": lambda w: w._jump_to_reclaim(),
    "act:procs_ram": lambda w: w._jump_to_processes("ram"),
    "act:procs_vram": lambda w: w._jump_to_processes("vram"),
    "act:procs_cpu": lambda w: w._jump_to_processes("cpu"),
    "act:cpu_htop": lambda w: w._select_cpu_view("htop"),
    "act:cpu_heat": lambda w: w._select_cpu_view("heat"),
    "act:cpu_eq": lambda w: w._select_cpu_view("eq"),
    "act:auto_profile": lambda w: w.toggle_auto_profile(),
    "act:aura": lambda w: w.toggle_reactive_aura(),
    "act:tray": lambda w: w.toggle_tray(),
    "act:trans_off": lambda w: w.set_opacity_mode("off"),
    "act:trans_glass": lambda w: w._activate_glass_from_palette(),
    "act:bg_choose": lambda w: w.choose_background_image(),
    "act:bg_clear": lambda w: w.set_background_image(""),
    "act:bg_blur": lambda w: w.toggle_background_blur(),
    "act:llm_key": lambda w: w.set_llm_api_key_prompt(),
    "act:win_lhm": lambda w: w.show_windows_lhm_setup(),
    "act:help": lambda w: w.toggle_help_overlay(),
}


class RigbayWindow(QWidget):
    """
    Auto-generated, collapsible modular HUD supporting 8 architectural UI Designs
    + independent palettes + clean Off/Glass/Window transparency + custom backdrops.
    """

    def __init__(self, config: RigbayConfig) -> None:
        super().__init__(None, _flags_for_mode(config.window_mode, ghost=False))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setWindowTitle("Rigbay")
        self.setMinimumSize(360, 180)

        self._init_window_state(config)
        self._init_collectors_and_profile(config)
        self._build_root_layout()
        self._init_dock_and_overlays()

        self._restore_geometry()
        self._sync_mode_buttons()
        self._sync_scope_intervals()
        self._apply_design_and_theme()
        self._apply_transparency()
        self._setup_shortcuts()
        if self._cfg.show_tray:
            self._setup_tray()

        self._init_timers()
        self.tick()
        if self._cfg.auto_fit:
            schedule_once(self, 30, self.fit_height_to_content)

    def _init_window_state(self, config: RigbayConfig) -> None:
        self._cfg = config
        self._design: UIDesignSpec = get_design(config.design)
        self._palette: ThemePalette = get_theme(config.palette, config.accent_override, config.design)
        self._drag_offset: QPoint | None = None
        self._ghost_mode = False
        self._quitting = False
        self._workers_shutdown = False
        self._was_ever_shown = False
        self._is_hidden_throttled = False
        self._x11_applied_op: tuple[int, float] | None = None
        self._x11_applied_blur: tuple[int, bool, int, int] | None = None
        self._dwm_applied_blur: tuple[int, bool] | None = None
        self._tray: QSystemTrayIcon | None = None
        self._tray_menu: QMenu | None = None
        self._tray_retry_count = 0
        self._last_sample: (
            tuple[
                list[GpuMetrics],
                SystemSnapshot,
                StorageSnapshot,
                NetworkSnapshot,
                LlmMetrics | None,
                ProcessDccSnapshot | None,
            ]
            | None
        ) = None
        self._x11_diag: X11DiagInfo | None = None
        self._bg_img_path_loaded = ""
        self._bg_img_mtime = 0.0
        self._bg_img_raw: QImage | None = None
        self._shell_cache_key: tuple | None = None
        self._shell_cache_pm: QPixmap | None = None
        self._in_auto_fit = False
        self._auto_fit_target_h: int | None = None

        self._start_ts = time.monotonic()
        self._last_anim_ts = self._start_ts
        self._beam_pos = 0.2
        self._boot_played = False
        self._live_tok_s = 0.0
        self._thermal_aura = 0.0

        self._auto_active_workload = "IDLE"
        self._auto_pending_workload = "IDLE"
        self._auto_pending_ticks = 0
        self._auto_saved_baseline: dict | None = None
        self._auto_profile_paused = False

    def _init_collectors_and_profile(self, config: RigbayConfig) -> None:
        self._gpu_col = GpuCollector()
        self._sys_col = SystemCollector(scan_processes=False)
        self._sto_col = StorageCollector()
        self._net_col = NetworkCollector()
        is_offscreen = os.environ.get("QT_QPA_PLATFORM", "").lower() in ("offscreen", "minimal")
        self._proc_col = ProcessDccCollector(poll_interval_s=2.0, scan_caches=not is_offscreen)
        self._peak_tracker = SessionPeakTracker()
        self._llm_col = LlmCollector(
            endpoint=config.llm_endpoint,
            api_key=config.llm_api_key,
            auto_start=not is_offscreen,
        )
        self._llm_override: LlmMetrics | None = None
        self._caution_override: tuple[list[str], str] | None = None
        self._proc_override: ProcessDccSnapshot | None = None
        self._profile: HardwareProfile = probe_hardware(
            self._gpu_col, self._sys_col, self._sto_col, self._net_col
        )

        self._specs: dict[str, ModuleSpec] = {}
        self._sections: dict[str, TerminalSection] = {}
        self._gpu_bodies: dict[int, GpuModuleBody] = {}
        self._cpu_body: CpuModuleBody | None = None
        self._thermals_body: ThermalsModuleBody | None = None
        self._memory_body: MemoryModuleBody | None = None
        self._battery_body: BatteryModuleBody | None = None
        self._storage_body: StorageIoModuleBody | None = None
        self._network_body: NetworkModuleBody | None = None
        self._processes_body: TopProcessesDccModuleBody | None = None
        self._diskmap_body: DiskBreakdownModuleBody | None = None
        self._packages_body: PackagesModuleBody | None = None
        self._view_btns: dict[str, QPushButton] = {}

    def _build_root_layout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(11, 11, 11, 8)
        root.setSpacing(5)

        self._hero = DesignHeroBanner(
            self._palette, self._design, self, thresholds=self._cfg.thresholds()
        )
        root.addWidget(self._hero)
        root.addLayout(self._build_header_bar())

        self._host_meta = QLabel("")
        self._host_meta.setFont(mono_font(8))
        self._host_meta.setMinimumWidth(0)
        root.addWidget(self._host_meta)

        self._caution = CautionBanner(self._palette, self)
        self._caution.clicked.connect(self._jump_to_module)
        self._caution.dismissed.connect(self._on_caution_vis_changed)
        root.addWidget(self._caution)

        self._peak_strip = SessionPeakStrip(self._palette, self)
        self._peak_strip.copy_requested.connect(self.copy_peak_report)
        self._peak_strip.reset_requested.connect(self.reset_peaks)
        self._peak_strip.setVisible(self._cfg.show_peaks)
        root.addWidget(self._peak_strip)

        self._views_bar = QHBoxLayout()
        self._views_bar.setContentsMargins(0, 0, 0, 0)
        self._views_bar.setSpacing(4)
        self._views_wrap = QWidget()
        self._views_wrap.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._views_wrap.setLayout(self._views_bar)
        root.addWidget(self._views_wrap)

        root.addWidget(self._build_scroll_area(), 1)
        self._build_hardware_modules()
        self._rebuild_views_bar()
        root.addLayout(self._build_footer_bar())

    def _build_header_bar(self) -> QHBoxLayout:
        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        self._glyph = QLabel(self._design.brand_glyph)
        self._glyph.setFont(mono_font(9, bold=True))
        self._brand = QLabel("RIGBAY")
        self._brand.setFont(mono_font(10, bold=True))
        self._cursor = TerminalCursor(self._palette)
        hdr.addWidget(self._glyph)
        hdr.addWidget(self._brand)
        hdr.addWidget(self._cursor)
        hdr.addStretch(1)

        self._btn_design = QPushButton("UI")
        self._btn_design.setFixedHeight(21)
        self._btn_design.setToolTip("Switch UI Design (8 architectural styles — Shortcut: D)")
        self._btn_design.clicked.connect(self.cycle_design)

        self._btn_bar = QPushButton("BAR")
        self._btn_bar.setFixedHeight(21)
        self._btn_bar.setToolTip("Collapse into slim 42px Edge Dock ticker bar (Shortcut: B)")
        self._btn_bar.clicked.connect(lambda: self.set_dock_mode(True))

        self._btn_mode = QPushButton("TOP")
        self._btn_mode.setFixedHeight(21)
        self._btn_mode.setToolTip("Window Position: Always on Top / Floating / Pin to Desktop (Shortcut: T)")
        self._btn_mode.clicked.connect(self.cycle_window_mode)

        self._btn_lock = QPushButton("MOV")
        self._btn_lock.setCheckable(True)
        self._btn_lock.setChecked(self._cfg.locked)
        self._btn_lock.setFixedHeight(21)
        self._btn_lock.setToolTip("Lock / Unlock drag movement (Shortcut: L)")
        self._btn_lock.clicked.connect(self.toggle_lock)

        self._opacity_bar = OpacityBar(self._palette, self._cfg.opacity, self)
        self._opacity_bar.opacity_changed.connect(self.set_opacity)

        self._btn_close = QPushButton("×")
        self._btn_close.setFixedSize(21, 21)
        self._btn_close.setToolTip("Hide to tray / Quit")
        self._btn_close.clicked.connect(self._on_close_button)

        for b in (self._btn_design, self._btn_bar, self._btn_mode, self._btn_lock, self._opacity_bar, self._btn_close):
            hdr.addWidget(b)
        return hdr

    def _build_scroll_area(self) -> QScrollArea:
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        vp = self._scroll.viewport()
        if vp is not None:
            vp.setAutoFillBackground(False)
            vp.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._stack_host = QWidget()
        self._stack_host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._stack_host.setAutoFillBackground(False)
        self._modules_lay = QVBoxLayout(self._stack_host)
        self._modules_lay.setContentsMargins(0, 0, 3, 2)
        self._modules_lay.setSpacing(5)
        self._scroll.setWidget(self._stack_host)
        return self._scroll

    def _build_footer_bar(self) -> QHBoxLayout:
        foot = QHBoxLayout()
        foot.setContentsMargins(2, 0, 0, 0)
        foot.setSpacing(6)
        self._foot_left = QLabel("")
        self._foot_left.setFont(mono_font(8))
        self._foot_right = QLabel("")
        self._foot_right.setFont(mono_font(8))
        self._grip = QSizeGrip(self)
        self._grip.setFixedSize(12, 12)
        self._grip.setStyleSheet("QSizeGrip { background: transparent; image: none; width: 12px; height: 12px; }")
        foot.addWidget(self._foot_left)
        foot.addStretch(1)
        foot.addWidget(self._foot_right)
        foot.addWidget(self._grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        return foot

    def _init_dock_and_overlays(self) -> None:
        self._dock_bar = EdgeDockBar(
            self._palette,
            self._design,
            _flags_for_mode(self._cfg.window_mode, self._ghost_mode),
            edge=self._cfg.dock_edge,
            thresholds=self._cfg.thresholds(),
        )
        self._dock_bar.set_locked(self._cfg.locked)
        self._dock_bar.restore_full_requested.connect(lambda: self.set_dock_mode(False))
        self._dock_bar.module_clicked.connect(self._restore_and_focus_module)
        self._dock_bar.edge_toggle_requested.connect(self.toggle_dock_edge)
        self._dock_bar.design_cycle_requested.connect(self.cycle_design)
        self._dock_bar.context_menu_requested.connect(self._show_popup_menu)
        self._dock_bar.close_requested.connect(self._on_close_button)
        self._dock_bar.visibility_changed.connect(lambda _v: self._sync_hidden_state())

        self._boot_overlay = _CrtBootOverlay(self._palette, self)
        self._cmd_palette = CommandPaletteOverlay(self._palette, self)
        self._cmd_palette.command_chosen.connect(self._execute_palette_command)
        self._help_overlay = HelpOverlay(self._palette, self)
        self._refresh_command_palette()

    def _init_timers(self) -> None:
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.tick)
        self._timer.start(self._cfg.refresh_ms)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._on_anim_frame)
        if self._cfg.animations:
            self._anim_timer.start()

        self._save_debounce_timer = QTimer(self)
        self._save_debounce_timer.setSingleShot(True)
        self._save_debounce_timer.setInterval(350)
        self._save_debounce_timer.timeout.connect(self._flush_debounced_save)

    # ---------------- Hardware Auto-Generation ----------------

    def _create_module_body(
        self, spec: ModuleSpec, pal: ThemePalette, hist: int, thr: AlertThresholds
    ) -> QWidget | None:
        if spec.kind == "gpu":
            gb = GpuModuleBody(pal, history_points=hist, thresholds=thr)
            gb.llm_api_key_requested.connect(self.set_llm_api_key_prompt)
            gb.processes_requested.connect(lambda: self._jump_to_processes("vram"))
            self._gpu_bodies[spec.gpu_index] = gb
            return gb
        if spec.kind == "cpu":
            self._cpu_body = CpuModuleBody(pal, history_points=hist, view_mode=self._cfg.cpu_view, thresholds=thr)
            self._cpu_body.view_mode_changed.connect(self.set_cpu_view)
            return self._cpu_body
        if spec.kind == "thermals":
            self._thermals_body = ThermalsModuleBody(pal, thresholds=thr)
            return self._thermals_body
        if spec.kind == "memory":
            self._memory_body = MemoryModuleBody(pal, has_swap=self._profile.has_swap, thresholds=thr)
            return self._memory_body
        if spec.kind == "battery":
            self._battery_body = BatteryModuleBody(pal)
            return self._battery_body
        if spec.kind == "storage":
            self._storage_body = StorageIoModuleBody(pal, history_points=hist, thresholds=thr)
            self._storage_body.mount_clicked.connect(self._jump_to_mount)
            return self._storage_body
        if spec.kind == "network":
            self._network_body = NetworkModuleBody(pal, history_points=hist)
            return self._network_body
        if spec.kind == "processes":
            self._processes_body = TopProcessesDccModuleBody(pal)
            self._processes_body.reclaim_requested.connect(self._jump_to_reclaim)
            return self._processes_body
        if spec.kind == "diskmap":
            self._diskmap_body = DiskBreakdownModuleBody(pal)
            return self._diskmap_body
        if spec.kind == "packages":
            self._packages_body = PackagesModuleBody(pal, sources=self._profile.pkg_sources)
            return self._packages_body
        return None

    def _wire_lazy_module(self, spec: ModuleSpec, sec: TerminalSection, exp: bool) -> None:
        if spec.kind == "diskmap" and self._diskmap_body is not None:
            sec.set_summary("HOTSPOTS & FOLDERS")
            self._diskmap_body.summary_changed.connect(lambda txt, s=sec: s.set_summary(txt))
            if exp:
                self._diskmap_body.ensure_loaded()
        elif spec.kind == "packages" and self._packages_body is not None:
            uniq_srcs = list(dict.fromkeys(k.split("-")[0].upper() for k in self._profile.pkg_sources))
            sec.set_summary(" · ".join(uniq_srcs[:4]))
            self._packages_body.summary_changed.connect(lambda txt, s=sec: s.set_summary(txt))
            if exp:
                self._packages_body.ensure_loaded()

    def _build_hardware_modules(self) -> None:
        pal, des = self._palette, self._design
        hist = self._cfg.history_points
        thr = self._cfg.thresholds()
        hidden = set(self._cfg.hidden_modules)
        preset_map = self._all_views().get(self._cfg.active_view, {})

        for spec in self._profile.modules:
            self._specs[spec.id] = spec
            body = self._create_module_body(spec, pal, hist, thr)
            if body is None:
                continue
            if spec.id in self._cfg.expanded:
                exp = bool(self._cfg.expanded[spec.id])
            elif spec.id in preset_map:
                exp = bool(preset_map[spec.id])
            else:
                exp = spec.default_expanded

            sec = TerminalSection(spec.id, spec.code, spec.title, body, pal, design=des, expanded=exp)
            sec.toggled.connect(self._on_section_toggled)
            sec.animation_finished.connect(self._on_section_anim_done)
            sec.context_requested.connect(self._on_section_context)
            self._wire_lazy_module(spec, sec, exp)
            if spec.id in hidden:
                sec.setVisible(False)
            self._sections[spec.id] = sec
            self._modules_lay.addWidget(sec)

        self._modules_lay.addStretch(1)

    # ---------------- Auto-Fit Height ----------------

    def fit_height_to_content(self) -> None:
        if not self._cfg.auto_fit:
            return
        content_h = 8
        visible_count = 0
        for sec in self._sections.values():
            if sec.isHidden():
                continue
            visible_count += 1
            content_h += sec.sizeHint().height() if sec.is_expanded else 25
        content_h += max(0, visible_count - 1) * 5
        caution_h = (self._caution.height() + 5) if not self._caution.isHidden() else 0
        peaks_h = (self._peak_strip.height() + 5) if not self._peak_strip.isHidden() else 0
        desired = content_h + self._hero.height() + caution_h + peaks_h + 126

        max_h = 980
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            max_h = max(320, screen.availableGeometry().height() - 56)

        target_h = max(195, min(max_h, desired))
        if abs(target_h - self.height()) <= 6:
            return
        self._in_auto_fit = True
        self._auto_fit_target_h = target_h
        try:
            self.resize(self.width(), target_h)
        finally:
            self._in_auto_fit = False

    def _on_section_anim_done(self) -> None:
        if self._cfg.auto_fit:
            self.fit_height_to_content()

    # ---------------- Custom Views & Modules ----------------

    def _all_views(self) -> dict[str, dict[str, bool]]:
        combined = dict(self._profile.preset_views)
        combined.update(self._cfg.custom_views)
        return combined

    def _rebuild_views_bar(self) -> None:
        while self._views_bar.count():
            it = self._views_bar.takeAt(0)
            if it is None:
                continue
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._view_btns.clear()

        lbl = QLabel("VIEW:")
        lbl.setFont(mono_font(8, bold=True))
        lbl.setStyleSheet(f"color: {self._palette.text_muted}; background: transparent;")
        self._views_bar.addWidget(lbl)

        for name in self._all_views().keys():
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setChecked(name == self._cfg.active_view)
            btn.setFixedHeight(20)
            is_custom = name in self._cfg.custom_views
            btn.setToolTip(f"Custom view '{name}' (right-click to delete)" if is_custom else f"Preset view '{name}'")
            btn.clicked.connect(lambda _c, n=name: self.apply_view(n))
            if is_custom:
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, n=name, b=btn: self._custom_view_menu(n, b.mapToGlobal(pos))
                )
            self._view_btns[name] = btn
            self._views_bar.addWidget(btn)

        self._views_bar.addStretch(1)
        for cap, tip, slot in (
            ("+SAVE", "Save current expand/collapse layout as a custom view", self.save_custom_view_prompt),
            ("±ALL", "Expand All / Collapse All sections (Shortcut: E)", self.toggle_expand_all),
        ):
            b = QPushButton(cap)
            b.setFixedHeight(20)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            self._views_bar.addWidget(b)

    def _custom_view_menu(self, name: str, global_pos: QPoint) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(build_stylesheet(self._palette, self._design))
        menu.addAction(f"Delete Custom View '{name}'", lambda: self.delete_custom_view(name))
        menu.exec(global_pos)
        menu.deleteLater()

    def apply_view(self, name: str, animate: bool | None = None, persist: bool = True) -> None:
        if not self._apply_view_state(name, animate=animate):
            return
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._clear_cli_baseline("active_view", "expanded")
            self._cfg.save()
        self._rebuild_tray_menu()

    def _apply_view_state(self, name: str, animate: bool | None = None) -> bool:
        views = self._all_views()
        if name not in views:
            return False
        use_anim = self._cfg.animations if animate is None else animate
        mapping = views[name]
        self._cfg.active_view = name
        self._cfg.expanded = {}
        for mid, sec in self._sections.items():
            target = bool(mapping.get(mid, False))
            sec.set_expanded(target, animate=use_anim, emit_signal=False)
            self._cfg.expanded[mid] = target
            if target:
                self._trigger_lazy_load(mid)
        for vname, btn in self._view_btns.items():
            btn.setChecked(vname == name)
        if not use_anim and self._cfg.auto_fit:
            self.fit_height_to_content()
        return True

    def save_custom_view(self, name: str) -> None:
        clean = name.strip().upper()[:10]
        if not clean:
            return
        state = {mid: sec.is_expanded for mid, sec in self._sections.items() if not sec.isHidden()}
        self._cfg.custom_views[clean] = state
        self._cfg.active_view = clean
        self._cfg.save()
        self._rebuild_views_bar()
        self._rebuild_tray_menu()

    def save_custom_view_prompt(self) -> None:
        name, ok = QInputDialog.getText(self, "Save Custom View", "Custom view name (e.g. WORK, BENCH, STREAM):")
        if ok and name.strip():
            self.save_custom_view(name)

    def delete_custom_view(self, name: str) -> None:
        if name not in self._cfg.custom_views:
            return
        del self._cfg.custom_views[name]
        if self._cfg.active_view == name:
            self._cfg.active_view = "CUSTOM"
        self._cfg.save()
        self._rebuild_views_bar()
        self._rebuild_tray_menu()

    def toggle_expand_all(self) -> None:
        visible = [s for s in self._sections.values() if not s.isHidden()]
        self.set_all_expanded(any(not s.is_expanded for s in visible))

    def set_all_expanded(self, expanded: bool) -> None:
        self._cfg.active_view = "ALL" if expanded else "MINI"
        for mid, sec in self._sections.items():
            if sec.isHidden():
                continue
            sec.set_expanded(expanded, animate=self._cfg.animations, emit_signal=False)
            self._cfg.expanded[mid] = expanded
            if expanded:
                self._trigger_lazy_load(mid)
        for vname, btn in self._view_btns.items():
            btn.setChecked(vname == self._cfg.active_view)
        if not self._cfg.animations and self._cfg.auto_fit:
            self.fit_height_to_content()
        self._cfg.save()

    def set_module_visible(self, module_id: str, visible: bool) -> None:
        sec = self._sections.get(module_id)
        if sec is None:
            return
        sec.setVisible(visible)
        hidden = set(self._cfg.hidden_modules)
        if visible:
            hidden.discard(module_id)
        else:
            hidden.add(module_id)
        self._cfg.hidden_modules = sorted(hidden)
        if self._cfg.auto_fit:
            self.fit_height_to_content()
        self._cfg.save()
        self._rebuild_tray_menu()

    def _trigger_lazy_load(self, module_id: str) -> None:
        if module_id == "diskmap" and self._diskmap_body is not None:
            self._diskmap_body.ensure_loaded()
        elif module_id == "packages" and self._packages_body is not None:
            self._packages_body.ensure_loaded()

    def _on_section_toggled(self, module_id: str, expanded: bool) -> None:
        self._cfg.expanded[module_id] = expanded
        self._cfg.active_view = "CUSTOM"
        for btn in self._view_btns.values():
            btn.setChecked(False)
        if expanded:
            self._trigger_lazy_load(module_id)
        if not self._cfg.animations and self._cfg.auto_fit:
            self.fit_height_to_content()
        self._cfg.save()

    def _on_section_context(self, module_id: str, global_pt: QPointF) -> None:
        sec = self._sections.get(module_id)
        if sec is None:
            return
        menu = QMenu(self)
        menu.setStyleSheet(build_stylesheet(self._palette, self._design))
        menu.addAction("Collapse Section" if sec.is_expanded else "Expand Section", sec.toggle)
        menu.addAction("Hide Module", lambda: self.set_module_visible(module_id, False))
        menu.addSeparator()
        menu.addAction("Expand All", lambda: self.set_all_expanded(True))
        menu.addAction("Collapse All (Mini)", lambda: self.set_all_expanded(False))
        menu.addAction("Save Current Layout…", self.save_custom_view_prompt)
        menu.exec(global_pt.toPoint())
        menu.deleteLater()

    def _jump_to_mount(self, mountpoint: str) -> None:
        sec = self._sections.get("diskmap")
        if sec is None or self._diskmap_body is None:
            return
        if sec.isHidden():
            self.set_module_visible("diskmap", True)
        sec.set_expanded(True, animate=self._cfg.animations)
        self._diskmap_body.explore_path(mountpoint)

    def _jump_to_reclaim(self) -> None:
        sec = self._sections.get("diskmap")
        if sec is None or self._diskmap_body is None:
            return
        if sec.isHidden():
            self.set_module_visible("diskmap", True)
        sec.set_expanded(True, animate=self._cfg.animations)
        self._diskmap_body.show_reclaimable()
        self._scroll.ensureWidgetVisible(sec, 0, 12)

    def _jump_to_processes(self, sort_mode: str = "ram") -> None:
        sec = self._sections.get("processes")
        if sec is None or self._processes_body is None:
            return
        if sec.isHidden():
            self.set_module_visible("processes", True)
        sec.set_expanded(True, animate=self._cfg.animations)
        self._processes_body.set_sort_mode(sort_mode)
        self._scroll.ensureWidgetVisible(sec, 0, 12)

    def set_llm_api_key_prompt(self) -> None:
        detected_ep = ""
        if self._last_sample is not None and self._last_sample[4] is not None and self._last_sample[4].endpoint:
            raw_ep = self._last_sample[4].endpoint.strip()
            detected_ep = raw_ep if raw_ep.startswith(("http://", "https://")) else f"http://{raw_ep}"
        default_ep = self._cfg.llm_endpoint or detected_ep or "http://127.0.0.1:8080"
        ep, ep_ok = QInputDialog.getText(
            self,
            "Local LLM Endpoint",
            "Explicit endpoint URL to authorize (scheme://host:port; blank = no auth):",
            text=default_ep,
        )
        if not ep_ok:
            return
        ep_raw = ep.strip()
        if not ep_raw:
            self._save_llm_creds("", "")
            return
        ep_clean = _normalize_explicit_endpoint(ep_raw)
        if not ep_clean:
            QMessageBox.warning(
                self,
                "Invalid LLM Endpoint",
                "Endpoint must be a valid http:// or https:// URL (e.g. http://127.0.0.1:8080).",
            )
            return
        key, ok = QInputDialog.getText(
            self,
            "Local LLM API Key",
            f"Bearer API key for {ep_clean} (blank = clear key):",
            echo=QLineEdit.EchoMode.Password,
            text="",
        )
        if ok:
            self._save_llm_creds(ep_clean, key.strip())

    def _save_llm_creds(self, endpoint: str, api_key: str) -> None:
        self._cfg.llm_endpoint = endpoint
        self._cfg.llm_api_key = api_key
        self._cfg.clamp()
        self._llm_col.configure(self._cfg.llm_endpoint, self._cfg.llm_api_key)
        self._cfg.save()

    def show_windows_lhm_setup(self) -> None:
        """Show quick 3-step setup guide for optional Windows CPU/board/NVMe temps & fans via LibreHardwareMonitor."""
        box = QMessageBox(self)
        box.setWindowTitle("Windows Temps & Fans Setup (LibreHardwareMonitor)")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText("Unlock CPU, motherboard, NVMe temperatures, and fan RPMs on Windows:")
        box.setInformativeText(
            "1. Download & extract LibreHardwareMonitor from GitHub Releases\n"
            "2. Run LibreHardwareMonitor and enable:\n"
            "   Options → Remote Web Server → Run  (default port 8085)\n"
            "3. CPU temp appears automatically; restart Rigbay to add the Thermals & Fans bay.\n\n"
            f"Download: {LHM_RELEASES_URL}"
        )
        btn_open = box.addButton("Open LibreHardwareMonitor Releases", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is btn_open:
            open_url(LHM_RELEASES_URL)

    # ---------------- Session Benchmark Peak-Hold Strip (P) ----------------

    def set_cpu_view(self, mode: str) -> None:
        if mode not in ("htop", "heat", "eq"):
            return
        self._cfg.cpu_view = mode
        if self._cpu_body is not None:
            self._cpu_body.set_view_mode(mode, emit_signal=False)
        if self._cfg.auto_fit:
            schedule_once(self, 15, self.fit_height_to_content)
        self._cfg.save()
        self._rebuild_tray_menu()

    def toggle_peaks(self) -> None:
        self._cfg.show_peaks = not self._cfg.show_peaks
        self._peak_strip.setVisible(self._cfg.show_peaks)
        if self._cfg.auto_fit:
            self.fit_height_to_content()
        self._cfg.save()
        self._rebuild_tray_menu()

    def reset_peaks(self) -> None:
        self._peak_tracker.reset()
        self._peak_strip.set_summary(self._peak_tracker.summary_line())

    def copy_peak_report(self) -> str:
        report = self._peak_tracker.to_markdown_report(self._profile.hostname, self._profile.summary_tag)
        cb = QApplication.clipboard()
        if cb:
            cb.setText(report)
        self._peak_strip.flash_copied()
        return report

    # ---------------- Magnetic Multi-Monitor Snapping ----------------

    def snap_to_corner(self, corner: str, screen_index: int | None = None) -> None:
        """Snap HUD cleanly to 'tl' | 'tr' | 'bl' | 'br' on current or chosen monitor with 8px margin."""
        screens = QApplication.screens()
        scr: QScreen | None
        if screen_index is not None and 0 <= screen_index < len(screens):
            scr = screens[screen_index]
        else:
            scr = self.screen() or QApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.availableGeometry()
        margin = 8
        w, h = self.width(), self.height()
        coords = {
            "tl": (geo.left() + margin, geo.top() + margin),
            "bl": (geo.left() + margin, geo.bottom() - h - margin),
            "br": (geo.right() - w - margin, geo.bottom() - h - margin),
        }
        nx, ny = coords.get(corner, (geo.right() - w - margin, geo.top() + margin))
        if not is_wayland_platform():
            self.move(nx, ny)
            self._cfg.x = nx
            self._cfg.y = ny
            self._cfg.save()

    def _apply_magnetic_snap(self, pt: QPoint) -> QPoint:
        if not self._cfg.magnetic_snap:
            return pt
        cx, cy = pt.x() + self.width() // 2, pt.y() + self.height() // 2
        target_scr = next((s for s in QApplication.screens() if s.geometry().contains(cx, cy)), None)
        if target_scr is None:
            target_scr = self.screen() or QApplication.primaryScreen()
        if target_scr is None:
            return pt
        geo = target_scr.availableGeometry()
        margin, thresh = 8, 16
        nx, ny = pt.x(), pt.y()
        if abs(nx - (geo.left() + margin)) <= thresh:
            nx = geo.left() + margin
        elif abs((nx + self.width()) - (geo.right() - margin)) <= thresh:
            nx = geo.right() - self.width() - margin
        if abs(ny - (geo.top() + margin)) <= thresh:
            ny = geo.top() + margin
        elif abs((ny + self.height()) - (geo.bottom() - margin)) <= thresh:
            ny = geo.bottom() - self.height() - margin
        return QPoint(nx, ny)

    def toggle_magnetic_snap(self) -> None:
        self._cfg.magnetic_snap = not self._cfg.magnetic_snap
        self._cfg.save()
        self._rebuild_tray_menu()

    def toggle_reactive_aura(self) -> None:
        self._cfg.reactive_aura = not self._cfg.reactive_aura
        self._cfg.save()
        self._rebuild_tray_menu()
        self.update()

    def toggle_auto_profile(self) -> None:
        self._cfg.auto_profile = not self._cfg.auto_profile
        self._auto_profile_paused = False
        self._auto_active_workload = "IDLE"
        self._auto_pending_workload = "IDLE"
        self._auto_pending_ticks = 0
        if not self._cfg.auto_profile and self._auto_saved_baseline is not None:
            base = self._auto_saved_baseline
            self._auto_saved_baseline = None
            self._apply_profile_spec(
                str(base.get("active_profile", "")),
                base,
                animate=False,
                persist=False,
                expanded_override=base.get("expanded"),
            )
        else:
            self._auto_saved_baseline = None
        self._cfg.save()
        self._rebuild_tray_menu()

    def _pause_auto_profile_on_manual_tweak(self) -> None:
        if self._cfg.auto_profile:
            self._auto_profile_paused = True
            self._auto_saved_baseline = None

    def _clear_cli_baseline(self, *keys: str) -> None:
        cli_base = getattr(self._cfg, "_cli_baseline", None)
        if isinstance(cli_base, dict):
            for k in keys:
                cli_base.pop(k, None)

    # ---------------- Fuzzy Command Palette (/ or Ctrl+K) & Help (?) ----------------

    def _refresh_command_palette(self) -> None:
        cmds: list[tuple[str, str, str]] = []
        for did in DESIGN_ORDER:
            d = get_design(did)
            cmds.append((f"design:{did}", f"UI Design → {d.name}", f"design ui theme {did} {d.subtitle}"))
        for pname, pspec in self.all_profiles().items():
            cmds.append((f"profile:{pname}", f"Profile → {pname}", f"profile preset {pspec.get('description', '')}"))
        for pid in PALETTE_ORDER:
            p = get_theme(pid, self._cfg.accent_override, self._cfg.design)
            cmds.append((f"palette:{pid}", f"Palette → {p.name}", f"color palette {pid}"))
        for vname in self._all_views().keys():
            cmds.append((f"view:{vname}", f"View → {vname}", f"view layout {vname}"))
        cmds.extend(
            [
                ("act:bar", "Toggle Slim 42px Edge Dock Bar (B)", "bar dock ticker slim horizontal"),
                ("act:peaks", "Toggle Session Benchmark Peak-Hold Strip (P)", "peaks benchmark highs lows"),
                ("act:copy_peaks", "Copy Session Peak Markdown Report", "copy report markdown benchmark"),
                ("act:reset_peaks", "Reset Session Peaks", "reset clear peaks"),
                ("act:reclaim", "Open Reclaimable Space & DCC Cache Advisor", "reclaim clean nuke houdini cache kernels"),
                ("act:procs_ram", "Open Top Processes & DCC (Sort: RAM)", "processes top dcc nuke houdini unreal ram"),
                ("act:procs_vram", "Open Top Processes & DCC (Sort: VRAM)", "processes vram gpu"),
                ("act:procs_cpu", "Open Top Processes & DCC (Sort: CPU)", "processes cpu shaders"),
                ("act:cpu_htop", "CPU Cores → htop Multi-Column Bars", "cpu core htop bars usr sys iowait"),
                ("act:cpu_heat", "CPU Cores → High-Core Heatmap Grid (up to 256T+)", "cpu core heatmap threadripper epyc high core"),
                ("act:cpu_eq", "CPU Cores → Compact Spectrum Equalizer", "cpu core eq equalizer"),
                ("act:snap_tr", "Snap Window → Top-Right", "snap position corner tr top right"),
                ("act:snap_tl", "Snap Window → Top-Left", "snap position corner tl top left"),
                ("act:snap_br", "Snap Window → Bottom-Right", "snap position corner br bottom right"),
                ("act:snap_bl", "Snap Window → Bottom-Left", "snap position corner bl bottom left"),
                ("act:auto_profile", "Toggle Workload Auto-Profile Switching", "auto profile game dcc llm"),
                ("act:aura", "Toggle Reactive Telemetry Aura", "aura glow beam thermal"),
                ("act:tray", "Toggle System Tray Icon", "tray icon systray minimize"),
                ("act:trans_off", "Transparency → Off (100% Solid Opaque)", "transparency off solid opaque disable"),
                ("act:trans_glass", "Transparency → Glass (Per-Pixel Translucent)", "transparency glass translucent on enable"),
                ("act:bg_choose", "Background Image → Choose Image File…", "background wallpaper image terminator backdrop"),
                ("act:bg_clear", "Background Image → Clear Custom Image", "background clear remove image"),
                ("act:bg_blur", "Background Image → Toggle Soft Readability Blur", "background blur readability noise"),
                ("bg_preset:none", "Backdrop Texture → None (Clean Glass)", "background texture none clean"),
                ("bg_preset:blueprint", "Backdrop Texture → Subtle Blueprint Grid", "background texture blueprint grid"),
                ("bg_preset:hexmesh", "Backdrop Texture → Subtle NERV Hex Mesh", "background texture hex mesh"),
                ("bg_preset:starfield", "Backdrop Texture → Subtle Starfield Dust", "background texture starfield space"),
                ("bg_preset:topo", "Backdrop Texture → Subtle Topo Contours", "background texture topo contours"),
                ("act:llm_key", "Set Local LLM API Key…", "llm api key llama-swap vllm"),
                ("act:help", "Show Keybindings & DCC/LLM Help (?)", "help shortcuts keys"),
            ]
        )
        if IS_WINDOWS:
            cmds.append(
                (
                    "act:win_lhm",
                    "Windows Temps & Fans Setup (LibreHardwareMonitor)…",
                    "windows temp fan librehardwaremonitor lhm sensor setup download",
                )
            )
        self._cmd_palette.set_commands(cmds)

    def open_command_palette(self) -> None:
        self._help_overlay.setVisible(False)
        self._refresh_command_palette()
        self._cmd_palette.open_palette()

    def toggle_help_overlay(self) -> None:
        self._cmd_palette.close_palette()
        self._help_overlay.toggle_help()

    def _activate_glass_from_palette(self) -> None:
        self.set_opacity_mode("glass")
        if self._cfg.opacity >= 0.99:
            self.set_opacity(0.78)

    def _execute_palette_command(self, cid: str, _query: str = "") -> None:
        handler = _PALETTE_SIMPLE_ACTS.get(cid)
        if handler is not None:
            handler(self)
            return
        if cid.startswith("act:snap_"):
            self.snap_to_corner(cid.rsplit("_", 1)[1])
            return
        prefix_handlers: dict[str, Callable[[str], Any]] = {
            "design:": lambda arg: self.set_design(arg),
            "palette:": lambda arg: self.set_palette(arg),
            "profile:": lambda arg: self.apply_profile(arg),
            "view:": lambda arg: self.apply_view(arg),
            "opacity:": lambda arg: self.set_opacity(int(arg) / 100.0),
            "bg_preset:": lambda arg: self.set_background_preset(arg),
        }
        prefix, sep, arg = cid.partition(":")
        if sep and f"{prefix}:" in prefix_handlers:
            prefix_handlers[f"{prefix}:"](arg)

    def _select_cpu_view(self, mode: str) -> None:
        self.set_cpu_view(mode)
        self._jump_to_module("cpu")

    def _jump_to_module(self, module_id: str) -> None:
        if not module_id:
            return
        sec = self._sections.get(module_id)
        if sec is None:
            return
        if sec.isHidden():
            self.set_module_visible(module_id, True)
        if not sec.is_expanded:
            sec.set_expanded(True, animate=self._cfg.animations)
        self._scroll.ensureWidgetVisible(sec, 0, 12)

    def _on_caution_vis_changed(self) -> None:
        if self._cfg.auto_fit:
            self.fit_height_to_content()

    # ---------------- Slim Horizontal Edge Dock Bar & Composite Profiles ----------------

    @property
    def dock_bar(self) -> EdgeDockBar:
        return self._dock_bar

    def _enter_dock_mode_ui(self) -> None:
        if self._last_sample is not None:
            gpus, sys_snap, sto_snap, net_snap, llm_snap, proc_snap = self._last_sample
            llm_gpu_idx = self._pick_llm_gpu_index(gpus, llm_snap)
            caution_alerts, _target, _keys = self._evaluate_cautions(gpus, sys_snap, sto_snap, proc_snap)
            self._dock_bar.update_telemetry(
                gpus, sys_snap, sto_snap, net_snap, llm_snap, llm_gpu_idx, caution_alerts
            )
        self._dock_bar.set_edge(self._cfg.dock_edge)
        self._dock_bar.apply_design_and_theme(self._design, self._palette)
        self._dock_bar.show()
        self._dock_bar.raise_()
        self.hide()
        if self._cfg.animations and not self._anim_timer.isActive():
            self._last_anim_ts = time.monotonic()
            self._anim_timer.start()

    def _exit_dock_mode_ui(self) -> None:
        self.show()
        self.raise_()
        self._dock_bar.hide()
        if self._last_sample is not None:
            self._apply_telemetry(*self._last_sample, animate=False)

    def set_dock_mode(self, enabled: bool, persist: bool = True) -> None:
        self._cfg.dock_mode = bool(enabled)
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._clear_cli_baseline("dock_mode")
        if self._cfg.dock_mode:
            self._enter_dock_mode_ui()
        else:
            self._exit_dock_mode_ui()
        self._apply_transparency()
        if persist:
            self._cfg.save()
        self._rebuild_tray_menu()

    def toggle_dock_mode(self) -> None:
        self.set_dock_mode(not self._cfg.dock_mode)

    def toggle_dock_edge(self) -> None:
        self._cfg.dock_edge = "bottom" if self._cfg.dock_edge == "top" else "top"
        self._dock_bar.set_edge(self._cfg.dock_edge)
        self._cfg.save()
        self._rebuild_tray_menu()

    def _restore_and_focus_module(self, module_id: str) -> None:
        self.set_dock_mode(False)
        self._jump_to_module(module_id)

    def all_profiles(self) -> dict[str, dict]:
        combined = {k: dict(v) for k, v in BUILTIN_PROFILES.items()}
        for k, v in self._cfg.profiles.items():
            if isinstance(v, dict):
                combined[k] = dict(v)
        return combined

    def _apply_profile_opacity(self, spec: dict) -> None:
        if "opacity_mode" in spec:
            om = str(spec["opacity_mode"] or "").strip().lower()
            om = "glass" if om in ("auto", "both", "pseudo") else ("off" if om in ("solid", "none") else om)
            if om in ("glass", "window", "off"):
                self._cfg.opacity_mode = om
                if om == "off":
                    self._cfg.opacity = 1.0
        if "opacity" not in spec or self._cfg.opacity_mode == "off":
            return
        raw_op = spec["opacity"]
        if isinstance(raw_op, bool):
            return
        try:
            val_op = float(raw_op)
        except (ValueError, TypeError, OverflowError):
            return
        if val_op == val_op and abs(val_op) != float("inf"):
            self._cfg.opacity = max(0.25, min(1.0, val_op))

    def _apply_profile_view_state(
        self, spec: dict, use_anim: bool, expanded_override: dict[str, bool] | None
    ) -> None:
        if expanded_override is None:
            if "view" in spec:
                self._apply_view_state(str(spec["view"]), animate=use_anim)
            return
        self._cfg.active_view = str(spec.get("view", self._cfg.active_view))
        self._cfg.expanded = dict(expanded_override)
        for mid, sec in self._sections.items():
            if mid in expanded_override:
                sec.set_expanded(bool(expanded_override[mid]), animate=use_anim, emit_signal=False)
        for vname, btn in self._view_btns.items():
            btn.setChecked(vname == self._cfg.active_view)
        if not use_anim and self._cfg.auto_fit:
            self.fit_height_to_content()

    def _apply_profile_spec(
        self,
        pname: str,
        spec: dict,
        animate: bool | None = None,
        persist: bool = True,
        expanded_override: dict[str, bool] | None = None,
    ) -> None:
        self._cfg.active_profile = pname
        if "design" in spec:
            self._cfg.design = str(spec["design"])
            self._design = get_design(self._cfg.design)
        if "palette" in spec:
            self._cfg.palette = str(spec["palette"])
        self._palette = get_theme(self._cfg.palette, self._cfg.accent_override, self._cfg.design)
        self._apply_profile_opacity(spec)
        if "window_mode" in spec and spec["window_mode"] in ("top", "float", "desktop"):
            self._cfg.window_mode = str(spec["window_mode"])

        prev_dock = self._cfg.dock_mode
        if "dock_mode" in spec:
            self._cfg.dock_mode = bool(spec["dock_mode"])

        self._sync_mode_buttons()
        self._apply_design_and_theme()
        use_anim = False if animate is None else animate
        self._apply_profile_view_state(spec, use_anim, expanded_override)

        if self._cfg.dock_mode != prev_dock:
            self._apply_window_flags(apply_transparency=False)
            if self._cfg.dock_mode:
                self._enter_dock_mode_ui()
            else:
                self._exit_dock_mode_ui()
            self._apply_transparency()
        else:
            self._apply_window_flags(apply_transparency=True)
        if persist:
            self._cfg.save()
        self._rebuild_tray_menu()

    def apply_profile(self, name: str, animate: bool | None = None, persist: bool = True) -> bool:
        """Apply a composite profile (UI Design + Palette + View + Opacity + Mode + Dock)."""
        profiles = self.all_profiles()
        key = name.strip().upper()
        matched = next(((p, s) for p, s in profiles.items() if p.upper() == key), None)
        if matched is None:
            return False
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._auto_saved_baseline = None
            self._clear_cli_baseline(
                "active_profile", "design", "palette", "active_view", "expanded",
                "opacity", "opacity_mode", "window_mode", "dock_mode",
            )
        pname, spec = matched
        self._apply_profile_spec(pname, spec, animate=animate, persist=persist)
        return True

    def save_custom_profile(self, name: str) -> None:
        clean = name.strip().upper()[:18]
        if not clean:
            return
        self._cfg.profiles[clean] = {
            "description": f"{self._design.name} · {self._cfg.active_view} · {int(round(self._cfg.opacity * 100))}%",
            "design": self._cfg.design,
            "palette": self._cfg.palette,
            "view": self._cfg.active_view,
            "opacity": self._cfg.opacity,
            "opacity_mode": self._cfg.opacity_mode,
            "window_mode": self._cfg.window_mode,
            "dock_mode": self._cfg.dock_mode,
        }
        self._cfg.active_profile = clean
        self._cfg.save()
        self._rebuild_tray_menu()

    def save_custom_profile_prompt(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            "Save Composite Profile",
            "Profile name (binds Design + Palette + View + Opacity + Mode + Bar):",
        )
        if ok and name.strip():
            self.save_custom_profile(name)

    def delete_custom_profile(self, name: str) -> None:
        if name not in self._cfg.profiles:
            return
        del self._cfg.profiles[name]
        if self._cfg.active_profile == name:
            self._cfg.active_profile = ""
        self._cfg.save()
        self._rebuild_tray_menu()

    # ---------------- Clean Transparency Engine (Off / Glass / Window) ----------------

    def _is_solid_mode(self) -> bool:
        return self._cfg.opacity_mode == "off" or self._cfg.opacity >= 0.99

    def _shell_alpha(self) -> float:
        if self._is_solid_mode():
            return 1.0
        if self._cfg.opacity_mode == "window":
            return 0.96
        return max(0.22, min(0.95, 0.08 + self._cfg.opacity * 0.87))

    def _sync_x11_transparency(self, win_op: float, want_blur: bool) -> None:
        wid = _safe_win_id(self)
        if not wid:
            return
        op_key = (wid, round(win_op, 3))
        if op_key != self._x11_applied_op:
            set_x11_window_opacity(wid, win_op)
            self._x11_applied_op = op_key
        blur_key = (wid, want_blur, self.width() if want_blur else 0, self.height() if want_blur else 0)
        if blur_key != self._x11_applied_blur:
            if want_blur:
                set_kwin_blur(wid, True, self.width(), self.height())
            else:
                set_kwin_blur(wid, False)
            self._x11_applied_blur = blur_key

    def _sync_windows_transparency(self, want_blur: bool) -> None:
        wid = _safe_win_id(self)
        if not wid:
            return
        dwm_key = (wid, want_blur)
        if dwm_key != self._dwm_applied_blur:
            set_windows_dwm_blur(wid, want_blur)
            self._dwm_applied_blur = dwm_key

    def _apply_transparency(self) -> None:
        op = self._cfg.opacity
        mode = self._cfg.opacity_mode
        win_op = 1.0 if (self._is_solid_mode() or mode != "window") else op
        self.setWindowOpacity(win_op)

        want_blur = bool(self._cfg.kwin_blur and not self._is_solid_mode())
        if IS_LINUX and not is_wayland_platform():
            self._sync_x11_transparency(win_op, want_blur)
        elif IS_WINDOWS:
            self._sync_windows_transparency(want_blur)

        self._dock_bar.set_opacity(self._shell_alpha(), win_op, blur=want_blur)
        self._opacity_bar.set_value(1.0 if mode == "off" else op)
        self._update_footer()
        self.update()

    def _probe_x11_state(self) -> None:
        if self._quitting or self._workers_shutdown:
            return
        if not IS_LINUX or is_wayland_platform():
            self._x11_diag = inspect_x11_window(0) if IS_LINUX else None
            self._apply_transparency()
            return
        self._x11_diag = inspect_x11_window(_safe_win_id(self))
        self._apply_transparency()

    def _resume_kwin_action(self) -> None:
        ok, msg = resume_kwin_compositor()
        self._probe_x11_state()
        if ok:
            self.update()
        QMessageBox.information(self, "KWin Compositor", msg)

    def show_transparency_diagnostics(self) -> None:
        self._probe_x11_state()
        msg = self._format_transparency_diag(active_qt_platform())
        QMessageBox.information(self, "Display & Transparency Diagnostics", msg)

    def _format_transparency_diag(self, plat: str) -> str:
        pct = int(round(self._cfg.opacity * 100))
        mode = self._cfg.opacity_mode.upper()
        if IS_WINDOWS:
            blur_s = "ON" if self._cfg.kwin_blur else "OFF"
            return (
                f"Session: Native Windows DWM ({plat})\n"
                f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
                f"Mode: {mode} · Opacity: {pct}%\n"
                f"DWM Acrylic Blur: {blur_s}\nwindowOpacity(): {self.windowOpacity():.2f}"
            )
        if IS_MACOS:
            return (
                f"Session: Native macOS Quartz / Cocoa ({plat})\n"
                f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
                f"Mode: {mode} · Opacity: {pct}%\nwindowOpacity(): {self.windowOpacity():.2f}"
            )
        if is_wayland_platform():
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
        d = self._x11_diag
        if d is None or not d.is_x11:
            return f"Platform: {plat}\nMode: {mode} · Opacity: {pct}%\nwindowOpacity(): {self.windowOpacity():.2f}"
        cm_s = "ACTIVE" if d.compositor_active else "OFF / SUSPENDED"
        depth_s = "32-bit ARGB OK" if d.window_depth == 32 else "Opaque"
        return (
            f"DISPLAY: {d.display} (Qt platform: {plat})\n"
            f"X11 Compositor (_NET_WM_CM_S0): {cm_s}\n"
            f"Window Depth: {d.window_depth}-bit ({depth_s})\n"
            f"Active Mode: {mode} · Opacity: {pct}%\n\n{d.note}"
        )

    def adjust_opacity(self, delta: float) -> None:
        self.set_opacity(self._cfg.opacity + delta)

    def _flush_debounced_save(self) -> None:
        if not self._quitting:
            self._cfg.save()
            self._rebuild_tray_menu()

    def set_opacity(self, val: float, persist: bool = True) -> None:
        clamped = max(0.25, min(1.0, round(val, 2)))
        self._cfg.opacity = clamped
        if clamped < 0.99 and self._cfg.opacity_mode == "off":
            self._cfg.opacity_mode = "glass"
        self._apply_transparency()
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._clear_cli_baseline("opacity", "opacity_mode")
            self._save_debounce_timer.start()

    def set_opacity_mode(self, mode: str, persist: bool = True) -> None:
        if mode in ("auto", "both", "pseudo"):
            mode = "glass"
        elif mode in ("solid", "none"):
            mode = "off"
        if mode not in ("glass", "window", "off"):
            return
        self._cfg.opacity_mode = mode
        if mode == "off":
            self._cfg.opacity = 1.0
        elif self._cfg.opacity >= 0.99:
            self._cfg.opacity = 0.78
        self._save_debounce_timer.stop()
        self._apply_transparency()
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._clear_cli_baseline("opacity_mode", "opacity")
            self._cfg.save()
        self._rebuild_tray_menu()

    # ---------------- UI Design & Independent Color Palette ----------------

    def set_design(self, design_id: str, persist: bool = True) -> None:
        self._cfg.design = design_id
        self._design = get_design(design_id)
        self._palette = get_theme(self._cfg.palette, self._cfg.accent_override, design_id)
        self._apply_design_and_theme()
        if self._cfg.auto_fit:
            self.fit_height_to_content()
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._clear_cli_baseline("design")
            self._cfg.save()
        self._rebuild_tray_menu()

    def cycle_design(self) -> None:
        cur = self._cfg.design if self._cfg.design in DESIGN_ORDER else DESIGN_ORDER[0]
        self.set_design(DESIGN_ORDER[(DESIGN_ORDER.index(cur) + 1) % len(DESIGN_ORDER)])

    def set_palette(self, palette_id: str, persist: bool = True) -> None:
        self._cfg.palette = palette_id
        self._palette = get_theme(palette_id, self._cfg.accent_override, self._cfg.design)
        self._apply_design_and_theme()
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._clear_cli_baseline("palette")
            self._cfg.save()
        self._rebuild_tray_menu()

    def cycle_palette(self) -> None:
        cur = self._palette.id
        nxt = (
            PALETTE_ORDER[(PALETTE_ORDER.index(cur) + 1) % len(PALETTE_ORDER)]
            if cur in PALETTE_ORDER
            else PALETTE_ORDER[0]
        )
        self.set_palette(nxt)

    def set_theme(self, palette_id: str, persist: bool = True) -> None:
        self.set_palette(palette_id, persist=persist)

    def cycle_theme(self) -> None:
        self.cycle_palette()

    def _scanlines_enabled(self) -> bool:
        if self._cfg.scanlines is not None:
            return self._cfg.scanlines
        return self._design.default_scanlines

    def toggle_scanlines(self) -> None:
        self._cfg.scanlines = not self._scanlines_enabled()
        self._cfg.save()
        self._rebuild_tray_menu()
        self.update()

    def toggle_animations(self) -> None:
        self._cfg.animations = not self._cfg.animations
        if self._cfg.animations and (self.isVisible() or self._dock_bar.isVisible()):
            self._last_anim_ts = time.monotonic()
            self._anim_timer.start()
        else:
            self._anim_timer.stop()
            for sec in self._sections.values():
                if sec._animating:
                    sec.set_expanded(sec.is_expanded, animate=False, emit_signal=False)
        self._cfg.save()
        self._rebuild_tray_menu()

    def toggle_auto_fit(self) -> None:
        self._cfg.auto_fit = not self._cfg.auto_fit
        if self._cfg.auto_fit:
            self.fit_height_to_content()
        self._cfg.save()
        self._rebuild_tray_menu()

    def _apply_design_and_theme(self) -> None:
        pal, des = self._palette, self._design
        self.setStyleSheet(build_stylesheet(pal, des))

        self._btn_design.setText(des.short_tag)
        self._hero.apply_design_and_theme(des, pal)
        self._caution.apply_design_and_theme(des, pal)
        self._peak_strip.apply_design_and_theme(des, pal)
        self._cmd_palette.apply_design_and_theme(des, pal)
        self._help_overlay.apply_design_and_theme(des, pal)
        self._dock_bar.apply_design_and_theme(des, pal)
        self._cursor.setVisible(des.id in ("romulus", "fallout", "nerv"))
        self._cursor.apply_theme(pal)
        self._opacity_bar.apply_theme(pal, float(des.button_radius))

        self._glyph.setText(des.brand_glyph)
        self._glyph.setStyleSheet(f"color: {pal.accent2 if des.id == 'dotmatrix' else pal.accent}; background: transparent;")
        self._brand.setStyleSheet(f"color: {pal.text_primary}; letter-spacing: 2px; background: transparent;")
        self._host_meta.setStyleSheet(f"color: {pal.text_muted}; background: transparent;")
        self._foot_left.setStyleSheet(f"color: {pal.text_muted}; background: transparent;")
        self._foot_right.setStyleSheet(f"color: {pal.text_muted}; background: transparent;")

        self._rebuild_views_bar()
        for sec in self._sections.values():
            sec.apply_design_and_theme(des, pal)
        self._update_footer()
        self.update()

    # ---------------- Window Placement, Shortcuts & Tray ----------------

    def _restore_geometry(self) -> None:
        self.resize(self._cfg.width, self._cfg.height)
        if is_wayland_platform():
            return
        if self._cfg.x is not None and self._cfg.y is not None:
            cand = QRect(self._cfg.x, self._cfg.y, self._cfg.width, min(120, self._cfg.height))
            screens = QApplication.screens()
            if not screens or any(s.availableGeometry().intersects(cand) for s in screens):
                self.move(self._cfg.x, self._cfg.y)
                return
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(max(geo.left(), geo.right() - self.width() - 22), max(geo.top(), geo.top() + 24))

    def _apply_windows_click_through_pair(self) -> None:
        for w in (self, self._dock_bar):
            wid = _safe_win_id(w)
            if not wid:
                continue
            try:
                set_windows_click_through(wid, self._ghost_mode)
            except (OSError, RuntimeError, ValueError) as exc:
                _LOG.debug("set_windows_click_through failed for wid=%s: %s", wid, exc)

    def _apply_window_flags(self, apply_transparency: bool = True) -> None:
        was_visible = self.isVisible()
        saved_pos = self.pos()
        flags = _flags_for_mode(self._cfg.window_mode, self._ghost_mode)
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        if not is_wayland_platform():
            self.move(saved_pos)
        self._dock_bar.set_window_flags_clean(flags, keep_visible=self._dock_bar.isVisible())
        if was_visible and not self._cfg.dock_mode:
            self.show()
            if self._cfg.window_mode == "top":
                self.raise_()
        if IS_WINDOWS:
            self._apply_windows_click_through_pair()
        if not self._timer.isActive():
            self._timer.start(self._cfg.refresh_ms)
        if self._cfg.animations and (self.isVisible() or self._dock_bar.isVisible()) and not self._anim_timer.isActive():
            self._last_anim_ts = time.monotonic()
            self._anim_timer.start()
        self._x11_applied_op = None
        self._x11_applied_blur = None
        self._dwm_applied_blur = None
        self._invalidate_shell_cache()
        if apply_transparency:
            self._apply_transparency()
        schedule_once(self, 60, self._probe_x11_state)

    def _bind_shortcut(
        self,
        key: str,
        callback,
        parent: QWidget | None = None,
        allow_in_input: bool = False,
    ) -> QShortcut:
        sc = QShortcut(QKeySequence(key), parent or self)

        def _guarded() -> None:
            if not allow_in_input and isinstance(QApplication.focusWidget(), QLineEdit):
                return
            callback()

        sc.activated.connect(_guarded)
        return sc

    def _setup_shortcuts(self) -> None:
        self._bind_shortcut("D", self.cycle_design)
        self._bind_shortcut("M", self.cycle_palette)
        self._bind_shortcut("B", self.toggle_dock_mode)
        self._bind_shortcut("P", self.toggle_peaks)
        self._bind_shortcut("Ctrl+K", self.open_command_palette, allow_in_input=True)
        self._bind_shortcut("/", self.open_command_palette)
        self._bind_shortcut("?", self.toggle_help_overlay)
        self._bind_shortcut("Escape", self._dismiss_overlays, allow_in_input=True)
        self._bind_shortcut("T", self.cycle_window_mode)
        self._bind_shortcut("L", self.toggle_lock)
        self._bind_shortcut("E", self.toggle_expand_all)
        self._bind_shortcut("S", self.toggle_scanlines)
        self._bind_shortcut("A", self.toggle_animations)
        self._bind_shortcut("+", lambda: self.adjust_opacity(0.05))
        self._bind_shortcut("=", lambda: self.adjust_opacity(0.05))
        self._bind_shortcut("-", lambda: self.adjust_opacity(-0.05))
        self._bind_shortcut("R", self.tick)
        for idx in range(5):
            self._bind_shortcut(str(idx + 1), lambda i=idx: self._apply_view_by_index(i))
        self._bind_shortcut("B", self.toggle_dock_mode, parent=self._dock_bar)
        self._bind_shortcut("D", self.cycle_design, parent=self._dock_bar)

    def _apply_view_by_index(self, idx: int) -> None:
        names = list(self._all_views().keys())
        if 0 <= idx < len(names):
            self.apply_view(names[idx])

    def _dismiss_overlays(self) -> None:
        self._cmd_palette.close_palette()
        self._help_overlay.setVisible(False)

    def _setup_tray(self) -> None:
        if self._quitting or self._tray is not None or not self._cfg.show_tray:
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            if os.environ.get("QT_QPA_PLATFORM", "").lower() not in ("offscreen", "minimal"):
                if self._tray_retry_count < 10:
                    self._tray_retry_count += 1
                    schedule_once(self, 2000, self._setup_tray)
            return
        self._tray_retry_count = 0
        tray = QSystemTrayIcon(_make_tray_icon(self._palette), self)
        tray.setToolTip("Rigbay — Modular System HUD")
        tray.activated.connect(self._on_tray_activated)
        tray_menu = QMenu(self)
        tray_menu.aboutToShow.connect(self._rebuild_tray_menu)
        tray.setContextMenu(tray_menu)
        self._tray = tray
        self._tray_menu = tray_menu
        self._rebuild_tray_menu()
        tray.show()

    def toggle_tray(self) -> None:
        self._cfg.show_tray = not self._cfg.show_tray
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(not self._cfg.show_tray)
        if self._cfg.show_tray:
            self._tray_retry_count = 0
            self._setup_tray()
            self._cfg.save()
            return
        if self._ghost_mode:
            self._ghost_mode = False
            self._sync_mode_buttons()
            self._apply_window_flags()
        if self._tray is not None:
            self._tray.hide()
            if self._tray_menu is not None:
                self._tray_menu.deleteLater()
                self._tray_menu = None
            self._tray.deleteLater()
            self._tray = None
        active_w = self._dock_bar if self._cfg.dock_mode else self
        if not active_w.isVisible():
            active_w.show()
            active_w.raise_()
        self._cfg.save()

    def _rebuild_tray_menu(self) -> None:
        if self._tray is None or self._tray_menu is None:
            return
        self._populate_context_menu(self._tray_menu, include_show_hide=True)
        self._tray.setIcon(_make_tray_icon(self._palette))

    @staticmethod
    def _format_tray_tooltip(
        gpus: list[GpuMetrics],
        sys_snap: SystemSnapshot,
        llm_snap: LlmMetrics | None = None,
        caution_alerts: list[str] | None = None,
    ) -> str:
        parts: list[str] = []
        for g in gpus[:2]:
            g_t = f"{g.temp_c:.0f}°C " if g.temp_c is not None else ""
            parts.append(f"G{g.index} {g_t}{g.util_gpu_pct:.0f}%")
        cpu = sys_snap.cpu
        cpu_t = f"{cpu.temp_c:.0f}°C " if cpu.temp_c is not None else ""
        parts.append(f"CPU {cpu_t}{cpu.util_total_pct:.0f}%")
        mem = sys_snap.memory
        parts.append(f"RAM {mem.used_app_gib:.0f}/{mem.total_gib:.0f}G")
        if llm_snap is not None and llm_snap.active and llm_snap.tok_per_s >= 0.5:
            parts.append(f"{llm_snap.tok_per_s:.1f} tok/s")
        prefix = "⚠ Rigbay" if caution_alerts else "Rigbay"
        tip = f"{prefix} · " + " · ".join(parts)
        if caution_alerts:
            tip += "\n" + " · ".join(caution_alerts[:2])
        tip += "\nLeft-click: Show/Hide · Middle-click: Edge Bar"
        return tip

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            active_w = self._dock_bar if self._cfg.dock_mode else self
            if active_w.isVisible():
                active_w.hide()
            else:
                active_w.show()
                active_w.raise_()
                active_w.activateWindow()
            self._rebuild_tray_menu()
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self.toggle_dock_mode()

    # ---------------- 30 FPS Shared Animation Engine ----------------

    def _step_visible_window_anims(self, dt: float, elapsed: float, is_anim_frame: bool) -> None:
        if self._boot_overlay.isVisible():
            self._boot_overlay.step(dt)
        self._hero.step_animation(dt, elapsed)
        if self._caution.isVisible():
            self._caution.step_animation(dt, elapsed)
        if self._cursor.isVisible():
            self._cursor.step_animation(dt, elapsed)
        for sec in self._sections.values():
            if sec.isVisible():
                sec.step_animation(dt, elapsed)
        if self._cfg.reactive_aura and self._thermal_aura > 0.05:
            self.update(0, 0, self.width(), 58)
        elif is_anim_frame:
            self.update(0, 0, self.width(), 5)

    def _on_anim_frame(self) -> None:
        if not self._cfg.animations:
            return
        if not self.isVisible() and not self._dock_bar.isVisible():
            return
        now = time.monotonic()
        dt = min(0.08, max(0.004, now - self._last_anim_ts))
        self._last_anim_ts = now
        elapsed = now - self._start_ts

        is_anim_frame = self._design.frame_style in ("bulkhead", "neon_glass", "nerv_chamfer")
        if is_anim_frame or self._dock_bar.isVisible():
            beam_speed = 0.16
            if self._cfg.reactive_aura and self._live_tok_s >= 1.0:
                beam_speed += min(0.84, self._live_tok_s / 55.0)
            self._beam_pos = (self._beam_pos + dt * beam_speed) % 1.4
        if self._dock_bar.isVisible():
            self._dock_bar.step_animation(dt, elapsed)
        if self.isVisible():
            self._step_visible_window_anims(dt, elapsed, is_anim_frame)

    def step_animations_once(self, dt: float = 0.033) -> None:
        elapsed = time.monotonic() - self._start_ts + dt
        beam_speed = 0.16
        if self._cfg.reactive_aura and self._live_tok_s >= 1.0:
            beam_speed += min(0.84, self._live_tok_s / 55.0)
        self._beam_pos = (self._beam_pos + dt * beam_speed) % 1.4
        if self._boot_overlay.isVisible():
            self._boot_overlay.step(dt)
        self._hero.step_animation(dt, elapsed)
        if self._caution.isVisible():
            self._caution.step_animation(dt, elapsed)
        if self._cursor.isVisible():
            self._cursor.step_animation(dt, elapsed)
        for sec in self._sections.values():
            if sec.isVisible():
                sec.step_animation(dt, elapsed)
        self._dock_bar.step_animation(dt, elapsed)
        self.update()

    def _sync_hidden_state(self) -> None:
        """Stop animations and slow polling when neither main HUD nor Edge Dock Bar is visible."""
        if self._quitting:
            return
        any_vis = self.isVisible() or self._dock_bar.isVisible()
        if not any_vis:
            self._is_hidden_throttled = True
            self._anim_timer.stop()
            hidden_ms = max(self._cfg.refresh_ms, 6000)
            if self._timer.isActive():
                self._timer.setInterval(hidden_ms)
            self._proc_col.set_poll_interval(6.0)
            self._gpu_col.set_bg_interval(6.0)
            self._llm_col.set_poll_interval(6.0)
            set_hwmon_poll_interval(6.0)
            return

        was_throttled = self._is_hidden_throttled
        self._was_ever_shown = True
        self._is_hidden_throttled = False
        self._timer.setInterval(self._cfg.refresh_ms)
        if not self._timer.isActive():
            self._timer.start(self._cfg.refresh_ms)
        self._proc_col.set_poll_interval(2.0)
        self._gpu_col.set_bg_interval(2.0)
        self._llm_col.set_poll_interval(1.5)
        set_hwmon_poll_interval(2.0)
        if self._cfg.animations and not self._anim_timer.isActive():
            self._last_anim_ts = time.monotonic()
            self._anim_timer.start()
        if was_throttled:
            schedule_once(self, 0, self.tick)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._sync_hidden_state()

    def showEvent(self, event) -> None:  # noqa: N802
        self._last_anim_ts = time.monotonic()
        super().showEvent(event)
        self._sync_hidden_state()
        if (
            not self._boot_played
            and self._cfg.boot_animation
            and self._cfg.animations
            and self._design.id in ("romulus", "fallout", "nerv")
            and os.environ.get("QT_QPA_PLATFORM", "").lower() not in ("offscreen", "minimal")
        ):
            self._boot_played = True
            self._boot_overlay.start(self._palette)
        else:
            self._boot_played = True
        schedule_once(self, 60, self._probe_x11_state)
        schedule_once(self, 280, self._probe_x11_state)

    # ---------------- Actions ----------------

    def set_window_mode(self, mode: str, persist: bool = True) -> None:
        self._cfg.window_mode = mode
        self._sync_mode_buttons()
        self._apply_window_flags()
        if persist:
            self._clear_cli_baseline("window_mode")
            self._cfg.save()
        self._rebuild_tray_menu()

    def cycle_window_mode(self) -> None:
        order = ("top", "float", "desktop")
        self.set_window_mode(order[(order.index(self._cfg.window_mode) + 1) % len(order)])

    def toggle_lock(self) -> None:
        self._cfg.locked = not self._cfg.locked
        self._dock_bar.set_locked(self._cfg.locked)
        self._sync_mode_buttons()
        self._cfg.save()
        self._rebuild_tray_menu()

    def _ghost_supported(self) -> bool:
        return (IS_LINUX and not is_wayland_platform()) or IS_WINDOWS

    def toggle_ghost_mode(self) -> None:
        if not self._ghost_mode and (self._tray is None or not self._tray.isVisible() or not self._ghost_supported()):
            return
        self._ghost_mode = not self._ghost_mode
        if self._ghost_mode and self._cfg.window_mode != "top":
            self._cfg.window_mode = "top"
        self._sync_mode_buttons()
        self._apply_window_flags()
        self._rebuild_tray_menu()
        self.tick()

    def toggle_kwin_blur(self) -> None:
        self._cfg.kwin_blur = not self._cfg.kwin_blur
        self._x11_applied_blur = None
        self._dwm_applied_blur = None
        self._apply_transparency()
        self._cfg.save()
        self._rebuild_tray_menu()

    def _sync_scope_intervals(self) -> None:
        sec = self._cfg.refresh_ms / 1000.0
        for gb in self._gpu_bodies.values():
            gb.set_sample_interval(sec)
        if self._cpu_body is not None:
            self._cpu_body.set_sample_interval(sec)
        if self._storage_body is not None:
            self._storage_body.set_sample_interval(sec)
        if self._network_body is not None:
            self._network_body.set_sample_interval(sec)

    def set_refresh_ms(self, ms: int) -> None:
        self._cfg.refresh_ms = ms
        self._timer.setInterval(max(ms, 6000) if self._is_hidden_throttled else ms)
        self._sync_scope_intervals()
        self._update_footer()
        self._cfg.save()
        self._rebuild_tray_menu()

    def _sync_mode_buttons(self) -> None:
        labels = {"top": "TOP", "float": "FLT", "desktop": "DSK"}
        self._btn_mode.setText(labels.get(self._cfg.window_mode, "TOP"))
        self._btn_mode.setProperty("active", self._cfg.window_mode == "top")
        st = self._btn_mode.style()
        if st is not None:
            st.unpolish(self._btn_mode)
            st.polish(self._btn_mode)
        self._btn_lock.setChecked(self._cfg.locked)
        self._btn_lock.setText("LCK" if self._cfg.locked else "MOV")
        if self._ghost_mode:
            self._foot_right.setText("GHOST · TRAY TO EXIT")
        else:
            self._foot_right.setText("LOCKED · RMB" if self._cfg.locked else "drag · RMB menu")

    def _transparency_advice(self) -> tuple[str, str, str]:
        """Return (recommended_mode, human_status_banner, compact_footer_tag)."""
        native_composited = IS_WINDOWS or IS_MACOS or is_wayland_platform()
        if self._is_solid_mode():
            rec = "glass" if (native_composited or (self._x11_diag and self._x11_diag.compositor_active)) else "off"
            return rec, "Status: 100% Solid Opaque (Transparency Off)", " · SOLID"
        if IS_WINDOWS:
            return "glass", "Status: Windows DWM Native Glass Active (Optimal)", " · DWM"
        if IS_MACOS:
            return "glass", "Status: macOS Quartz Native Glass Active (Optimal)", " · QUARTZ"
        if is_wayland_platform():
            return "glass", "Status: Wayland Native Glass Active (Optimal)", " · WAYLAND"
        if self._x11_diag is not None and self._x11_diag.is_x11:
            if not self._x11_diag.compositor_active:
                return (
                    "off",
                    "⚠ X11 Compositor OFF — choose Mode: Off (Solid), or enable KDE Compositor / Wayland for Glass",
                    " · NO COMPOSITOR",
                )
            if self._x11_diag.window_depth == 32:
                return "glass", "Status: X11 32-bit Compositor Active (Optimal)", " · ARGB32"
        return "glass", "Status: Translucent Glass Mode", ""

    # ---------------- Custom Background Image & Subtle Backdrops ----------------

    def _invalidate_shell_cache(self) -> None:
        self._shell_cache_key = None
        self._shell_cache_pm = None

    def set_background_image(self, path: str) -> None:
        raw = path.strip()
        self._cfg.background_image = os.path.abspath(os.path.expanduser(raw)) if raw else ""
        self._bg_img_path_loaded = ""
        self._bg_img_raw = None
        self._invalidate_shell_cache()
        self._cfg.save()
        self._update_footer()
        self._rebuild_tray_menu()
        self.update()

    def choose_background_image(self) -> None:
        start_dir = os.path.dirname(self._cfg.background_image) if self._cfg.background_image else os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Rigbay Background Image",
            start_dir,
            "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All Files (*)",
        )
        if path:
            self.set_background_image(path)

    def set_background_preset(self, preset: str) -> None:
        if preset not in ("none", "blueprint", "hexmesh", "starfield", "topo"):
            return
        self._cfg.background_preset = preset
        self._invalidate_shell_cache()
        self._cfg.save()
        self._update_footer()
        self._rebuild_tray_menu()
        self.update()

    def set_background_mode(self, mode: str) -> None:
        if mode not in ("fill", "fit", "stretch", "tile"):
            return
        self._cfg.background_mode = mode
        self._invalidate_shell_cache()
        self._cfg.save()
        self._rebuild_tray_menu()
        self.update()

    def set_background_darkness(self, darkness: float) -> None:
        self._cfg.background_darkness = max(0.35, min(0.95, float(darkness)))
        self._invalidate_shell_cache()
        self._cfg.save()
        self._rebuild_tray_menu()
        self.update()

    def toggle_background_blur(self) -> None:
        self._cfg.background_blur = not self._cfg.background_blur
        self._invalidate_shell_cache()
        self._cfg.save()
        self._rebuild_tray_menu()
        self.update()

    def _get_loaded_bg_image(self) -> QImage | None:
        img, lpath, lmtime = load_bg_image(
            self._cfg.background_image,
            self._bg_img_path_loaded,
            self._bg_img_mtime,
            self._bg_img_raw,
        )
        self._bg_img_raw = img
        self._bg_img_path_loaded = lpath
        self._bg_img_mtime = lmtime
        return img

    def _update_footer(self) -> None:
        _, _, cm_tag = self._transparency_advice()
        bg_tag = (
            " · IMG"
            if self._cfg.background_image
            else (f" · {self._cfg.background_preset.upper()}" if self._cfg.background_preset != "none" else "")
        )
        pct = 100 if self._is_solid_mode() else int(round(self._cfg.opacity * 100))
        self._foot_left.setText(f"{self._design.name.upper()} · {pct}%{cm_tag}{bg_tag}")

    # ---------------- Telemetry Tick ----------------

    def set_llm_override(self, metrics: LlmMetrics | None) -> None:
        self._llm_override = metrics

    def set_caution_override(self, alerts: list[str] | None, target_module: str = "") -> None:
        self._caution_override = (list(alerts), target_module) if alerts is not None else None

    def set_proc_override(self, snap: ProcessDccSnapshot | None) -> None:
        self._proc_override = snap

    def tick(self) -> None:
        if self._quitting or self._workers_shutdown:
            return
        gpus = self._gpu_col.sample()
        sys_snap = self._sys_col.sample(gpus)
        sto_snap = self._sto_col.sample(sys_snap.nvme_temps)
        net_snap = self._net_col.sample()
        llm_snap = self._llm_override if self._llm_override is not None else self._llm_col.sample()
        proc_snap = (
            self._proc_override
            if self._proc_override is not None
            else self._proc_col.sample(gpus, llm_snap)
        )
        self._peak_tracker.update(gpus, sys_snap, sto_snap, llm_snap)
        self._last_sample = (gpus, sys_snap, sto_snap, net_snap, llm_snap, proc_snap)
        self._apply_telemetry(gpus, sys_snap, sto_snap, net_snap, llm_snap, proc_snap, animate=self._cfg.animations)

    def _build_auto_baseline(self) -> dict:
        return {
            "active_profile": self._cfg.active_profile,
            "design": self._cfg.design,
            "palette": self._cfg.palette,
            "view": self._cfg.active_view,
            "expanded": {mid: sec.is_expanded for mid, sec in self._sections.items()},
            "opacity": self._cfg.opacity,
            "opacity_mode": self._cfg.opacity_mode,
            "window_mode": self._cfg.window_mode,
            "dock_mode": self._cfg.dock_mode,
        }

    def _handle_auto_profile(self, workload: str) -> None:
        if not self._cfg.auto_profile or self._auto_profile_paused:
            return
        if workload == self._auto_active_workload:
            self._auto_pending_workload, self._auto_pending_ticks = workload, 0
            return
        if workload != self._auto_pending_workload:
            self._auto_pending_workload, self._auto_pending_ticks = workload, 1
            return
        self._auto_pending_ticks += 1
        if self._auto_pending_ticks < (6 if workload == "IDLE" else 2):
            return

        self._auto_active_workload = workload
        self._auto_pending_ticks = 0
        if workload == "IDLE":
            if self._auto_saved_baseline is None:
                return
            base = self._auto_saved_baseline
            self._auto_saved_baseline = None
            self._apply_profile_spec(
                str(base.get("active_profile", "")), base, animate=False, persist=False, expanded_override=base.get("expanded")
            )
            return
        prof = {
            "GAME": self._cfg.auto_profile_game,
            "DCC": self._cfg.auto_profile_dcc,
            "LLM": self._cfg.auto_profile_llm,
        }.get(workload, "")
        if not prof:
            return
        cand_baseline = self._auto_saved_baseline or self._build_auto_baseline()
        if self.apply_profile(prof, animate=False, persist=False):
            self._auto_saved_baseline = cand_baseline

    def _pick_llm_gpu_index(self, gpus, llm_snap: LlmMetrics | None) -> int:
        if not gpus or llm_snap is None or not llm_snap.active:
            return -1
        for g in gpus:
            if any(p.tag == "LLM" for p in g.processes):
                return g.index
        return max(gpus, key=lambda x: x.vram_used_mib).index

    def _evaluate_gpu_cautions(
        self, gpus, thr: AlertThresholds, alerts: list[str], keys: list[str]
    ) -> str:
        target = ""
        for g in gpus:
            if g.temp_c is not None and g.temp_c >= thr.gpu_temp_c:
                alerts.append(f"GPU{g.index} {g.temp_c:.0f}°C")
                keys.append(f"gpu_temp:{g.index}")
                target = target or f"gpu:{g.index}"
            if g.vram_pct >= thr.vram_pct:
                alerts.append(f"GPU{g.index} VRAM {g.vram_pct:.0f}%")
                keys.append(f"gpu_vram:{g.index}")
                target = target or f"gpu:{g.index}"
        return target

    def _evaluate_cautions(
        self, gpus, sys_snap, sto_snap, proc_snap: ProcessDccSnapshot | None = None
    ) -> tuple[list[str], str, list[str]]:
        if self._caution_override is not None:
            ov_alerts, ov_target = self._caution_override
            return ov_alerts, ov_target, [f"override:{i}" for i in range(len(ov_alerts))]
        thr = self._cfg.thresholds()
        alerts: list[str] = []
        keys: list[str] = []
        target = self._evaluate_gpu_cautions(gpus, thr, alerts, keys)
        if sys_snap.cpu.temp_c is not None and sys_snap.cpu.temp_c >= thr.cpu_temp_c:
            alerts.append(f"CPU {sys_snap.cpu.temp_c:.0f}°C")
            keys.append("cpu_temp")
            target = target or "cpu"
        eff_ram = min(
            thr.ram_avail_gib,
            max(1.0, sys_snap.memory.total_gib * 0.15) if sys_snap.memory.total_gib > 0 else thr.ram_avail_gib,
        )
        if sys_snap.memory.available_gib < eff_ram:
            dcc_tag = f"{proc_snap.active_dccs[0].app.upper()} OOM: " if (proc_snap and proc_snap.active_dccs) else ""
            alerts.append(f"{dcc_tag}RAM {sys_snap.memory.available_gib:.1f}G AVAIL")
            keys.append("ram_low")
            target = target or "memory"
        for d in sto_snap.disks:
            if d.temp_c is not None and d.temp_c >= thr.nvme_temp_c:
                alerts.append(f"{d.device.upper()} {d.temp_c:.0f}°C")
                keys.append(f"nvme_temp:{d.device}")
                target = target or "storage"
        return alerts, target, keys

    def _update_reactive_aura(self, gpus, sys_snap, llm_snap: LlmMetrics | None) -> None:
        self._live_tok_s = llm_snap.tok_per_s if (llm_snap is not None and llm_snap.active) else 0.0
        peak_t = max(
            [g.temp_c for g in gpus if g.temp_c is not None]
            + ([sys_snap.cpu.temp_c] if sys_snap.cpu.temp_c is not None else [0.0])
        )
        prev_aura = self._thermal_aura
        self._thermal_aura = max(0.0, min(1.0, (peak_t - 76.0) / 12.0))
        if self._cfg.reactive_aura and abs(self._thermal_aura - prev_aura) > 0.01:
            self.update(0, 0, self.width(), 58)

    def _set_sec_summary(self, sec_id: str, summary_alert: tuple[str, str | None]) -> None:
        sec = self._sections.get(sec_id)
        if sec is not None:
            sec.set_summary(*summary_alert)

    def _update_core_bodies(self, sys_snap, animate: bool) -> None:
        if self._cpu_body is not None:
            self._set_sec_summary("cpu", self._cpu_body.update_cpu(sys_snap, animate=animate))
        if self._thermals_body is not None:
            self._set_sec_summary("thermals", self._thermals_body.update_thermals(sys_snap))
        if self._memory_body is not None:
            self._set_sec_summary("memory", self._memory_body.update_memory(sys_snap, animate=animate))
        if self._battery_body is not None:
            self._set_sec_summary("battery", self._battery_body.update_battery(animate=animate))

    def _update_io_proc_bodies(
        self,
        sto_snap,
        net_snap: NetworkSnapshot | None,
        proc_snap: ProcessDccSnapshot | None,
        animate: bool,
    ) -> None:
        if self._storage_body is not None:
            self._set_sec_summary("storage", self._storage_body.update_storage(sto_snap, animate=animate))
        if self._network_body is not None and net_snap is not None:
            self._set_sec_summary("network", self._network_body.update_network(net_snap, animate=animate))
        if self._processes_body is not None and proc_snap is not None:
            self._set_sec_summary("processes", self._processes_body.update_processes(proc_snap, animate=animate))

    def _update_module_bodies(
        self,
        gpus,
        sys_snap,
        sto_snap,
        net_snap: NetworkSnapshot | None,
        llm_snap: LlmMetrics | None,
        proc_snap: ProcessDccSnapshot | None,
        llm_gpu_idx: int,
        animate: bool,
    ) -> None:
        for g in gpus:
            body = self._gpu_bodies.get(g.index)
            if body is not None:
                g_llm = llm_snap if g.index == llm_gpu_idx else None
                self._set_sec_summary(f"gpu:{g.index}", body.update_gpu(g, llm=g_llm, animate=animate))
        self._update_core_bodies(sys_snap, animate)
        self._update_io_proc_bodies(sto_snap, net_snap, proc_snap, animate)

    def _apply_telemetry(
        self,
        gpus,
        sys_snap,
        sto_snap,
        net_snap: NetworkSnapshot | None = None,
        llm_snap: LlmMetrics | None = None,
        proc_snap: ProcessDccSnapshot | None = None,
        animate: bool = True,
    ) -> None:
        llm_gpu_idx = self._pick_llm_gpu_index(gpus, llm_snap)
        update_main = (not self._was_ever_shown) or self.isVisible()
        if update_main:
            self._host_meta.setText(
                f"HOST: {sys_snap.hostname.upper()} · AUTO[{self._profile.summary_tag}] · {_format_uptime(sys_snap.uptime_s)}"
            )
            self._update_reactive_aura(gpus, sys_snap, llm_snap)
            tot_pwr = sum(g.power_w or 0.0 for g in gpus)
            tot_lim = sum(g.power_limit_w or 0.0 for g in gpus)
            tot_vram_u = sum(g.vram_used_mib for g in gpus) / 1024.0
            tot_vram_t = sum(g.vram_total_mib for g in gpus) / 1024.0
            self._hero.update_summary(
                tot_pwr, tot_lim, tot_vram_u, tot_vram_t,
                sys_snap.cpu.util_total_pct, sys_snap.cpu.temp_c, animate=animate,
                ram_used_gib=sys_snap.memory.used_app_gib, ram_tot_gib=sys_snap.memory.total_gib,
            )
            self._update_module_bodies(gpus, sys_snap, sto_snap, net_snap, llm_snap, proc_snap, llm_gpu_idx, animate)
            self._peak_strip.set_summary(self._peak_tracker.summary_line())

        caution_alerts, caution_target, caution_keys = self._evaluate_cautions(gpus, sys_snap, sto_snap, proc_snap)
        if update_main and self._caution.set_alerts(caution_alerts, caution_target, alert_keys=caution_keys) and self._cfg.auto_fit:
            self.fit_height_to_content()
        if proc_snap is not None:
            self._handle_auto_profile(proc_snap.workload_mode)
        if self._dock_bar.isVisible() or self._cfg.dock_mode:
            self._dock_bar.update_telemetry(gpus, sys_snap, sto_snap, net_snap, llm_snap, llm_gpu_idx, caution_alerts)
        if self._tray is not None:
            self._tray.setToolTip(self._format_tray_tooltip(gpus, sys_snap, llm_snap, caution_alerts))

    # ---------------- Cached Static Shell Chassis + 30 FPS Living Beam Painter ----------------

    def _build_static_shell_pixmap(self) -> QPixmap:
        return build_static_shell_pixmap(
            self.width(),
            self.height(),
            float(self.devicePixelRatioF()),
            self._palette,
            self._design,
            bg_img=self._get_loaded_bg_image(),
            bg_mode=self._cfg.background_mode,
            bg_blur=self._cfg.background_blur,
            bg_darkness=self._cfg.background_darkness,
            bg_preset=self._cfg.background_preset,
            is_solid=self._is_solid_mode(),
            shell_alpha=self._shell_alpha(),
            scanlines=self._scanlines_enabled(),
        )

    def _shell_cache_tuple(self, dpr: float) -> tuple:
        bg_path = self._cfg.background_image.strip()
        bg_mtime = self._bg_img_mtime
        if bg_path:
            try:
                bg_mtime = os.stat(bg_path).st_mtime
            except OSError:
                bg_mtime = 0.0
        return (
            self.width(), self.height(), dpr, self._design.id, self._palette.id,
            self._cfg.accent_override, round(self._shell_alpha(), 3), self._scanlines_enabled(),
            self._cfg.background_image, bg_mtime, self._cfg.background_preset,
            self._cfg.background_mode, round(self._cfg.background_darkness, 2), self._cfg.background_blur,
        )

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.fillRect(event.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        dpr = round(max(1.0, float(self.devicePixelRatioF())), 2)
        key = self._shell_cache_tuple(dpr)
        if self._shell_cache_pm is None or self._shell_cache_key != key:
            self._shell_cache_pm = self._build_static_shell_pixmap()
            self._shell_cache_key = key

        er = event.rect()
        p.setClipRect(er)
        p.drawPixmap(0, 0, self._shell_cache_pm)

        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        if self._cfg.reactive_aura:
            paint_reactive_aura(p, r, er, self._palette, self._thermal_aura)
        paint_top_comet(p, r, er, self._design, self._palette, self._beam_pos)

    # ---------------- Dragging & Resizing ----------------

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self._cfg.locked:
            if is_wayland_platform():
                wh = self.windowHandle()
                if wh is not None and wh.startSystemMove():
                    event.accept()
                    return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._show_popup_menu(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and not self._cfg.locked and (event.buttons() & Qt.MouseButton.LeftButton):
            raw = event.globalPosition().toPoint() - self._drag_offset
            self.move(self._apply_magnetic_snap(raw))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None:
            self._drag_offset = None
            if not is_wayland_platform():
                pos = self.pos()
                self._cfg.x = pos.x()
                self._cfg.y = pos.y()
                self._cfg.save()
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._cfg.width = self.width()
        target_match = self._auto_fit_target_h is not None and event.size().height() == self._auto_fit_target_h
        if target_match:
            self._auto_fit_target_h = None
        if not (self._in_auto_fit or target_match or not self._was_ever_shown):
            self._cfg.height = self.height()
        if self._boot_overlay.isVisible():
            self._boot_overlay.setGeometry(self.rect())
        if not (self.isVisible() and IS_LINUX and self._cfg.kwin_blur and not is_wayland_platform() and not self._is_solid_mode()):
            return
        wid = _safe_win_id(self)
        if not wid:
            return
        blur_key = (wid, True, self.width(), self.height())
        if blur_key != self._x11_applied_blur:
            try:
                set_kwin_blur(wid, True, self.width(), self.height())
                self._x11_applied_blur = blur_key
            except (OSError, RuntimeError, ValueError) as exc:
                _LOG.debug("set_kwin_blur on resize failed: %s", exc)

    # ---------------- Clean, Human-Friendly Context Menu ----------------

    def _show_popup_menu(self, global_pos: QPoint) -> None:
        menu = self._build_context_menu(include_show_hide=False)
        menu.exec(global_pos)
        menu.deleteLater()

    def _build_context_menu(self, include_show_hide: bool = False) -> QMenu:
        menu = QMenu(self)
        self._populate_context_menu(menu, include_show_hide=include_show_hide)
        return menu

    @staticmethod
    def _cleanup_menu_children(menu: QMenu) -> None:
        _cleanup_menu_children(menu)

    def _populate_context_menu(self, menu: QMenu, include_show_hide: bool = False) -> None:
        populate_context_menu(menu, self, include_show_hide=include_show_hide)

    def _on_close_button(self) -> None:
        if self._tray is not None and self._tray.isVisible():
            self.hide()
            self._dock_bar.hide()
            self._rebuild_tray_menu()
        else:
            self.quit_app()

    def _shutdown_workers(self) -> None:
        if self._workers_shutdown:
            return
        self._workers_shutdown = True
        self._timer.stop()
        self._anim_timer.stop()
        self._dock_bar.hide()
        self._llm_col.stop()
        self._proc_col.stop()
        if self._diskmap_body is not None:
            self._diskmap_body.shutdown()
        if self._packages_body is not None:
            self._packages_body.shutdown()
        self._gpu_col.close()
        sto_close = getattr(self._sto_col, "close", None)
        if callable(sto_close):
            sto_close()
        stop_hwmon_readers()

    def _restore_auto_baseline_to_cfg(self) -> None:
        base = self._auto_saved_baseline
        if base is None:
            return
        self._auto_saved_baseline = None
        self._cfg.active_profile = str(base.get("active_profile", ""))
        self._cfg.design = str(base.get("design", self._cfg.design))
        self._cfg.palette = str(base.get("palette", self._cfg.palette))
        self._cfg.active_view = str(base.get("view", self._cfg.active_view))
        if isinstance(base.get("expanded"), dict):
            self._cfg.expanded = dict(base["expanded"])
        self._cfg.opacity = float(base.get("opacity", self._cfg.opacity))
        self._cfg.opacity_mode = str(base.get("opacity_mode", self._cfg.opacity_mode))
        self._cfg.window_mode = str(base.get("window_mode", self._cfg.window_mode))
        self._cfg.dock_mode = bool(base.get("dock_mode", self._cfg.dock_mode))

    def quit_app(self) -> None:
        if self._quitting:
            self._shutdown_workers()
            return
        self._quitting = True
        self._save_debounce_timer.stop()
        self._restore_auto_baseline_to_cfg()
        if not is_wayland_platform() and self._was_ever_shown and not self.isMinimized():
            pos = self.pos()
            self._cfg.x = pos.x()
            self._cfg.y = pos.y()
        self._cfg.save()
        self._shutdown_workers()
        if self._tray is not None:
            self._tray.hide()
        app = QApplication.instance()
        if app:
            app.quit()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._tray is not None and self._tray.isVisible() and not self._quitting:
            event.ignore()
            self.hide()
            self._dock_bar.hide()
            self._rebuild_tray_menu()
            return
        if not self._quitting:
            self.quit_app()
        else:
            self._shutdown_workers()
        super().closeEvent(event)
