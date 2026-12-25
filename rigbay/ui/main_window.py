"""Main frameless multi-design HUD window (8 UI Designs) + Edge Dock Bar + Composite Profiles + real transparency."""

from __future__ import annotations

import dataclasses
import os
import time

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QIcon,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QShortcut,
)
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
    SystemCollector,
    SystemSnapshot,
)
from ..collectors.llm import _normalize_explicit_endpoint
from ..collectors.system import set_hwmon_poll_interval, stop_hwmon_readers
from ..config import BUILTIN_PROFILES, RigbayConfig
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
    is_light_palette,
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

LHM_RELEASES_URL = "https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases"


class _CrtBootOverlay(QWidget):
    """Lightweight 380ms CRT power-on horizontal beam expansion overlay (click-to-skip)."""

    def __init__(self, palette: ThemePalette, parent: QWidget) -> None:
        super().__init__(parent)
        self._palette = palette
        self._progress = 1.0
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setVisible(False)

    def start(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._progress = 0.0
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.setVisible(True)
        self.update()
        # Hard failsafe: boot veil can never get stuck covering the HUD
        schedule_once(self, 600, self.skip)

    def skip(self) -> None:
        self._progress = 1.0
        self.setVisible(False)

    def step(self, dt: float) -> bool:
        if not self.isVisible():
            return False
        self._progress = min(1.0, self._progress + dt / 0.38)
        if self._progress >= 1.0:
            self.setVisible(False)
            return False
        self.update()
        return True

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.skip()
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._progress >= 1.0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        t = self._progress
        pal = self._palette

        # Phase 1 (0..0.45): horizontal bright phosphor beam expands rapidly vertically
        # Phase 2 (0.45..1.0): bright flash fades smoothly into transparent live HUD
        veil_alpha = max(0.0, 1.0 - t * 1.15)
        if veil_alpha > 0.01:
            veil = QColor(pal.bg_shell)
            veil.setAlphaF(min(0.92, veil_alpha))
            p.fillRect(r, veil)

        beam_h = max(2.0, r.height() * min(1.0, (t / 0.55) ** 1.6))
        beam_w = r.width() * min(1.0, t / 0.25) if t < 0.25 else r.width()
        cx = r.center().x()
        cy = r.center().y()
        glow_alpha = max(0.0, 1.0 - abs(t - 0.30) / 0.70)

        acc = QColor(pal.accent)
        acc.setAlphaF(min(0.65, glow_alpha * 0.55))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(acc)
        p.drawRect(QRectF(cx - beam_w * 0.5, cy - beam_h * 0.5, beam_w, beam_h))

        # Crisp white-hot center raster line
        line_a = max(0.0, 1.0 - t * 1.55)
        if line_a > 0.02:
            c_line = QColor(255, 255, 255)
            c_line.setAlphaF(line_a)
            p.fillRect(QRectF(cx - beam_w * 0.5, cy - 1.5, beam_w, 3.0), c_line)


def _format_uptime(seconds: float) -> str:
    mins = int(seconds // 60)
    days, rem = divmod(mins, 1440)
    hours, mins = divmod(rem, 60)
    if days > 0:
        return f"UP {days}d{hours:02d}h"
    return f"UP {hours}h{mins:02d}m"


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


def _flags_for_mode(mode: str, ghost: bool = False) -> Qt.WindowType:
    flags = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
    if mode == "top":
        flags |= Qt.WindowType.WindowStaysOnTopHint
    elif mode == "desktop":
        flags |= Qt.WindowType.WindowStaysOnBottomHint
    if ghost:
        flags |= Qt.WindowType.WindowTransparentForInput
    return flags


class RigbayWindow(QWidget):
    """
    Auto-generated, collapsible modular HUD supporting 8 architectural UI Designs
    + independent palettes + clean Off/Glass/Window transparency + custom backdrops.
    """

    def __init__(self, config: RigbayConfig) -> None:
        super().__init__(None, _flags_for_mode(config.window_mode, ghost=False))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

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
        self._last_sample: tuple | None = None
        self._x11_diag: X11DiagInfo | None = None
        self._bg_img_path_loaded = ""
        self._bg_img_mtime = 0.0
        self._bg_img_raw: QImage | None = None
        self._shell_cache_key: tuple | None = None
        self._shell_cache_pm: QPixmap | None = None
        self._in_auto_fit = False

        # Centralized 30 FPS animation clock & reactive telemetry aura
        self._start_ts = time.monotonic()
        self._last_anim_ts = self._start_ts
        self._beam_pos = 0.2
        self._boot_played = False
        self._live_tok_s = 0.0
        self._thermal_aura = 0.0

        # Workload auto-profile switching state
        self._auto_active_workload = "IDLE"
        self._auto_pending_workload = "IDLE"
        self._auto_pending_ticks = 0
        self._auto_saved_baseline: dict | None = None
        self._auto_profile_paused = False

        # Collectors + Hardware Auto-Discovery (ProcessDccCollector handles process scanning)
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

        # Module registries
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

        self.setWindowTitle("Rigbay")
        self.setMinimumSize(360, 180)

        # ---- Root Layout ----
        root = QVBoxLayout(self)
        root.setContentsMargins(11, 11, 11, 8)
        root.setSpacing(5)

        # 1) Design-Specific Hero Banner (Romulus Hatch / Pip-Boy Rail / Braun 3-Dials / Cyber Pulse)
        self._hero = DesignHeroBanner(self._palette, self._design, self)
        root.addWidget(self._hero)

        # 2) Command & Opacity Bar
        hdr = QHBoxLayout()
        hdr.setSpacing(4)

        self._glyph = QLabel("■")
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
        root.addLayout(hdr)

        # 3) Auto-Detected Hardware Manifest
        self._host_meta = QLabel("")
        self._host_meta.setFont(mono_font(8))
        self._host_meta.setMinimumWidth(0)
        root.addWidget(self._host_meta)

        # 3B) Thermal / Memory / VRAM / DCC Caution Banner (auto-appears when thresholds trip)
        self._caution = CautionBanner(self._palette, self)
        self._caution.clicked.connect(self._jump_to_module)
        self._caution.dismissed.connect(self._on_caution_vis_changed)
        root.addWidget(self._caution)

        # 3C) Toggleable Session Benchmark Peak-Hold Strip (Shortcut: P)
        self._peak_strip = SessionPeakStrip(self._palette, self)
        self._peak_strip.copy_requested.connect(self.copy_peak_report)
        self._peak_strip.reset_requested.connect(self.reset_peaks)
        self._peak_strip.setVisible(self._cfg.show_peaks)
        root.addWidget(self._peak_strip)

        # 4) Custom Views Bar
        self._views_bar = QHBoxLayout()
        self._views_bar.setContentsMargins(0, 0, 0, 0)
        self._views_bar.setSpacing(4)
        self._views_wrap = QWidget()
        self._views_wrap.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._views_wrap.setLayout(self._views_bar)
        root.addWidget(self._views_wrap)

        # 5) Scrollable Auto-Generated Collapsible Modules Stack
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._stack_host = QWidget()
        self._stack_host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._stack_host.setAutoFillBackground(False)
        self._modules_lay = QVBoxLayout(self._stack_host)
        self._modules_lay.setContentsMargins(0, 0, 3, 2)
        self._modules_lay.setSpacing(5)
        self._scroll.setWidget(self._stack_host)
        root.addWidget(self._scroll, 1)

        self._build_hardware_modules()
        self._rebuild_views_bar()

        # 6) Footer + Resize Grip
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
        root.addLayout(foot)

        # Slim Horizontal Edge Dock Bar (created once, shown when dock_mode=True)
        self._dock_bar = EdgeDockBar(
            self._palette,
            self._design,
            _flags_for_mode(self._cfg.window_mode, self._ghost_mode),
            edge=self._cfg.dock_edge,
        )
        self._dock_bar.set_locked(self._cfg.locked)
        self._dock_bar.restore_full_requested.connect(lambda: self.set_dock_mode(False))
        self._dock_bar.module_clicked.connect(self._restore_and_focus_module)
        self._dock_bar.edge_toggle_requested.connect(self.toggle_dock_edge)
        self._dock_bar.design_cycle_requested.connect(self.cycle_design)
        self._dock_bar.context_menu_requested.connect(self._show_popup_menu)
        self._dock_bar.close_requested.connect(self._on_close_button)
        self._dock_bar.visibility_changed.connect(lambda _v: self._sync_hidden_state())

        # CRT Power-on Boot Sequence Overlay + Inline Fuzzy Command Palette (/) + Help Overlay (?)
        self._boot_overlay = _CrtBootOverlay(self._palette, self)
        self._cmd_palette = CommandPaletteOverlay(self._palette, self)
        self._cmd_palette.command_chosen.connect(self._execute_palette_command)
        self._help_overlay = HelpOverlay(self._palette, self)
        self._refresh_command_palette()

        self._restore_geometry()
        self._sync_mode_buttons()
        self._sync_scope_intervals()
        self._apply_design_and_theme()
        self._apply_transparency()
        self._setup_shortcuts()
        if self._cfg.show_tray:
            self._setup_tray()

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

        self.tick()
        if self._cfg.auto_fit:
            schedule_once(self, 30, self.fit_height_to_content)

    # ---------------- Hardware Auto-Generation ----------------

    def _build_hardware_modules(self) -> None:
        pal = self._palette
        des = self._design
        hist = self._cfg.history_points
        hidden = set(self._cfg.hidden_modules)
        preset_map = self._all_views().get(self._cfg.active_view, {})

        for spec in self._profile.modules:
            self._specs[spec.id] = spec
            body: QWidget
            if spec.kind == "gpu":
                gb = GpuModuleBody(pal, history_points=hist)
                gb.llm_api_key_requested.connect(self.set_llm_api_key_prompt)
                gb.processes_requested.connect(lambda: self._jump_to_processes("vram"))
                self._gpu_bodies[spec.gpu_index] = gb
                body = gb
            elif spec.kind == "cpu":
                self._cpu_body = CpuModuleBody(pal, history_points=hist, view_mode=self._cfg.cpu_view)
                self._cpu_body.view_mode_changed.connect(self.set_cpu_view)
                body = self._cpu_body
            elif spec.kind == "thermals":
                self._thermals_body = ThermalsModuleBody(pal)
                body = self._thermals_body
            elif spec.kind == "memory":
                self._memory_body = MemoryModuleBody(pal, has_swap=self._profile.has_swap)
                body = self._memory_body
            elif spec.kind == "battery":
                self._battery_body = BatteryModuleBody(pal)
                body = self._battery_body
            elif spec.kind == "storage":
                self._storage_body = StorageIoModuleBody(pal, history_points=hist)
                self._storage_body.mount_clicked.connect(self._jump_to_mount)
                body = self._storage_body
            elif spec.kind == "network":
                self._network_body = NetworkModuleBody(pal, history_points=hist)
                body = self._network_body
            elif spec.kind == "processes":
                self._processes_body = TopProcessesDccModuleBody(pal)
                self._processes_body.reclaim_requested.connect(self._jump_to_reclaim)
                body = self._processes_body
            elif spec.kind == "diskmap":
                self._diskmap_body = DiskBreakdownModuleBody(pal)
                body = self._diskmap_body
            elif spec.kind == "packages":
                self._packages_body = PackagesModuleBody(pal, sources=self._profile.pkg_sources)
                body = self._packages_body
            else:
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
        hero_h = self._hero.height()
        caution_h = (self._caution.height() + 5) if not self._caution.isHidden() else 0
        peaks_h = (self._peak_strip.height() + 5) if not self._peak_strip.isHidden() else 0
        chrome_h = hero_h + caution_h + peaks_h + 126
        desired = content_h + chrome_h

        max_h = 980
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            max_h = max(320, screen.availableGeometry().height() - 56)

        target_h = max(195, min(max_h, desired))
        if abs(target_h - self.height()) > 6:
            self._in_auto_fit = True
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

        btn_save = QPushButton("+SAVE")
        btn_save.setFixedHeight(20)
        btn_save.setToolTip("Save current expand/collapse layout as a custom view")
        btn_save.clicked.connect(self.save_custom_view_prompt)
        self._views_bar.addWidget(btn_save)

        btn_all = QPushButton("±ALL")
        btn_all.setFixedHeight(20)
        btn_all.setToolTip("Expand All / Collapse All sections (Shortcut: E)")
        btn_all.clicked.connect(self.toggle_expand_all)
        self._views_bar.addWidget(btn_all)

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
        if name in self._cfg.custom_views:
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
        if sec is not None and self._diskmap_body is not None:
            if sec.isHidden():
                self.set_module_visible("diskmap", True)
            sec.set_expanded(True, animate=self._cfg.animations)
            self._diskmap_body.explore_path(mountpoint)

    def _jump_to_reclaim(self) -> None:
        sec = self._sections.get("diskmap")
        if sec is not None and self._diskmap_body is not None:
            if sec.isHidden():
                self.set_module_visible("diskmap", True)
            sec.set_expanded(True, animate=self._cfg.animations)
            self._diskmap_body.show_reclaimable()
            self._scroll.ensureWidgetVisible(sec, 0, 12)

    def _jump_to_processes(self, sort_mode: str = "ram") -> None:
        sec = self._sections.get("processes")
        if sec is not None and self._processes_body is not None:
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
            self._cfg.llm_endpoint = ""
            self._cfg.llm_api_key = ""
            self._cfg.clamp()
            self._llm_col.configure(self._cfg.llm_endpoint, self._cfg.llm_api_key)
            self._cfg.save()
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
            self._cfg.llm_endpoint = ep_clean
            self._cfg.llm_api_key = key.strip()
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
        if screen_index is not None and 0 <= screen_index < len(screens):
            scr = screens[screen_index]
        else:
            scr = self.screen() or QApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.availableGeometry()
        margin = 8
        w, h = self.width(), self.height()
        if corner == "tl":
            nx, ny = geo.left() + margin, geo.top() + margin
        elif corner == "bl":
            nx, ny = geo.left() + margin, geo.bottom() - h - margin
        elif corner == "br":
            nx, ny = geo.right() - w - margin, geo.bottom() - h - margin
        else:
            nx, ny = geo.right() - w - margin, geo.top() + margin
        if not is_wayland_platform():
            self.move(nx, ny)
            self._cfg.x = nx
            self._cfg.y = ny
            self._cfg.save()

    def _apply_magnetic_snap(self, pt: QPoint) -> QPoint:
        if not self._cfg.magnetic_snap:
            return pt
        cx = pt.x() + self.width() // 2
        cy = pt.y() + self.height() // 2
        target_scr = None
        for scr in QApplication.screens():
            if scr.geometry().contains(cx, cy):
                target_scr = scr
                break
        if target_scr is None:
            target_scr = self.screen() or QApplication.primaryScreen()
        if target_scr is None:
            return pt
        geo = target_scr.availableGeometry()
        margin = 8
        thresh = 16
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
        cli_base = getattr(self, "_cli_baseline", None)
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

    def _execute_palette_command(self, cid: str, _query: str = "") -> None:
        if cid.startswith("design:"):
            self.set_design(cid.split(":", 1)[1])
        elif cid.startswith("palette:"):
            self.set_palette(cid.split(":", 1)[1])
        elif cid.startswith("profile:"):
            self.apply_profile(cid.split(":", 1)[1])
        elif cid.startswith("view:"):
            self.apply_view(cid.split(":", 1)[1])
        elif cid.startswith("opacity:"):
            self.set_opacity(int(cid.split(":", 1)[1]) / 100.0)
        elif cid == "act:bar":
            self.toggle_dock_mode()
        elif cid == "act:peaks":
            self.toggle_peaks()
        elif cid == "act:copy_peaks":
            self.copy_peak_report()
        elif cid == "act:reset_peaks":
            self.reset_peaks()
        elif cid == "act:reclaim":
            self._jump_to_reclaim()
        elif cid == "act:procs_ram":
            self._jump_to_processes("ram")
        elif cid == "act:procs_vram":
            self._jump_to_processes("vram")
        elif cid == "act:procs_cpu":
            self._jump_to_processes("cpu")
        elif cid == "act:cpu_htop":
            self.set_cpu_view("htop")
            self._jump_to_module("cpu")
        elif cid == "act:cpu_heat":
            self.set_cpu_view("heat")
            self._jump_to_module("cpu")
        elif cid == "act:cpu_eq":
            self.set_cpu_view("eq")
            self._jump_to_module("cpu")
        elif cid.startswith("act:snap_"):
            self.snap_to_corner(cid.rsplit("_", 1)[1])
        elif cid == "act:auto_profile":
            self.toggle_auto_profile()
        elif cid == "act:aura":
            self.toggle_reactive_aura()
        elif cid == "act:tray":
            self.toggle_tray()
        elif cid == "act:trans_off":
            self.set_opacity_mode("off")
        elif cid == "act:trans_glass":
            self.set_opacity_mode("glass")
            if self._cfg.opacity >= 0.99:
                self.set_opacity(0.78)
        elif cid == "act:bg_choose":
            self.choose_background_image()
        elif cid == "act:bg_clear":
            self.set_background_image("")
        elif cid == "act:bg_blur":
            self.toggle_background_blur()
        elif cid.startswith("bg_preset:"):
            self.set_background_preset(cid.split(":", 1)[1])
        elif cid == "act:llm_key":
            self.set_llm_api_key_prompt()
        elif cid == "act:win_lhm":
            self.show_windows_lhm_setup()
        elif cid == "act:help":
            self.toggle_help_overlay()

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
        if "opacity_mode" in spec:
            om = str(spec["opacity_mode"] or "").strip().lower()
            if om in ("auto", "both", "pseudo"):
                om = "glass"
            elif om in ("solid", "none"):
                om = "off"
            if om in ("glass", "window", "off"):
                self._cfg.opacity_mode = om
                if om == "off":
                    self._cfg.opacity = 1.0
        if "opacity" in spec and self._cfg.opacity_mode != "off":
            try:
                raw_op = spec["opacity"]
                if not isinstance(raw_op, bool):
                    val_op = float(raw_op)
                    if val_op == val_op and abs(val_op) != float("inf"):
                        self._cfg.opacity = max(0.25, min(1.0, val_op))
            except (ValueError, TypeError, OverflowError):
                pass
        if "window_mode" in spec and spec["window_mode"] in ("top", "float", "desktop"):
            self._cfg.window_mode = str(spec["window_mode"])

        prev_dock = self._cfg.dock_mode
        if "dock_mode" in spec:
            self._cfg.dock_mode = bool(spec["dock_mode"])

        self._sync_mode_buttons()
        self._apply_design_and_theme()
        use_anim = False if animate is None else animate
        if expanded_override is not None:
            self._cfg.active_view = str(spec.get("view", self._cfg.active_view))
            self._cfg.expanded = dict(expanded_override)
            for mid, sec in self._sections.items():
                if mid in expanded_override:
                    sec.set_expanded(bool(expanded_override[mid]), animate=use_anim, emit_signal=False)
            for vname, btn in self._view_btns.items():
                btn.setChecked(vname == self._cfg.active_view)
            if not use_anim and self._cfg.auto_fit:
                self.fit_height_to_content()
        elif "view" in spec:
            self._apply_view_state(str(spec["view"]), animate=use_anim)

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
        matched = None
        for pname, spec in profiles.items():
            if pname.upper() == key:
                matched = (pname, spec)
                break
        if matched is None:
            return False
        if persist:
            self._pause_auto_profile_on_manual_tweak()
            self._auto_saved_baseline = None
            self._clear_cli_baseline(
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
        if name in self._cfg.profiles:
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
        # Glass mode: smooth usable translucent range (0.22 at 25% -> 0.95 at 98%)
        return max(0.22, min(0.95, 0.08 + self._cfg.opacity * 0.87))

    def _apply_transparency(self) -> None:
        op = self._cfg.opacity
        mode = self._cfg.opacity_mode
        wl = is_wayland_platform()
        if self._is_solid_mode():
            win_op = 1.0
        elif mode == "window":
            win_op = op
        else:
            win_op = 1.0

        self.setWindowOpacity(win_op)
        want_blur = bool(self._cfg.kwin_blur and not self._is_solid_mode())
        if IS_LINUX and not wl:
            try:
                wid = int(self.winId())
            except Exception:
                wid = 0
            if wid:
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
        elif IS_WINDOWS:
            try:
                wid = int(self.winId())
            except Exception:
                wid = 0
            if wid:
                dwm_key = (wid, want_blur)
                if dwm_key != self._dwm_applied_blur:
                    set_windows_dwm_blur(wid, want_blur)
                    self._dwm_applied_blur = dwm_key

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
        try:
            wid = int(self.winId())
        except Exception:
            wid = 0
        self._x11_diag = inspect_x11_window(wid)
        self._apply_transparency()

    def _resume_kwin_action(self) -> None:
        ok, msg = resume_kwin_compositor()
        self._probe_x11_state()
        if ok:
            self.update()
        QMessageBox.information(self, "KWin Compositor", msg)

    def show_transparency_diagnostics(self) -> None:
        self._probe_x11_state()
        d = self._x11_diag
        plat = active_qt_platform()
        if IS_WINDOWS:
            msg = (
                f"Session: Native Windows DWM ({plat})\n"
                f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
                f"Mode: {self._cfg.opacity_mode.upper()} · Opacity: {int(round(self._cfg.opacity * 100))}%\n"
                f"DWM Acrylic Blur: {'ON' if self._cfg.kwin_blur else 'OFF'}\n"
                f"windowOpacity(): {self.windowOpacity():.2f}"
            )
        elif IS_MACOS:
            msg = (
                f"Session: Native macOS Quartz / Cocoa ({plat})\n"
                f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
                f"Mode: {self._cfg.opacity_mode.upper()} · Opacity: {int(round(self._cfg.opacity * 100))}%\n"
                f"windowOpacity(): {self.windowOpacity():.2f}"
            )
        elif is_wayland_platform():
            msg = (
                f"Session: Native Wayland ({plat} · WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')})\n"
                f"Compositor: ALWAYS ACTIVE (32-bit ARGB native glass)\n"
                f"Mode: {self._cfg.opacity_mode.upper()} · Opacity: {int(round(self._cfg.opacity * 100))}%\n\n"
                "KDE Plasma Wayland Tip:\n"
                "Wayland restricts apps from forcing global position or Always-on-Top.\n"
                "To pin Rigbay permanently, add a 1-time KWin Window Rule:\n"
                "System Settings → Window Management → Window Rules → Add New:\n"
                "  Window Title (Exact): Rigbay\n"
                "  Add Properties: Keep Above Others (Force: Yes), Position (Remember)"
            )
        elif d is None or not d.is_x11:
            msg = (
                f"Platform: {plat}\n"
                f"Mode: {self._cfg.opacity_mode.upper()} · Opacity: {int(round(self._cfg.opacity * 100))}%\n"
                f"windowOpacity(): {self.windowOpacity():.2f}"
            )
        else:
            msg = (
                f"DISPLAY: {d.display} (Qt platform: {plat})\n"
                f"X11 Compositor (_NET_WM_CM_S0): {'ACTIVE' if d.compositor_active else 'OFF / SUSPENDED'}\n"
                f"Window Depth: {d.window_depth}-bit ({'32-bit ARGB OK' if d.window_depth == 32 else 'Opaque'})\n"
                f"Active Mode: {self._cfg.opacity_mode.upper()} · Opacity: {int(round(self._cfg.opacity * 100))}%\n\n"
                f"{d.note}"
            )
        QMessageBox.information(self, "Display & Transparency Diagnostics", msg)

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
        # Re-resolve palette (auto-picks new design's signature palette if palette=='auto')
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
        nxt = PALETTE_ORDER[(PALETTE_ORDER.index(cur) + 1) % len(PALETTE_ORDER)] if cur in PALETTE_ORDER else PALETTE_ORDER[0]
        self.set_palette(nxt)

    # Backwards-compatible alias for tests/CLI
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
        pal = self._palette
        des = self._design
        self.setStyleSheet(build_stylesheet(pal, des))

        short_tag = {
            "romulus": "CRT",
            "fallout": "PIP",
            "nerv": "MAGI",
            "lcars": "LCARS",
            "braun": "OP1",
            "dotmatrix": "DOT",
            "eink": "INK",
            "cyberdeck": "CYB",
        }
        self._btn_design.setText(short_tag.get(des.id, "UI"))
        self._hero.apply_design_and_theme(des, pal)
        self._caution.apply_design_and_theme(des, pal)
        self._peak_strip.apply_design_and_theme(des, pal)
        self._cmd_palette.apply_design_and_theme(des, pal)
        self._help_overlay.apply_design_and_theme(des, pal)
        self._dock_bar.apply_design_and_theme(des, pal)
        self._cursor.setVisible(des.id in ("romulus", "fallout", "nerv"))
        self._cursor.apply_theme(pal)
        self._opacity_bar.apply_theme(pal, float(des.button_radius))

        glyph = "■" if des.id in ("romulus", "fallout", "nerv", "eink") else ("●" if des.id in ("dotmatrix", "lcars") else "◈")
        self._glyph.setText(glyph)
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
            # Guard against unplugged monitors / changed display layouts leaving window off-screen
            cand = QRect(self._cfg.x, self._cfg.y, self._cfg.width, min(120, self._cfg.height))
            screens = QApplication.screens()
            if not screens or any(s.availableGeometry().intersects(cand) for s in screens):
                self.move(self._cfg.x, self._cfg.y)
                return
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(max(geo.left(), geo.right() - self.width() - 22), max(geo.top(), geo.top() + 24))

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
            try:
                set_windows_click_through(int(self.winId()), self._ghost_mode)
            except Exception:
                pass
            try:
                set_windows_click_through(int(self._dock_bar.winId()), self._ghost_mode)
            except Exception:
                pass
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
        # Keep ONE persistent QMenu for KDE Plasma QDBusMenuExporter stability!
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
        else:
            # Never leave user trapped in click-through Ghost Mode without a tray icon!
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
        if any_vis:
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
        else:
            self._is_hidden_throttled = True
            self._anim_timer.stop()
            hidden_ms = max(self._cfg.refresh_ms, 6000)
            if self._timer.isActive():
                self._timer.setInterval(hidden_ms)
            self._proc_col.set_poll_interval(6.0)
            self._gpu_col.set_bg_interval(6.0)
            self._llm_col.set_poll_interval(6.0)
            set_hwmon_poll_interval(6.0)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._sync_hidden_state()

    def showEvent(self, event) -> None:  # noqa: N802
        self._last_anim_ts = time.monotonic()
        super().showEvent(event)
        self._sync_hidden_state()
        # Trigger subtle 380ms CRT power-on beam sequence once on initial launch for CRT designs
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
        self._btn_mode.style().unpolish(self._btn_mode)
        self._btn_mode.style().polish(self._btn_mode)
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
            return (
                "glass" if (native_composited or (self._x11_diag and self._x11_diag.compositor_active)) else "off",
                "Status: 100% Solid Opaque (Transparency Off)",
                " · SOLID",
            )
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

    # ---------------- Terminator-style Custom Background Image & Subtle Backdrops ----------------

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
        path = self._cfg.background_image.strip()
        if not path:
            return None
        try:
            st = os.stat(path)
            if st.st_size <= 0 or st.st_size > 32 * 1024 * 1024:
                return None
            mtime = st.st_mtime
        except OSError:
            return None
        if self._bg_img_raw is not None and self._bg_img_path_loaded == path and self._bg_img_mtime == mtime:
            return self._bg_img_raw
        img = QImage(path)
        if img.isNull():
            return None
        self._bg_img_raw = img.convertToFormat(QImage.Format.Format_ARGB32)
        self._bg_img_path_loaded = path
        self._bg_img_mtime = mtime
        return self._bg_img_raw

    @staticmethod
    def _paint_procedural_backdrop(p: QPainter, r: QRectF, preset: str, pal: ThemePalette) -> None:
        if preset == "none":
            return
        light = is_light_palette(pal)
        c1 = QColor(pal.accent)
        c2 = QColor(pal.accent2)

        if preset == "blueprint":
            minor = QColor(c1)
            minor.setAlpha(14 if not light else 22)
            major = QColor(c1)
            major.setAlpha(28 if not light else 38)
            tile = QPixmap(64, 64)
            tile.fill(Qt.GlobalColor.transparent)
            tp = QPainter(tile)
            tp.setPen(QPen(minor, 0.7))
            for k in (16, 32, 48):
                tp.drawLine(k, 0, k, 64)
                tp.drawLine(0, k, 64, k)
            tp.setPen(QPen(major, 1.0))
            tp.drawLine(0, 0, 64, 0)
            tp.drawLine(0, 0, 0, 64)
            tp.end()
            p.fillRect(r, QBrush(tile))
        elif preset == "hexmesh":
            line = QColor(c1)
            line.setAlpha(20 if not light else 28)
            tile = QPixmap(36, 32)
            tile.fill(Qt.GlobalColor.transparent)
            tp = QPainter(tile)
            tp.setRenderHint(QPainter.RenderHint.Antialiasing)
            tp.setPen(QPen(line, 0.85))
            pts = [QPointF(9, 0), QPointF(27, 0), QPointF(36, 16), QPointF(27, 32), QPointF(9, 32), QPointF(0, 16)]
            tp.drawPolygon(QPolygonF(pts))
            tp.end()
            p.fillRect(r, QBrush(tile))
        elif preset == "starfield":
            # Soft ambient dual-corner nebula glow + deterministic pinpoint stars (ultra low contrast)
            g1 = QRadialGradient(QPointF(r.left() + r.width() * 0.22, r.top() + r.height() * 0.2), max(r.width(), r.height()) * 0.55)
            nc1 = QColor(c1)
            nc1.setAlpha(20 if not light else 14)
            g1.setColorAt(0.0, nc1)
            g1.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(r, g1)
            g2 = QRadialGradient(QPointF(r.right() - r.width() * 0.18, r.bottom() - r.height() * 0.25), max(r.width(), r.height()) * 0.5)
            nc2 = QColor(c2)
            nc2.setAlpha(18 if not light else 12)
            g2.setColorAt(0.0, nc2)
            g2.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(r, g2)
            p.setPen(Qt.PenStyle.NoPen)
            star = QColor(pal.text_primary)
            w_i = max(1, int(r.width()))
            h_i = max(1, int(r.height()))
            for i in range(64):
                sx = r.left() + ((i * 197 + 43) % w_i)
                sy = r.top() + ((i * 313 + 71) % h_i)
                star.setAlpha(28 + (i % 4) * 14)
                p.setBrush(star)
                rad_s = 0.7 if (i % 5) else 1.15
                p.drawEllipse(QPointF(sx, sy), rad_s, rad_s)
        elif preset == "topo":
            ring = QColor(c1)
            ring.setAlpha(18 if not light else 26)
            p.setPen(QPen(ring, 0.9))
            p.setBrush(Qt.BrushStyle.NoBrush)
            cx1, cy1 = r.left() + r.width() * 0.18, r.top() + r.height() * 0.28
            cx2, cy2 = r.right() - r.width() * 0.14, r.bottom() - r.height() * 0.22
            for k in range(1, 9):
                rad_k = k * 34.0
                p.drawEllipse(QPointF(cx1, cy1), rad_k * 1.15, rad_k * 0.78)
                p.drawEllipse(QPointF(cx2, cy2), rad_k * 0.95, rad_k * 1.12)

    def _update_footer(self) -> None:
        _, _, cm_tag = self._transparency_advice()
        bg_tag = " · IMG" if self._cfg.background_image else (f" · {self._cfg.background_preset.upper()}" if self._cfg.background_preset != "none" else "")
        pct = 100 if self._is_solid_mode() else int(round(self._cfg.opacity * 100))
        self._foot_left.setText(
            f"{self._design.name.upper()} · {pct}%{cm_tag}{bg_tag}"
        )

    # ---------------- Telemetry Tick ----------------

    def set_llm_override(self, metrics: LlmMetrics | None) -> None:
        """Optional override for tests & live telemetry previews."""
        self._llm_override = metrics

    def set_caution_override(self, alerts: list[str] | None, target_module: str = "") -> None:
        """Optional override for testing & previewing the Caution Banner."""
        self._caution_override = (list(alerts), target_module) if alerts is not None else None

    def set_proc_override(self, snap: ProcessDccSnapshot | None) -> None:
        """Optional override for testing & previewing Top Processes & DCC pipelines."""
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

    def _handle_auto_profile(self, workload: str) -> None:
        if not self._cfg.auto_profile or self._auto_profile_paused:
            return
        if workload == self._auto_active_workload:
            self._auto_pending_workload = workload
            self._auto_pending_ticks = 0
            return
        if workload != self._auto_pending_workload:
            self._auto_pending_workload = workload
            self._auto_pending_ticks = 1
            return
        self._auto_pending_ticks += 1
        needed = 6 if workload == "IDLE" else 2
        if self._auto_pending_ticks < needed:
            return

        self._auto_active_workload = workload
        self._auto_pending_ticks = 0
        if workload == "IDLE":
            if self._auto_saved_baseline is not None:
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
            target_map = {
                "GAME": self._cfg.auto_profile_game,
                "DCC": self._cfg.auto_profile_dcc,
                "LLM": self._cfg.auto_profile_llm,
            }
            prof = target_map.get(workload, "")
            if prof:
                prev_baseline = self._auto_saved_baseline
                if prev_baseline is None:
                    cand_baseline = {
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
                else:
                    cand_baseline = prev_baseline
                if self.apply_profile(prof, animate=False, persist=False):
                    self._auto_saved_baseline = cand_baseline

    def _pick_llm_gpu_index(self, gpus, llm_snap: LlmMetrics | None) -> int:
        if not gpus or llm_snap is None or not llm_snap.active:
            return -1
        for g in gpus:
            if any(p.tag == "LLM" for p in g.processes):
                return g.index
        best = max(gpus, key=lambda x: x.vram_used_mib)
        return best.index

    def _evaluate_cautions(
        self, gpus, sys_snap, sto_snap, proc_snap: ProcessDccSnapshot | None = None
    ) -> tuple[list[str], str, list[str]]:
        if self._caution_override is not None:
            ov_alerts, ov_target = self._caution_override
            return ov_alerts, ov_target, [f"override:{i}" for i in range(len(ov_alerts))]
        alerts: list[str] = []
        keys: list[str] = []
        target = ""
        for g in gpus:
            if g.temp_c is not None and g.temp_c >= self._cfg.warn_gpu_temp_c:
                alerts.append(f"GPU{g.index} {g.temp_c:.0f}°C")
                keys.append(f"gpu_temp:{g.index}")
                target = target or f"gpu:{g.index}"
            if g.vram_pct >= self._cfg.warn_vram_pct:
                alerts.append(f"GPU{g.index} VRAM {g.vram_pct:.0f}%")
                keys.append(f"gpu_vram:{g.index}")
                target = target or f"gpu:{g.index}"
        if sys_snap.cpu.temp_c is not None and sys_snap.cpu.temp_c >= self._cfg.warn_cpu_temp_c:
            alerts.append(f"CPU {sys_snap.cpu.temp_c:.0f}°C")
            keys.append("cpu_temp")
            target = target or "cpu"
        eff_ram_warn = min(
            self._cfg.warn_ram_avail_gib,
            max(1.0, sys_snap.memory.total_gib * 0.15) if sys_snap.memory.total_gib > 0 else self._cfg.warn_ram_avail_gib,
        )
        if sys_snap.memory.available_gib < eff_ram_warn:
            dcc_tag = f"{proc_snap.active_dccs[0].app.upper()} OOM: " if (proc_snap and proc_snap.active_dccs) else ""
            alerts.append(f"{dcc_tag}RAM {sys_snap.memory.available_gib:.1f}G AVAIL")
            keys.append("ram_low")
            target = target or "memory"
        for d in sto_snap.disks:
            if d.temp_c is not None and d.temp_c >= self._cfg.warn_nvme_temp_c:
                alerts.append(f"{d.device.upper()} {d.temp_c:.0f}°C")
                keys.append(f"nvme_temp:{d.device}")
                target = target or "storage"
        return alerts, target, keys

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
        update_main_widgets = (not self._was_ever_shown) or self.isVisible()
        if update_main_widgets:
            self._host_meta.setText(
                f"HOST: {sys_snap.hostname.upper()} · AUTO[{self._profile.summary_tag}] · {_format_uptime(sys_snap.uptime_s)}"
            )

            self._live_tok_s = llm_snap.tok_per_s if (llm_snap is not None and llm_snap.active) else 0.0
            peak_t = max(
                [g.temp_c for g in gpus if g.temp_c is not None]
                + ([sys_snap.cpu.temp_c] if sys_snap.cpu.temp_c is not None else [0.0])
            )
            prev_aura = self._thermal_aura
            self._thermal_aura = max(0.0, min(1.0, (peak_t - 76.0) / 12.0))
            if self._cfg.reactive_aura and abs(self._thermal_aura - prev_aura) > 0.01:
                self.update(0, 0, self.width(), 58)

            tot_pwr = sum(g.power_w or 0.0 for g in gpus)
            tot_lim = sum(g.power_limit_w or 0.0 for g in gpus)
            tot_vram_u = sum(g.vram_used_mib for g in gpus) / 1024.0
            tot_vram_t = sum(g.vram_total_mib for g in gpus) / 1024.0
            self._hero.update_summary(
                tot_pwr, tot_lim, tot_vram_u, tot_vram_t,
                sys_snap.cpu.util_total_pct, sys_snap.cpu.temp_c, animate=animate,
                ram_used_gib=sys_snap.memory.used_app_gib,
                ram_tot_gib=sys_snap.memory.total_gib,
            )

            for g in gpus:
                body = self._gpu_bodies.get(g.index)
                sec = self._sections.get(f"gpu:{g.index}")
                if body is not None and sec is not None:
                    g_llm = llm_snap if g.index == llm_gpu_idx else None
                    summary, alert = body.update_gpu(g, llm=g_llm, animate=animate)
                    sec.set_summary(summary, alert)

            if self._cpu_body is not None and "cpu" in self._sections:
                summary, alert = self._cpu_body.update_cpu(sys_snap, animate=animate)
                self._sections["cpu"].set_summary(summary, alert)

            if self._thermals_body is not None and "thermals" in self._sections:
                summary, alert = self._thermals_body.update_thermals(sys_snap)
                self._sections["thermals"].set_summary(summary, alert)

            if self._memory_body is not None and "memory" in self._sections:
                summary, alert = self._memory_body.update_memory(sys_snap, animate=animate)
                self._sections["memory"].set_summary(summary, alert)

            if self._battery_body is not None and "battery" in self._sections:
                summary, alert = self._battery_body.update_battery(animate=animate)
                self._sections["battery"].set_summary(summary, alert)

            if self._storage_body is not None and "storage" in self._sections:
                summary, alert = self._storage_body.update_storage(sto_snap, animate=animate)
                self._sections["storage"].set_summary(summary, alert)

            if self._network_body is not None and net_snap is not None and "network" in self._sections:
                summary, alert = self._network_body.update_network(net_snap, animate=animate)
                self._sections["network"].set_summary(summary, alert)

            if self._processes_body is not None and proc_snap is not None and "processes" in self._sections:
                summary, alert = self._processes_body.update_processes(proc_snap, animate=animate)
                self._sections["processes"].set_summary(summary, alert)

            self._peak_strip.set_summary(self._peak_tracker.summary_line())

        caution_alerts, caution_target, caution_keys = self._evaluate_cautions(gpus, sys_snap, sto_snap, proc_snap)
        if update_main_widgets:
            if self._caution.set_alerts(caution_alerts, caution_target, alert_keys=caution_keys) and self._cfg.auto_fit:
                self.fit_height_to_content()

        if proc_snap is not None:
            self._handle_auto_profile(proc_snap.workload_mode)

        if self._dock_bar.isVisible() or self._cfg.dock_mode:
            self._dock_bar.update_telemetry(
                gpus, sys_snap, sto_snap, net_snap, llm_snap, llm_gpu_idx, caution_alerts
            )
        if self._tray is not None:
            self._tray.setToolTip(self._format_tray_tooltip(gpus, sys_snap, llm_snap, caution_alerts))

    # ---------------- Cached Static Shell Chassis + 30 FPS Living Beam Painter ----------------

    def _build_static_shell_pixmap(self) -> QPixmap:
        w, h = max(2, self.width()), max(2, self.height())
        dpr = max(1.0, float(self.devicePixelRatioF()))
        pm = QPixmap(int(round(w * dpr)), int(round(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        r = QRectF(0.0, 0.0, float(w), float(h)).adjusted(1.0, 1.0, -1.0, -1.0)
        pal = self._palette
        des = self._design
        rad = float(des.window_radius)

        clip = QPainterPath()
        chamfer_poly: QPolygonF | None = None
        if des.frame_style == "nerv_chamfer":
            ch = 14.0
            chamfer_poly = QPolygonF(
                [
                    QPointF(r.left() + ch, r.top()),
                    QPointF(r.right() - ch, r.top()),
                    QPointF(r.right(), r.top() + ch),
                    QPointF(r.right(), r.bottom() - ch),
                    QPointF(r.right() - ch, r.bottom()),
                    QPointF(r.left() + ch, r.bottom()),
                    QPointF(r.left(), r.bottom() - ch),
                    QPointF(r.left(), r.top() + ch),
                ]
            )
            clip.addPolygon(chamfer_poly)
        elif rad > 0:
            clip.addRoundedRect(r, rad, rad)
        else:
            clip.addRect(r)
        p.setClipPath(clip)

        # 1) Optional custom background image (Terminator-style)
        bg_img = self._get_loaded_bg_image()
        if bg_img is not None:
            iw, ih = max(1, int(r.width())), max(1, int(r.height()))
            mode = self._cfg.background_mode
            if mode == "tile":
                tile_pm = QPixmap.fromImage(bg_img)
                p.fillRect(r, QBrush(tile_pm))
            else:
                if mode == "fit":
                    scaled = bg_img.scaled(iw, ih, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                elif mode == "stretch":
                    scaled = bg_img.scaled(iw, ih, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
                else:  # fill (scale & crop)
                    scaled = bg_img.scaled(iw, ih, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
                    ox = max(0, (scaled.width() - iw) // 2)
                    oy = max(0, (scaled.height() - ih) // 2)
                    scaled = scaled.copy(ox, oy, iw, ih)
                # Subtle soft blur keeps detailed photos/renders calm so dense telemetry stays crisp!
                if self._cfg.background_blur and scaled.width() > 36 and scaled.height() > 36:
                    small = scaled.scaled(
                        max(16, scaled.width() // 6),
                        max(16, scaled.height() // 6),
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    scaled = small.scaled(
                        scaled.width(),
                        scaled.height(),
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                if mode == "fit":
                    p.fillRect(r, QColor(pal.bg_shell))
                    dx = r.left() + (r.width() - scaled.width()) * 0.5
                    dy = r.top() + (r.height() - scaled.height()) * 0.5
                    p.drawImage(QPointF(dx, dy), scaled)
                else:
                    p.drawImage(r, scaled)

        # 2) Shell fill: 100% solid in off/100% mode, readability scrim over custom image, or clean glass
        bg = QColor(pal.bg_shell)
        if bg_img is not None:
            scrim_a = self._cfg.background_darkness
            if is_light_palette(pal):
                scrim_a = max(0.76, scrim_a)
            bg.setAlphaF(scrim_a)
        elif self._is_solid_mode():
            bg.setAlphaF(1.0)
        else:
            shell_a = min(0.96, self._shell_alpha() + 0.14) if is_light_palette(pal) else self._shell_alpha()
            bg.setAlphaF(shell_a)
        p.fillRect(r, bg)

        # 3) Optional subtle built-in procedural backdrop (zero visual noise, cached once!)
        if self._cfg.background_preset != "none":
            self._paint_procedural_backdrop(p, r, self._cfg.background_preset, pal)

        # 4) Design-specific micro-dot surface texture via 1-call tiled QBrush (replaces 2,500-call loop!)
        if des.use_dot_grid:
            dot = QColor(pal.text_muted)
            dot.setAlpha(48 if des.frame_style == "eink_sheet" else (34 if des.frame_style == "dot_glass" else 26))
            step = 11 if des.frame_style == "dot_glass" else 12
            dtile = QPixmap(step, step)
            dtile.fill(Qt.GlobalColor.transparent)
            dp = QPainter(dtile)
            dp.setRenderHint(QPainter.RenderHint.Antialiasing)
            dp.setPen(Qt.PenStyle.NoPen)
            dp.setBrush(dot)
            if des.frame_style == "dot_glass":
                dp.drawEllipse(QPointF(step * 0.5, step * 0.5), 0.9, 0.9)
            else:
                dp.drawRect(step // 2, step // 2, 1, 1)
            dp.end()
            p.fillRect(r.adjusted(6.0, 6.0, -6.0, -6.0), QBrush(dtile))

        # 5) Atmospheric glass sheen
        if des.frame_style == "neon_glass":
            atmos = QLinearGradient(r.left(), r.top(), r.right(), r.bottom())
            c_a, c_b = QColor(pal.accent), QColor(pal.accent2)
            c_a.setAlpha(24)
            c_b.setAlpha(18)
            atmos.setColorAt(0.0, c_a)
            atmos.setColorAt(0.5, QColor(0, 0, 0, 0))
            atmos.setColorAt(1.0, c_b)
            p.fillRect(r, atmos)
        elif des.frame_style == "dot_glass":
            sheen = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
            sheen.setColorAt(0.0, QColor(255, 255, 255, 12))
            sheen.setColorAt(0.28, QColor(0, 0, 0, 0))
            sheen.setColorAt(1.0, QColor(0, 0, 0, 20))
            p.fillRect(r, sheen)
        elif des.frame_style == "eink_sheet":
            sheen = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
            sheen.setColorAt(0.0, QColor(255, 255, 255, 42))
            sheen.setColorAt(0.25, QColor(0, 0, 0, 0))
            sheen.setColorAt(1.0, QColor(0, 0, 0, 10))
            p.fillRect(r, sheen)
        else:
            sheen = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
            c_top = QColor(pal.accent)
            c_top.setAlpha(16)
            sheen.setColorAt(0.0, c_top)
            sheen.setColorAt(0.32, QColor(0, 0, 0, 0))
            sheen.setColorAt(1.0, QColor(0, 0, 0, 22))
            p.fillRect(r, sheen)

        # 6) Subtle radial CRT corner vignette
        if des.frame_style in ("bulkhead", "pipboy_crt", "nerv_chamfer"):
            vig_r = max(r.width(), r.height()) * 0.68
            vig = QRadialGradient(r.center(), vig_r)
            vig.setColorAt(0.0, QColor(0, 0, 0, 0))
            vig.setColorAt(0.64, QColor(0, 0, 0, 0))
            vig.setColorAt(1.0, QColor(0, 0, 0, 56))
            p.fillRect(r, vig)

        # 7) CRT micro-scanlines via 1-call tiled 1x3 QBrush (replaces 300-line Python loop!)
        if self._scanlines_enabled():
            stile = QPixmap(1, 3)
            stile.fill(Qt.GlobalColor.transparent)
            sp = QPainter(stile)
            sp.fillRect(0, 1, 1, 1, QColor(0, 0, 0, 24))
            sp.end()
            p.fillRect(r, QBrush(stile))

        p.setClipping(False)

        # 8) Design-specific outer bezel & corner hardware
        if des.frame_style == "bulkhead":
            p.setPen(QPen(QColor(pal.border_outer), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(r)
            inner = QColor(pal.border_subtle)
            inner.setAlpha(90)
            p.setPen(QPen(inner, 1.0))
            p.drawRect(r.adjusted(3.0, 3.0, -3.0, -3.0))
            p.setPen(QPen(QColor(pal.accent), 2.2))
            bl = 11.0
            for a, b, c in (
                (r.topLeft(), QPointF(r.left() + bl, r.top()), QPointF(r.left(), r.top() + bl)),
                (r.topRight(), QPointF(r.right() - bl, r.top()), QPointF(r.right(), r.top() + bl)),
                (r.bottomLeft(), QPointF(r.left() + bl, r.bottom()), QPointF(r.left(), r.bottom() - bl)),
                (r.bottomRight(), QPointF(r.right() - bl, r.bottom()), QPointF(r.right(), r.bottom() - bl)),
            ):
                p.drawLine(a, b)
                p.drawLine(a, c)
        elif des.frame_style == "nerv_chamfer" and chamfer_poly is not None:
            p.setPen(QPen(QColor(pal.border_outer), 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(chamfer_poly)
            inner = QColor(pal.accent2)
            inner.setAlpha(105)
            p.setPen(QPen(inner, 0.9))
            ch2 = 12.0
            ri = r.adjusted(3.5, 3.5, -3.5, -3.5)
            p.drawPolygon(
                QPolygonF(
                    [
                        QPointF(ri.left() + ch2, ri.top()),
                        QPointF(ri.right() - ch2, ri.top()),
                        QPointF(ri.right(), ri.top() + ch2),
                        QPointF(ri.right(), ri.bottom() - ch2),
                        QPointF(ri.right() - ch2, ri.bottom()),
                        QPointF(ri.left() + ch2, ri.bottom()),
                        QPointF(ri.left(), ri.bottom() - ch2),
                        QPointF(ri.left(), ri.top() + ch2),
                    ]
                )
            )
            p.setPen(QPen(QColor(pal.hot), 2.4))
            ch = 14.0
            p.drawLine(QPointF(r.left(), r.top() + ch), QPointF(r.left() + ch, r.top()))
            p.drawLine(QPointF(r.right() - ch, r.top()), QPointF(r.right(), r.top() + ch))
            p.drawLine(QPointF(r.left(), r.bottom() - ch), QPointF(r.left() + ch, r.bottom()))
            p.drawLine(QPointF(r.right() - ch, r.bottom()), QPointF(r.right(), r.bottom() - ch))
        elif des.frame_style == "pipboy_crt":
            p.setPen(QPen(QColor(pal.border_outer), 2.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, rad, rad)
            inner = QColor(pal.accent)
            inner.setAlpha(135)
            p.setPen(QPen(inner, 1.0))
            p.drawRoundedRect(r.adjusted(4.5, 4.5, -4.5, -4.5), rad - 4.0, rad - 4.0)
            bolt = QColor(pal.accent)
            bolt.setAlpha(190)
            p.setPen(QPen(bolt, 1.0))
            for bx, by in ((r.left() + 9, r.top() + 9), (r.right() - 9, r.top() + 9), (r.left() + 9, r.bottom() - 9), (r.right() - 9, r.bottom() - 9)):
                p.drawEllipse(QPointF(bx, by), 2.5, 2.5)
        elif des.frame_style == "braun_slab":
            p.setPen(QPen(QColor(pal.border_outer), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, rad, rad)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal.accent))
            p.drawRoundedRect(QRectF(r.left() + 14.0, r.top() + 1.0, 38.0, 2.5), 1.2, 1.2)
        elif des.frame_style == "lcars_frame":
            p.setPen(Qt.PenStyle.NoPen)
            seg_cols = (pal.accent, pal.accent2, pal.ok, pal.warn)
            seg_top = r.top() + 50.0
            seg_bot = r.bottom() - 28.0
            if seg_bot > seg_top + 20.0:
                seg_h = (seg_bot - seg_top - 9.0) / 4.0
                for idx, sc in enumerate(seg_cols):
                    sy = seg_top + idx * (seg_h + 3.0)
                    p.setBrush(QColor(sc))
                    p.drawRoundedRect(QRectF(r.left() + 1.5, sy, 5.5, max(8.0, seg_h)), 2.5, 2.5)
            p.setBrush(QColor(pal.accent))
            p.drawRoundedRect(QRectF(r.left() + 2.0, r.bottom() - 5.0, r.width() * 0.42, 4.0), 2.0, 2.0)
            p.setBrush(QColor(pal.accent2))
            p.drawRoundedRect(QRectF(r.left() + r.width() * 0.44, r.bottom() - 5.0, r.width() * 0.24, 4.0), 2.0, 2.0)
            rim_c = QColor(pal.border_outer)
            rim_c.setAlpha(190)
            p.setPen(QPen(rim_c, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, rad, rad)
        elif des.frame_style == "eink_sheet":
            p.setPen(QPen(QColor(pal.border_outer), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, rad, rad)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal.accent))
            p.drawRect(QRectF(r.left() + 10.0, r.top() + 1.0, 28.0, 3.0))
            p.setPen(QPen(QColor(pal.border_outer), 1.0))
            for cx, cy in ((r.left() + 6, r.top() + 6), (r.right() - 6, r.top() + 6), (r.left() + 6, r.bottom() - 6), (r.right() - 6, r.bottom() - 6)):
                p.drawLine(QPointF(cx - 2.5, cy), QPointF(cx + 2.5, cy))
                p.drawLine(QPointF(cx, cy - 2.5), QPointF(cx, cy + 2.5))
        elif des.frame_style == "dot_glass":
            rim = QColor(pal.border_outer)
            rim.setAlpha(175)
            p.setPen(QPen(rim, 1.1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, rad, rad)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal.accent2))
            p.drawEllipse(QPointF(r.left() + 16.0, r.top() + 1.2), 2.0, 2.0)
        else:
            rim = QColor(pal.border_outer)
            rim.setAlpha(195)
            p.setPen(QPen(rim, 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, rad, rad)

        # Bottom-right resize indicator
        acc = QColor(pal.accent)
        acc.setAlpha(165)
        p.setPen(QPen(acc, 1.3))
        p.drawLine(QPointF(r.right() - 10, r.bottom() - 3), QPointF(r.right() - 3, r.bottom() - 10))
        p.drawLine(QPointF(r.right() - 6, r.bottom() - 3), QPointF(r.right() - 3, r.bottom() - 6))
        p.end()
        return pm

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.fillRect(event.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        pal = self._palette
        des = self._design
        dpr = round(max(1.0, float(self.devicePixelRatioF())), 2)
        bg_path = self._cfg.background_image.strip()
        bg_mtime = self._bg_img_mtime
        if bg_path:
            try:
                bg_mtime = os.stat(bg_path).st_mtime
            except OSError:
                bg_mtime = 0.0
        key = (
            self.width(),
            self.height(),
            dpr,
            des.id,
            pal.id,
            self._cfg.accent_override,
            round(self._shell_alpha(), 3),
            self._scanlines_enabled(),
            self._cfg.background_image,
            bg_mtime,
            self._cfg.background_preset,
            self._cfg.background_mode,
            round(self._cfg.background_darkness, 2),
            self._cfg.background_blur,
        )
        if self._shell_cache_pm is None or self._shell_cache_key != key:
            self._shell_cache_pm = self._build_static_shell_pixmap()
            self._shell_cache_key = key

        # HiDPI-exact single blit of cached static shell (zero scanline/dot-grid loops at 30 FPS!)
        er = event.rect()
        p.setClipRect(er)
        p.drawPixmap(0, 0, self._shell_cache_pm)

        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        # Dynamic reactive thermal aura (only when hot)
        if self._cfg.reactive_aura and self._thermal_aura > 0.05 and er.top() <= 58:
            aura_c = QColor(pal.hot if self._thermal_aura > 0.55 else pal.warn)
            aura_c.setAlpha(int(36 * self._thermal_aura))
            ag = QLinearGradient(r.left(), r.top(), r.left(), r.top() + 56.0)
            ag.setColorAt(0.0, aura_c)
            ag.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(QRectF(r.left() + 2.0, r.top() + 2.0, r.width() - 4.0, 54.0), ag)

        # Dynamic top living scan beam comet (only repaints top 5px strip!)
        if des.frame_style in ("bulkhead", "neon_glass", "nerv_chamfer") and er.top() <= 6:
            pad_x = 14.0 if des.frame_style == "nerv_chamfer" else (float(des.window_radius) * 0.5)
            bx, bw = r.left() + pad_x, max(4.0, r.width() - pad_x * 2.0)
            top_grad = QLinearGradient(bx, r.top(), bx + bw, r.top())
            top_grad.setColorAt(0.0, QColor(pal.glow_left))
            top_grad.setColorAt(1.0, QColor(pal.glow_right))
            p.fillRect(QRectF(bx, r.top(), bw, 2.2), top_grad)
            cx = bx + (self._beam_pos - 0.2) * bw
            cw = bw * 0.24
            comet = QLinearGradient(cx - cw * 0.5, r.top(), cx + cw * 0.5, r.top())
            comet.setColorAt(0.0, QColor(255, 255, 255, 0))
            comet.setColorAt(0.5, QColor(255, 255, 255, 210))
            comet.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(QRectF(bx, r.top(), bw, 2.4), comet)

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
        elif event.button() == Qt.MouseButton.RightButton:
            menu = self._build_context_menu(include_show_hide=False)
            menu.exec(event.globalPosition().toPoint())
            menu.deleteLater()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and not self._cfg.locked and (event.buttons() & Qt.MouseButton.LeftButton):
            raw = event.globalPosition().toPoint() - self._drag_offset
            self.move(self._apply_magnetic_snap(raw))
            event.accept()
        else:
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
        if not self._in_auto_fit:
            self._cfg.height = self.height()
        if self._boot_overlay.isVisible():
            self._boot_overlay.setGeometry(self.rect())
        if self.isVisible():
            if IS_LINUX and self._cfg.kwin_blur and not is_wayland_platform() and not self._is_solid_mode():
                try:
                    wid = int(self.winId())
                    blur_key = (wid, True, self.width(), self.height())
                    if blur_key != self._x11_applied_blur:
                        set_kwin_blur(wid, True, self.width(), self.height())
                        self._x11_applied_blur = blur_key
                except Exception:
                    pass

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
        for act in list(menu.actions()):
            sub = act.menu()
            if sub is not None:
                RigbayWindow._cleanup_menu_children(sub)
                act.setMenu(None)
                sub.clear()
                sub.setParent(None)
                sub.deleteLater()
            menu.removeAction(act)
            act.setParent(None)
            act.deleteLater()

    def _populate_context_menu(self, menu: QMenu, include_show_hide: bool = False) -> None:
        self._cleanup_menu_children(menu)
        menu.clear()
        menu.setStyleSheet(build_stylesheet(self._palette, self._design))

        if include_show_hide:
            active_w = self._dock_bar if self._cfg.dock_mode else self
            act_vis = QAction("Hide Rigbay" if active_w.isVisible() else "Show Rigbay", menu)

            def _toggle_vis() -> None:
                if active_w.isVisible():
                    active_w.hide()
                else:
                    active_w.show()
                    active_w.raise_()
                self._rebuild_tray_menu()

            act_vis.triggered.connect(_toggle_vis)
            menu.addAction(act_vis)
            menu.addSeparator()

        # 0) One-Click Composite Profiles (Design + Palette + View + Opacity + Mode + Bar)
        prof_menu = menu.addMenu("Profiles")
        for pname, pspec in self.all_profiles().items():
            desc = pspec.get("description", "")
            lbl = f"{pname}  —  {desc}" if desc else pname
            act = QAction(lbl, prof_menu)
            act.setCheckable(True)
            act.setChecked(self._cfg.active_profile.upper() == pname.upper())
            act.triggered.connect(lambda _c, n=pname: self.apply_profile(n))
            prof_menu.addAction(act)
        prof_menu.addSeparator()
        act_auto_p = QAction("Auto-Switch by Workload (Game / DCC / LLM)", prof_menu)
        act_auto_p.setCheckable(True)
        act_auto_p.setChecked(self._cfg.auto_profile)
        act_auto_p.triggered.connect(self.toggle_auto_profile)
        prof_menu.addAction(act_auto_p)
        prof_menu.addSeparator()
        prof_menu.addAction("+ Save Current as Profile…", self.save_custom_profile_prompt)
        if self._cfg.profiles:
            del_sub = prof_menu.addMenu("Delete Saved Profile")
            for cname in sorted(self._cfg.profiles.keys()):
                del_sub.addAction(cname, lambda n=cname: self.delete_custom_profile(n))

        menu.addSeparator()

        # 1) UI Design (8 Structural Architectures!)
        dmenu = menu.addMenu("UI Design (D)")
        for did in DESIGN_ORDER:
            spec = get_design(did)
            act = QAction(f"{spec.name}  —  {spec.subtitle}", dmenu)
            act.setCheckable(True)
            act.setChecked(self._cfg.design == did)
            act.triggered.connect(lambda _c, d=did: self.set_design(d))
            dmenu.addAction(act)

        # 2) Color Palette (Independent of UI Design!)
        pmenu = menu.addMenu("Color Palette (M)")
        act_auto = QAction("Design Default (Auto)", pmenu)
        act_auto.setCheckable(True)
        act_auto.setChecked(self._cfg.palette == "auto")
        act_auto.triggered.connect(lambda: self.set_palette("auto"))
        pmenu.addAction(act_auto)
        pmenu.addSeparator()
        for pid in PALETTE_ORDER:
            pal = get_theme(pid, self._cfg.accent_override, self._cfg.design)
            act = QAction(f"{pal.name}  —  {pal.subtitle}", pmenu)
            act.setCheckable(True)
            act.setChecked(self._cfg.palette == pid)
            act.triggered.connect(lambda _c, p_id=pid: self.set_palette(p_id))
            pmenu.addAction(act)

        menu.addSeparator()

        # 3) Views
        vmenu = menu.addMenu("Views")
        for vname in self._all_views().keys():
            act = QAction(vname, vmenu)
            act.setCheckable(True)
            act.setChecked(self._cfg.active_view == vname)
            act.triggered.connect(lambda _c, n=vname: self.apply_view(n))
            vmenu.addAction(act)
        vmenu.addSeparator()
        vmenu.addAction("Save Current Layout as Custom View…", self.save_custom_view_prompt)
        vmenu.addAction("Expand All Sections (E)", lambda: self.set_all_expanded(True))
        vmenu.addAction("Collapse All to 1-Line Mini Bar", lambda: self.set_all_expanded(False))
        act_fit = QAction("Auto-Fit Window Height", vmenu)
        act_fit.setCheckable(True)
        act_fit.setChecked(self._cfg.auto_fit)
        act_fit.triggered.connect(self.toggle_auto_fit)
        vmenu.addAction(act_fit)

        # 4) Modules (Show / Hide)
        mmenu = menu.addMenu("Modules")
        for spec in self._profile.modules:
            sec = self._sections.get(spec.id)
            if sec is None:
                continue
            act = QAction(f"{spec.code}  {spec.title}", mmenu)
            act.setCheckable(True)
            act.setChecked(not sec.isHidden())
            act.triggered.connect(lambda chk, mid=spec.id: self.set_module_visible(mid, chk))
            mmenu.addAction(act)

        # 5) Window Position & Behavior
        wmenu = menu.addMenu("Window")
        for key, label in (
            ("top", "Always on Top"),
            ("float", "Normal Floating"),
            ("desktop", "Pin to Desktop (Behind Windows)"),
        ):
            act = QAction(label, wmenu)
            act.setCheckable(True)
            act.setChecked(self._cfg.window_mode == key)
            act.triggered.connect(lambda _c, k=key: self.set_window_mode(k))
            wmenu.addAction(act)
        wmenu.addSeparator()
        act_dock = QAction("Slim Edge Dock Bar (B)", wmenu)
        act_dock.setCheckable(True)
        act_dock.setChecked(self._cfg.dock_mode)
        act_dock.triggered.connect(self.toggle_dock_mode)
        wmenu.addAction(act_dock)
        act_edge = QAction(
            f"Dock Bar Edge: {'Top → Bottom' if self._cfg.dock_edge == 'top' else 'Bottom → Top'}",
            wmenu,
        )
        act_edge.triggered.connect(self.toggle_dock_edge)
        wmenu.addAction(act_edge)
        wmenu.addSeparator()
        snap_menu = wmenu.addMenu("Snap To Corner / Monitor")
        for ckey, clbl in (("tr", "Top-Right"), ("tl", "Top-Left"), ("br", "Bottom-Right"), ("bl", "Bottom-Left")):
            snap_menu.addAction(clbl, lambda k=ckey: self.snap_to_corner(k))
        screens = QApplication.screens()
        if len(screens) > 1:
            snap_menu.addSeparator()
            for sidx, scr in enumerate(screens):
                sname = scr.name() or f"Monitor {sidx + 1}"
                snap_menu.addAction(f"Move to {sname} (Top-Right)", lambda i=sidx: self.snap_to_corner("tr", i))
        act_mag = QAction("Magnetic Edge Snap on Drag", wmenu)
        act_mag.setCheckable(True)
        act_mag.setChecked(self._cfg.magnetic_snap)
        act_mag.triggered.connect(self.toggle_magnetic_snap)
        wmenu.addAction(act_mag)
        wmenu.addSeparator()
        act_lock = QAction("Lock Position (L)", wmenu)
        act_lock.setCheckable(True)
        act_lock.setChecked(self._cfg.locked)
        act_lock.triggered.connect(self.toggle_lock)
        wmenu.addAction(act_lock)
        if self._tray is not None and self._ghost_supported():
            ghost_lbl = "Click-Through Ghost Mode (Windows)" if IS_WINDOWS else "Click-Through Ghost Mode (X11)"
            act_ghost = QAction(ghost_lbl, wmenu)
            act_ghost.setCheckable(True)
            act_ghost.setChecked(self._ghost_mode)
            act_ghost.triggered.connect(self.toggle_ghost_mode)
            wmenu.addAction(act_ghost)

        # 6) Transparency & Background (3 Clean Modes + Terminator-style Background Image!)
        tmenu = menu.addMenu("Transparency & Background")
        rec_mode, status_banner, _ = self._transparency_advice()
        act_status = QAction(status_banner, tmenu)
        act_status.setEnabled(False)
        tmenu.addAction(act_status)
        tmenu.addSeparator()

        for pct in (35, 50, 65, 78, 90, 100):
            plbl = "100% Solid (Transparency Off)" if pct == 100 else f"{pct}% Opacity"
            act = QAction(plbl, tmenu)
            act.setCheckable(True)
            is_cur = (pct == 100 and self._is_solid_mode()) or (
                pct < 100 and not self._is_solid_mode() and abs(self._cfg.opacity - pct / 100.0) < 0.04
            )
            act.setChecked(is_cur)
            act.triggered.connect(
                lambda _c, v=pct / 100.0, solid=(pct == 100): (
                    self.set_opacity_mode("off") if solid else self.set_opacity(v)
                )
            )
            tmenu.addAction(act)
        tmenu.addSeparator()

        for mkey, mlbl in (
            ("off", "Mode: Off (100% Solid — No Compositor Needed)"),
            ("glass", "Mode: Glass (Per-Pixel Translucent)"),
            ("window", "Mode: Window (Full Window Fade)"),
        ):
            lbl = f"{mlbl}  ★ Recommended" if mkey == rec_mode else mlbl
            act = QAction(lbl, tmenu)
            act.setCheckable(True)
            act.setChecked(self._cfg.opacity_mode == mkey)
            act.triggered.connect(lambda _c, mk=mkey: self.set_opacity_mode(mk))
            tmenu.addAction(act)

        tmenu.addSeparator()
        bgmenu = tmenu.addMenu("Background Image & Texture")
        bgmenu.addAction("Choose Custom Image (PNG/JPG/WebP)…", self.choose_background_image)
        if self._cfg.background_image:
            bname = os.path.basename(self._cfg.background_image)[:28]
            bgmenu.addAction(f"Clear Image ({bname})", lambda: self.set_background_image(""))
        bgmenu.addSeparator()
        pmenu_bg = bgmenu.addMenu("Built-in Subtle Texture (Low-Noise)")
        for pkey, plbl in (
            ("none", "None (Clean Glass)"),
            ("blueprint", "Blueprint Architectural Grid"),
            ("hexmesh", "NERV Tactical Hex Mesh"),
            ("starfield", "Starfield & Subtle Nebula"),
            ("topo", "Topographic Contours"),
        ):
            act = QAction(plbl, pmenu_bg)
            act.setCheckable(True)
            act.setChecked(self._cfg.background_preset == pkey)
            act.triggered.connect(lambda _c, k=pkey: self.set_background_preset(k))
            pmenu_bg.addAction(act)

        fmenu_bg = bgmenu.addMenu("Image Fit Mode")
        for fkey, flbl in (
            ("fill", "Scale & Crop (Fill)"),
            ("fit", "Scale & Fit"),
            ("stretch", "Stretch"),
            ("tile", "Tile"),
        ):
            act = QAction(flbl, fmenu_bg)
            act.setCheckable(True)
            act.setChecked(self._cfg.background_mode == fkey)
            act.triggered.connect(lambda _c, k=fkey: self.set_background_mode(k))
            fmenu_bg.addAction(act)

        dmenu_bg = bgmenu.addMenu("Image Darkness / Readability Tint")
        for dpct, dlbl in (
            (55, "55% Tint (Vivid Artwork)"),
            (68, "68% Tint (Balanced)"),
            (78, "78% Tint (Clean Readability · Default)"),
            (86, "86% Tint (Subtle Mood)"),
            (92, "92% Tint (Ultra-Subtle)"),
        ):
            act = QAction(dlbl, dmenu_bg)
            act.setCheckable(True)
            act.setChecked(abs(self._cfg.background_darkness - dpct / 100.0) < 0.04)
            act.triggered.connect(lambda _c, v=dpct / 100.0: self.set_background_darkness(v))
            dmenu_bg.addAction(act)

        act_bblur = QAction("Soft Readability Blur on Custom Images", bgmenu)
        act_bblur.setCheckable(True)
        act_bblur.setChecked(self._cfg.background_blur)
        act_bblur.triggered.connect(self.toggle_background_blur)
        bgmenu.addAction(act_bblur)

        tmenu.addSeparator()
        if IS_LINUX and not is_wayland_platform():
            tmenu.addAction("Resume KDE KWin Compositor", self._resume_kwin_action)
            act_blur = QAction("KWin Frosted Blur (X11)", tmenu)
            act_blur.setCheckable(True)
            act_blur.setChecked(self._cfg.kwin_blur)
            act_blur.triggered.connect(self.toggle_kwin_blur)
            tmenu.addAction(act_blur)
        elif IS_WINDOWS:
            act_blur = QAction("Windows 11 DWM Acrylic Blur", tmenu)
            act_blur.setCheckable(True)
            act_blur.setChecked(self._cfg.kwin_blur)
            act_blur.triggered.connect(self.toggle_kwin_blur)
            tmenu.addAction(act_blur)
        diag_lbl = (
            "Wayland Diagnostics & KWin Rule Tip…"
            if is_wayland_platform()
            else ("Live X11 Diagnostics…" if IS_LINUX else "Display & Transparency Diagnostics…")
        )
        tmenu.addAction(diag_lbl, self.show_transparency_diagnostics)

        # 7) Display & Speed
        smenu = menu.addMenu("Display & Speed")
        for ms, lbl in ((500, "Refresh: 0.5s (Fast)"), (1000, "Refresh: 1.0s (Balanced)"), (2000, "Refresh: 2.0s (Ultra-Light)")):
            act = QAction(lbl, smenu)
            act.setCheckable(True)
            act.setChecked(self._cfg.refresh_ms == ms)
            act.triggered.connect(lambda _c, m=ms: self.set_refresh_ms(m))
            smenu.addAction(act)
        smenu.addSeparator()
        act_anim = QAction("Smooth 30 FPS Animations (A)", smenu)
        act_anim.setCheckable(True)
        act_anim.setChecked(self._cfg.animations)
        act_anim.triggered.connect(self.toggle_animations)
        smenu.addAction(act_anim)
        act_scan = QAction("CRT Scanlines (S)", smenu)
        act_scan.setCheckable(True)
        act_scan.setChecked(self._scanlines_enabled())
        act_scan.triggered.connect(self.toggle_scanlines)
        smenu.addAction(act_scan)
        act_aura = QAction("Reactive Telemetry Aura (Tok/s + Thermal)", smenu)
        act_aura.setCheckable(True)
        act_aura.setChecked(self._cfg.reactive_aura)
        act_aura.triggered.connect(self.toggle_reactive_aura)
        smenu.addAction(act_aura)
        act_tray = QAction("Show System Tray Icon", smenu)
        act_tray.setCheckable(True)
        act_tray.setChecked(self._cfg.show_tray)
        act_tray.triggered.connect(self.toggle_tray)
        smenu.addAction(act_tray)
        smenu.addSeparator()
        cmenu = smenu.addMenu("CPU Core Meter")
        for ckey, clbl in (
            ("htop", "htop Bars (USR / SYS / IOWait)"),
            ("heat", "High-Core Heatmap Grid (32–256T+)"),
            ("eq", "Compact Spectrum Equalizer"),
        ):
            act = QAction(clbl, cmenu)
            act.setCheckable(True)
            act.setChecked(self._cfg.cpu_view == ckey)
            act.triggered.connect(lambda _c, k=ckey: self.set_cpu_view(k))
            cmenu.addAction(act)
        smenu.addSeparator()
        act_peaks = QAction("Session Benchmark Peaks Strip (P)", smenu)
        act_peaks.setCheckable(True)
        act_peaks.setChecked(self._cfg.show_peaks)
        act_peaks.triggered.connect(self.toggle_peaks)
        smenu.addAction(act_peaks)
        smenu.addAction("Copy Session Peak Report (Markdown)", self.copy_peak_report)
        smenu.addAction("Set Local LLM API Key…", self.set_llm_api_key_prompt)
        if IS_WINDOWS:
            smenu.addAction("Setup Windows Temps & Fans (LibreHardwareMonitor)…", self.show_windows_lhm_setup)

        menu.addSeparator()
        menu.addAction("Command Palette (/ or Ctrl+K)", self.open_command_palette)
        menu.addAction("Keybindings & Help (?)", self.toggle_help_overlay)
        menu.addSeparator()
        menu.addAction("Quit Rigbay", self.quit_app)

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

    def quit_app(self) -> None:
        if self._quitting:
            self._shutdown_workers()
            return
        self._quitting = True
        self._save_debounce_timer.stop()
        if self._auto_saved_baseline is not None:
            base = self._auto_saved_baseline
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
        if not is_wayland_platform() and self._was_ever_shown and not self.isMinimized():
            pos = self.pos()
            self._cfg.x = pos.x()
            self._cfg.y = pos.y()
        cli_base = getattr(self, "_cli_baseline", None)
        if isinstance(cli_base, dict) and cli_base and not self._cfg._ephemeral:
            field_names = {f.name for f in dataclasses.fields(self._cfg)}
            overrides = {k: v for k, v in cli_base.items() if k in field_names}
            save_cfg = dataclasses.replace(self._cfg, **overrides) if overrides else self._cfg
            save_cfg.save()
        else:
            self._cfg.save()
        self._shutdown_workers()
        if self._tray is not None:
            self._tray.hide()
        app = QApplication.instance()
        if app:
            app.quit()

    def closeEvent(self, event) -> None:  # noqa: N802
        # Never kill telemetry workers if window is simply closing/hiding to system tray!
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
