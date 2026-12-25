"""Slim 42px horizontal Edge Dock ticker bar mode for Rigbay."""

from __future__ import annotations

import logging
import math

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from ..collectors import GpuMetrics, LlmMetrics, NetworkSnapshot, StorageSnapshot, SystemSnapshot
from ..config import AlertThresholds
from ..platform_os import IS_LINUX, IS_WINDOWS, set_windows_dwm_blur
from ..theme import DESIGNS, ThemePalette, UIDesignSpec, build_stylesheet, is_light_palette, thermal_color
from ..x11_effects import is_wayland_platform, set_kwin_blur, set_x11_window_opacity
from .widgets import mono_font, set_style_cached

_LOG = logging.getLogger(__name__)


class _DockPill(QFrame):
    """Clickable single-metric telemetry pill inside EdgeDockBar."""

    clicked = pyqtSignal(str)

    def __init__(self, module_id: str, label: str, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.module_id = module_id
        self._palette = palette
        self._design = DESIGNS["romulus"]
        self._accent = palette.accent
        self._hovered = False
        self._pressed = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedHeight(26)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 0, 7, 0)
        lay.setSpacing(5)

        self._k = QLabel(label)
        self._k.setFont(mono_font(7, bold=True))
        self._k.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._v = QLabel("—")
        self._v.setFont(mono_font(8, bold=True))
        self._v.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._k)
        lay.addWidget(self._v)
        self.apply_design_and_theme(self._design, palette)

    def set_reading(self, value_text: str, accent_hex: str | None = None, tooltip: str = "") -> None:
        new_accent = accent_hex or self._palette.accent
        changed = (value_text != self._v.text()) or (new_accent != self._accent)
        if value_text != self._v.text():
            self._v.setText(value_text)
        self._accent = new_accent
        set_style_cached(self._v, f"color: {self._accent}; background: transparent;")
        if tooltip and tooltip != self.toolTip():
            self.setToolTip(tooltip)
        if changed:
            self.update()

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        lay = self.layout()
        if lay is not None:
            if design.id == "dotmatrix":
                lay.setContentsMargins(12, 0, 8, 0)
            elif design.frame_style == "nerv_chamfer":
                lay.setContentsMargins(9, 0, 9, 0)
            else:
                lay.setContentsMargins(7, 0, 7, 0)
        set_style_cached(self._k, f"color: {palette.text_muted}; background: transparent;")
        set_style_cached(self._v, f"color: {self._accent or palette.text_primary}; background: transparent;")
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or not self._pressed:
            super().mouseReleaseEvent(event)
            return
        self._pressed = False
        if self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.module_id)
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        rad = float(self._design.button_radius)
        bg = QColor(pal.bg_card_alt)
        bg.setAlpha((195 if self._hovered else 155) if is_light_palette(pal) else (155 if self._hovered else 92))
        rim = QColor(self._accent if self._hovered else pal.border_subtle)
        rim.setAlpha(210 if self._hovered else 135)

        if self._design.frame_style == "nerv_chamfer":
            ch = 4.5
            poly = QPolygonF(
                [
                    QPointF(r.left() + ch, r.top()),
                    r.topRight(),
                    QPointF(r.right() - ch, r.bottom()),
                    r.bottomLeft(),
                ]
            )
            p.setPen(QPen(rim, 1.0))
            p.setBrush(bg)
            p.drawPolygon(poly)
            return
        if self._design.frame_style == "lcars_frame":
            p.setPen(QPen(QColor(pal.accent2 if self._hovered else pal.accent), 1.1))
            p.setBrush(bg)
            p.drawRoundedRect(r, r.height() * 0.5, r.height() * 0.5)
            return

        p.setPen(QPen(rim, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(r, rad, rad)
        if self._design.id == "dotmatrix":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._accent))
            p.drawEllipse(QPointF(r.left() + 6.0, r.center().y()), 1.8, 1.8)


class EdgeDockBar(QWidget):
    """
    Ultra-slim 42px horizontal telemetry ticker bar docked along top or bottom monitor edge.
    Clicking any telemetry pill expands the full Rigbay HUD focused on that module.
    """

    restore_full_requested = pyqtSignal()
    module_clicked = pyqtSignal(str)
    edge_toggle_requested = pyqtSignal()
    design_cycle_requested = pyqtSignal()
    context_menu_requested = pyqtSignal(QPoint)
    close_requested = pyqtSignal()
    visibility_changed = pyqtSignal(bool)
    drag_finished = pyqtSignal()

    def __init__(
        self,
        palette: ThemePalette,
        design: UIDesignSpec,
        window_flags: Qt.WindowType,
        edge: str = "top",
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent, window_flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setWindowTitle("Rigbay Bar")
        self.setFixedHeight(42)

        self._palette = palette
        self._design = design
        self._thresholds = thresholds or AlertThresholds()
        self._edge = edge if edge in ("top", "bottom") else "top"
        self._shell_alpha = 0.78
        self._drag_offset: QPoint | None = None
        self._locked = False
        self._pulse = 0.5
        self._beam_pos = 0.2
        self._has_caution = False
        self._x11_applied_op: tuple[int, float] | None = None
        self._x11_applied_blur: tuple[int, bool, int, int] | None = None
        self._dwm_applied_blur: tuple[int, bool] | None = None
        self._pills: dict[str, _DockPill] = {}
        self._pill_sig: tuple[str, ...] = ()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 8, 6)
        lay.setSpacing(6)

        self._brand = QLabel("■ RIGBAY")
        self._brand.setFont(mono_font(8, bold=True))
        self._brand.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._brand)

        self._caution_dot = QLabel("▲")
        self._caution_dot.setFont(mono_font(9, bold=True))
        self._caution_dot.setVisible(False)
        lay.addWidget(self._caution_dot)

        self._pills_lay = QHBoxLayout()
        self._pills_lay.setContentsMargins(0, 0, 0, 0)
        self._pills_lay.setSpacing(5)
        lay.addLayout(self._pills_lay, 1)
        self._build_buttons(lay)
        self.apply_design_and_theme(design, palette)

    def _build_buttons(self, lay: QHBoxLayout) -> None:
        self._btn_edge = QPushButton("▲" if self._edge == "top" else "▼")
        self._btn_edge.setFixedSize(22, 24)
        self._btn_edge.setToolTip("Snap bar between Top and Bottom monitor edge")
        self._btn_edge.clicked.connect(self.edge_toggle_requested.emit)

        self._btn_ui = QPushButton("UI")
        self._btn_ui.setFixedHeight(24)
        self._btn_ui.setToolTip("Cycle UI Design (D)")
        self._btn_ui.clicked.connect(self.design_cycle_requested.emit)

        self._btn_full = QPushButton("FULL")
        self._btn_full.setFixedHeight(24)
        self._btn_full.setToolTip("Expand to Full Rigbay HUD (Shortcut: B)")
        self._btn_full.clicked.connect(self.restore_full_requested.emit)

        self._btn_close = QPushButton("×")
        self._btn_close.setFixedSize(22, 24)
        self._btn_close.setToolTip("Hide to tray / Quit")
        self._btn_close.clicked.connect(self.close_requested.emit)

        for b in (self._btn_edge, self._btn_ui, self._btn_full, self._btn_close):
            lay.addWidget(b)

    def set_thresholds(self, thresholds: AlertThresholds) -> None:
        self._thresholds = thresholds

    def set_locked(self, locked: bool) -> None:
        self._locked = locked

    def set_edge(self, edge: str) -> None:
        self._edge = edge if edge in ("top", "bottom") else "top"
        self._btn_edge.setText("▲" if self._edge == "top" else "▼")
        self.snap_to_edge()

    def _safe_win_id(self) -> int:
        try:
            return int(self.winId())
        except (RuntimeError, ValueError, TypeError) as exc:
            _LOG.debug("EdgeDockBar.winId failed: %s", exc)
            return 0

    def _sync_x11_opacity(self, win_opacity: float, blur: bool) -> None:
        wid = self._safe_win_id()
        if not wid:
            return
        op_key = (wid, round(win_opacity, 3))
        if op_key != self._x11_applied_op:
            set_x11_window_opacity(wid, win_opacity)
            self._x11_applied_op = op_key
        want_blur = bool(blur)
        blur_key = (wid, want_blur, self.width() if want_blur else 0, self.height() if want_blur else 0)
        if blur_key != self._x11_applied_blur:
            if want_blur:
                set_kwin_blur(wid, True, self.width(), self.height())
            else:
                set_kwin_blur(wid, False)
            self._x11_applied_blur = blur_key

    def _sync_windows_blur(self, blur: bool) -> None:
        wid = self._safe_win_id()
        if not wid:
            return
        dwm_key = (wid, bool(blur))
        if dwm_key != self._dwm_applied_blur:
            set_windows_dwm_blur(wid, bool(blur))
            self._dwm_applied_blur = dwm_key

    def set_opacity(self, shell_alpha: float, win_opacity: float, blur: bool = False) -> None:
        self._shell_alpha = max(0.18, min(1.0, float(shell_alpha)))
        self.setWindowOpacity(win_opacity)
        if self.isVisible():
            if IS_LINUX and not is_wayland_platform():
                self._sync_x11_opacity(win_opacity, blur)
            elif IS_WINDOWS:
                self._sync_windows_blur(blur)
        self.update()

    def set_window_flags_clean(self, flags: Qt.WindowType, keep_visible: bool) -> None:
        saved_pos = self.pos()
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        if not is_wayland_platform():
            self.move(saved_pos)
        self._x11_applied_op = None
        self._x11_applied_blur = None
        self._dwm_applied_blur = None
        if keep_visible:
            self.show()

    def snap_to_edge(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        hint_w = max(620, self.sizeHint().width() + 18)
        w = min(geo.width() - 32, hint_w)
        self.resize(w, 42)
        x = geo.left() + max(0, (geo.width() - w) // 2)
        y = (geo.top() + 8) if self._edge == "top" else (geo.bottom() - 42 - 8)
        self.move(x, y)

    def _ensure_pills(self, spec_keys: list[tuple[str, str]]) -> None:
        sig = tuple(k for k, _ in spec_keys)
        if sig == self._pill_sig:
            return
        self._pill_sig = sig
        while self._pills_lay.count():
            it = self._pills_lay.takeAt(0)
            if it is None:
                continue
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._pills.clear()
        for mid, lbl in spec_keys:
            pill = _DockPill(mid, lbl, self._palette, self)
            pill.apply_design_and_theme(self._design, self._palette)
            pill.clicked.connect(self.module_clicked.emit)
            self._pills[mid] = pill
            self._pills_lay.addWidget(pill)
        self._pills_lay.addStretch(1)

    @staticmethod
    def _build_spec_keys(
        gpus: list[GpuMetrics], sto_snap: StorageSnapshot, net_snap: NetworkSnapshot | None
    ) -> list[tuple[str, str]]:
        keys: list[tuple[str, str]] = [(f"gpu:{g.index}", f"GPU{g.index}") for g in gpus]
        keys.append(("cpu", "CPU"))
        keys.append(("memory", "RAM"))
        if sto_snap.disks or sto_snap.mounts:
            keys.append(("storage", "IO"))
        if net_snap is not None and (net_snap.interfaces or net_snap.services):
            keys.append(("network", "NET"))
        return keys

    @staticmethod
    def _gpu_extra_tag(g: GpuMetrics, llm: LlmMetrics | None, llm_gpu_index: int) -> str:
        if llm is not None and llm.active and g.index == llm_gpu_index:
            return f" ⚡{llm.tok_per_s:.0f}t/s" if llm.tok_per_s >= 0.5 else f" {llm.engine[:4]}"
        if g.processes and g.processes[0].tag == "LLM":
            return " LLM"
        if g.processes and g.processes[0].tag == "DCC":
            return f" {g.processes[0].name.split()[0][:6].upper()}"
        return ""

    def _update_gpu_pills(self, gpus: list[GpuMetrics], llm: LlmMetrics | None, llm_gpu_index: int) -> None:
        pal = self._palette
        gpu_hot = self._thresholds.gpu_temp_c
        gpu_warn = max(50.0, gpu_hot - 10.0)
        for g in gpus:
            pill = self._pills.get(f"gpu:{g.index}")
            if pill is None:
                continue
            ug = g.vram_used_mib / 1024.0
            t_s = f"{g.temp_c:.0f}°" if g.temp_c is not None else "—"
            extra = self._gpu_extra_tag(g, llm, llm_gpu_index)
            col = thermal_color(g.temp_c, pal, gpu_warn, gpu_hot)
            pill.set_reading(
                f"{t_s} {g.util_gpu_pct:.0f}% {ug:.1f}G{extra}",
                accent_hex=col,
                tooltip=f"{g.name} · Click to expand full HUD",
            )

    def _update_sys_pills(
        self, sys_snap: SystemSnapshot, sto_snap: StorageSnapshot, net_snap: NetworkSnapshot | None
    ) -> None:
        pal = self._palette
        cpu_hot = self._thresholds.cpu_temp_c
        cpu_warn = max(55.0, cpu_hot - 13.0)
        cpu_p = self._pills.get("cpu")
        if cpu_p is not None:
            ct = f"{sys_snap.cpu.temp_c:.0f}° " if sys_snap.cpu.temp_c is not None else ""
            cpu_p.set_reading(
                f"{ct}{sys_snap.cpu.util_total_pct:.0f}%",
                accent_hex=thermal_color(sys_snap.cpu.temp_c, pal, cpu_warn, cpu_hot),
                tooltip=f"{sys_snap.cpu.model} · Click to expand",
            )

        mem_p = self._pills.get("memory")
        if mem_p is not None:
            m = sys_snap.memory
            base_ram = self._thresholds.ram_avail_gib
            ram_hot = min(base_ram, max(1.0, m.total_gib * 0.15)) if m.total_gib > 0 else base_ram
            ram_warn = max(ram_hot + 4.0, ram_hot * 2.0)
            mcol = pal.hot if m.available_gib < ram_hot else (pal.warn if m.available_gib < ram_warn else pal.accent)
            mem_p.set_reading(
                f"{m.used_app_gib:.0f}/{m.total_gib:.0f}G",
                accent_hex=mcol,
                tooltip=f"Available: {m.available_gib:.1f} GiB · Click to expand",
            )

        io_p = self._pills.get("storage")
        if io_p is not None:
            iops = sto_snap.total_read_iops + sto_snap.total_write_iops
            io_p.set_reading(
                f"{iops:.0f} IOPS",
                accent_hex=pal.accent2 if iops >= 200 else pal.text_secondary,
                tooltip=f"R {sto_snap.total_read_mb_s:.1f} · W {sto_snap.total_write_mb_s:.1f} MB/s",
            )

        net_p = self._pills.get("network")
        if net_p is not None and net_snap is not None:
            active_net = (net_snap.total_rx_mbps + net_snap.total_tx_mbps) > 1.0
            net_p.set_reading(
                f"↓{net_snap.total_rx_mbps:.1f} ↑{net_snap.total_tx_mbps:.1f}M",
                accent_hex=pal.accent if active_net else pal.text_secondary,
                tooltip=f"{net_snap.primary_iface} · {len(net_snap.services)} local services",
            )

    def _update_caution_dot(self, caution_alerts: list[str]) -> None:
        self._has_caution = bool(caution_alerts)
        self._caution_dot.setVisible(self._has_caution)
        if not self._has_caution:
            return
        tip = "CAUTION: " + " · ".join(caution_alerts)
        if tip != self._caution_dot.toolTip():
            self._caution_dot.setToolTip(tip)
        set_style_cached(self._caution_dot, f"color: {self._palette.hot}; background: transparent;")

    def update_telemetry(
        self,
        gpus: list[GpuMetrics],
        sys_snap: SystemSnapshot,
        sto_snap: StorageSnapshot,
        net_snap: NetworkSnapshot | None,
        llm: LlmMetrics | None,
        llm_gpu_index: int,
        caution_alerts: list[str],
    ) -> None:
        self._ensure_pills(self._build_spec_keys(gpus, sto_snap, net_snap))
        self._update_gpu_pills(gpus, llm, llm_gpu_index)
        self._update_sys_pills(sys_snap, sto_snap, net_snap)
        self._update_caution_dot(caution_alerts)

    def step_animation(self, dt: float, elapsed: float) -> None:
        if not self._has_caution and self._design.frame_style not in ("bulkhead", "neon_glass", "nerv_chamfer"):
            return
        self._pulse = 0.5 + 0.5 * math.sin(elapsed * 4.5)
        self._beam_pos = (self._beam_pos + dt * 0.22) % 1.4
        if self.isVisible():
            self.update()

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self.setStyleSheet(build_stylesheet(palette, design))
        self._brand.setText(f"{design.brand_glyph} RIGBAY")
        self._brand.setStyleSheet(f"color: {palette.accent}; letter-spacing: 1.5px; background: transparent;")
        self._btn_ui.setText(design.short_tag)
        for pill in self._pills.values():
            pill.apply_design_and_theme(design, palette)
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self._locked:
            if is_wayland_platform():
                wh = self.windowHandle()
                if wh is not None and wh.startSystemMove():
                    event.accept()
                    return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.context_menu_requested.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        event.ignore()
        self.close_requested.emit()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and not self._locked and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.visibility_changed.emit(True)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None:
            self._drag_offset = None
            self.drag_finished.emit()
        super().mouseReleaseEvent(event)

    @staticmethod
    def _build_clip_path(r: QRectF, des: UIDesignSpec, rad: float) -> QPainterPath:
        clip = QPainterPath()
        if des.frame_style == "nerv_chamfer":
            ch = 9.0
            clip.addPolygon(
                QPolygonF(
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
            )
            return clip
        if rad > 0:
            clip.addRoundedRect(r, rad, rad)
        else:
            clip.addRect(r)
        return clip

    def _paint_frame_accent(self, p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette) -> None:
        if des.frame_style == "lcars_frame":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal.accent))
            p.drawRect(QRectF(r.left(), r.top(), 6.0, r.height()))
            p.setBrush(QColor(pal.accent2))
            p.drawRect(QRectF(r.right() - 6.0, r.top(), 6.0, r.height()))
            return
        if des.frame_style not in ("bulkhead", "neon_glass", "nerv_chamfer"):
            return
        grad = QLinearGradient(r.left(), r.top(), r.right(), r.top())
        grad.setColorAt(0.0, QColor(pal.glow_left))
        grad.setColorAt(1.0, QColor(pal.glow_right))
        p.fillRect(QRectF(r.left(), r.top(), r.width(), 2.0), grad)
        cx = r.left() + (self._beam_pos - 0.2) * r.width()
        cw = r.width() * 0.22
        comet = QLinearGradient(cx - cw * 0.5, r.top(), cx + cw * 0.5, r.top())
        comet.setColorAt(0.0, QColor(255, 255, 255, 0))
        comet.setColorAt(0.5, QColor(255, 255, 255, 210))
        comet.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(QRectF(r.left(), r.top(), r.width(), 2.2), comet)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.fillRect(self.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        pal = self._palette
        des = self._design
        rad = min(14.0, float(des.window_radius))
        clip = self._build_clip_path(r, des, rad)

        p.setClipPath(clip)
        bg = QColor(pal.bg_shell)
        bg.setAlphaF(min(0.96, self._shell_alpha + 0.14) if is_light_palette(pal) else self._shell_alpha)
        p.fillRect(r, bg)
        self._paint_frame_accent(p, r, des, pal)
        p.setClipping(False)

        rim_col = QColor(pal.hot if self._has_caution else pal.border_outer)
        rim_col.setAlpha(int(180 + 65 * self._pulse) if self._has_caution else 210)
        p.setPen(QPen(rim_col, 1.3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if des.frame_style == "nerv_chamfer":
            p.drawPath(clip)
        elif rad > 0:
            p.drawRoundedRect(r, rad, rad)
        else:
            p.drawRect(r)
