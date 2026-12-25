"""Translucent overlays & status strips: CautionBanner, SessionPeakStrip, CommandPaletteOverlay, HelpOverlay."""

from __future__ import annotations

import math

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..platform_os import IS_WINDOWS
from ..theme import DESIGNS, ThemePalette, UIDesignSpec, is_light_palette, mono_css_stack
from .widget_utils import mono_font, schedule_once


class CautionBanner(QFrame):
    """Pulsing thermal / memory / VRAM caution strip triggered automatically when thresholds trip."""

    clicked = pyqtSignal(str)
    dismissed = pyqtSignal()

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = DESIGNS["romulus"]
        self._alerts: list[str] = []
        self._alert_keys: tuple[str, ...] = ()
        self._target_mod: str = ""
        self._pulse = 0.5
        self._dismissed_keys: set[str] = set()
        self.setFixedHeight(23)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setVisible(False)

    def set_alerts(self, alerts: list[str], target_module: str = "", alert_keys: list[str] | None = None) -> bool:
        """Update active caution alerts. Dismissal is keyed on stable alert_keys so drift won't re-pop."""
        keys = tuple(alert_keys) if alert_keys is not None else tuple(alerts)
        was_vis = self.isVisible()
        if not alerts:
            self._alerts = []
            self._alert_keys = ()
            self._target_mod = ""
            self._dismissed_keys.clear()
            self.setVisible(False)
            return was_vis != self.isVisible()

        active_set = set(keys)
        self._dismissed_keys &= active_set
        self._alerts = list(alerts)
        self._alert_keys = keys
        self._target_mod = target_module
        if not active_set.issubset(self._dismissed_keys):
            self.setVisible(True)
        self.setToolTip("Click to jump to module · Right-click to dismiss caution banner")
        self.update()
        return was_vis != self.isVisible()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        if not self.isVisible():
            return False
        self._pulse = 0.5 + 0.5 * math.sin(elapsed * 6.5)
        self.update()
        return True

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            event.accept()
        else:
            super().mousePressEvent(event)

    def _dismiss(self) -> None:
        self._dismissed_keys = set(self._alert_keys or self._alerts)
        self.setVisible(False)
        self.dismissed.emit()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        btn = event.button()
        if btn == Qt.MouseButton.RightButton:
            self._dismiss()
            event.accept()
            return
        if btn != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        if event.position().x() >= self.width() - 22:
            self._dismiss()
        else:
            self.clicked.emit(self._target_mod)
        event.accept()

    def _paint_chevrons(self, p: QPainter, path: QPainterPath, r: QRectF, hot: QColor) -> None:
        p.save()
        p.setClipPath(path)
        stripe = QColor(hot)
        stripe.setAlpha(int(120 + 90 * self._pulse))
        p.setPen(QPen(stripe, 3.0))
        for sx in range(-6, 26, 8):
            p.drawLine(QPointF(r.left() + sx, r.bottom()), QPointF(r.left() + sx + 10, r.top()))
        p.restore()

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._alerts:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        rad = min(6.0, float(self._design.button_radius))

        hot = QColor(pal.hot)
        bg = QColor(hot)
        bg.setAlpha(int(48 + 38 * self._pulse))

        path = QPainterPath()
        if rad > 0:
            path.addRoundedRect(r, rad, rad)
        else:
            path.addRect(r)
        p.fillPath(path, bg)
        self._paint_chevrons(p, path, r, hot)

        rim = QColor(hot)
        rim.setAlpha(int(175 + 75 * self._pulse))
        p.setPen(QPen(rim, 1.1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        msg = " ▲ CAUTION // " + " · ".join(self._alerts[:3])
        p.setPen(QColor(pal.text_primary))
        p.setFont(mono_font(8, bold=True))
        p.drawText(QRectF(r.left() + 26.0, r.top(), r.width() - 46.0, r.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, msg)
        p.setPen(QColor(pal.hot))
        p.drawText(QRectF(r.right() - 20.0, r.top(), 18.0, r.height()), Qt.AlignmentFlag.AlignCenter, "×")


class SessionPeakStrip(QFrame):
    """Toggleable session benchmark peak-hold bar with 1-click Copy Markdown Report & Reset."""

    copy_requested = pyqtSignal()
    reset_requested = pyqtSignal()

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = DESIGNS["romulus"]
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedHeight(25)
        self.setVisible(False)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 2, 5, 2)
        lay.setSpacing(5)

        self._tag = QLabel("PEAKS")
        self._tag.setFont(mono_font(7, bold=True))
        self._val = QLabel("COLLECTING…")
        self._val.setFont(mono_font(7, bold=True))
        self._val.setMinimumWidth(0)
        self._val.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self._btn_copy = QPushButton("COPY")
        self._btn_copy.setFixedHeight(17)
        self._btn_copy.setToolTip("Copy Markdown session peak report to clipboard")
        self._btn_copy.clicked.connect(self.copy_requested.emit)

        self._btn_rst = QPushButton("RST")
        self._btn_rst.setFixedHeight(17)
        self._btn_rst.setToolTip("Reset session highs/lows")
        self._btn_rst.clicked.connect(self.reset_requested.emit)

        lay.addWidget(self._tag)
        lay.addWidget(self._val, 1)
        lay.addWidget(self._btn_copy)
        lay.addWidget(self._btn_rst)
        self.apply_design_and_theme(self._design, palette)

    def set_summary(self, text: str) -> None:
        self._val.setText(text)

    def _reset_copy_btn(self) -> None:
        self._btn_copy.setText("COPY")

    def flash_copied(self) -> None:
        self._btn_copy.setText("OK!")
        schedule_once(self, 1100, self._reset_copy_btn)

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self._tag.setStyleSheet(
            f"color: {palette.bg_ink}; background: {palette.accent2}; padding: 0px 4px;"
            f"border-radius: {min(4, design.button_radius)}px;"
        )
        self._val.setStyleSheet(f"color: {palette.text_primary}; background: transparent;")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        rad = min(7.0, float(self._design.button_radius))
        bg = QColor(pal.bg_card_alt)
        bg.setAlpha(155 if is_light_palette(pal) else 105)
        rim = QColor(pal.accent2)
        rim.setAlpha(155)
        p.setPen(QPen(rim, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(r, rad, rad)


class CommandPaletteOverlay(QFrame):
    """Inline translucent fuzzy Command Palette (/ or Ctrl+K) for instant keyboard control."""

    command_chosen = pyqtSignal(str, str)  # (action_id, raw_query)

    def __init__(self, palette: ThemePalette, parent: QWidget) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = DESIGNS["romulus"]
        self._commands: list[tuple[str, str, str]] = []  # (id, label, keywords)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setVisible(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        self._title = QLabel("▸ COMMAND PALETTE  (ESC TO CLOSE)")
        self._title.setFont(mono_font(8, bold=True))
        hdr.addWidget(self._title)
        hdr.addStretch(1)
        lay.addLayout(hdr)

        self._input = QLineEdit()
        self._input.setPlaceholderText("Type: nerv, lcars, eink, bar, dcc, reclaim, opacity 55, snap tr, peaks…")
        self._input.textChanged.connect(self._refilter)
        self._input.returnPressed.connect(self._run_selected)
        self._input.installEventFilter(self)
        lay.addWidget(self._input)

        self._list = QListWidget()
        self._list.setMaximumHeight(210)
        self._list.setFrameShape(QFrame.Shape.NoFrame)
        self._list.itemActivated.connect(lambda _it: self._run_selected())
        self._list.itemClicked.connect(lambda _it: self._run_selected())
        lay.addWidget(self._list)

        self.apply_design_and_theme(self._design, palette)

    def set_commands(self, commands: list[tuple[str, str, str]]) -> None:
        self._commands = list(commands)
        self._refilter(self._input.text())

    def open_palette(self) -> None:
        par = self.parentWidget()
        if par is not None:
            w = min(max(240, par.width() - 12), max(320, par.width() - 28))
            y = min(34, max(6, par.height() // 8))
            h = min(285, max(40, par.height() - y - 6))
            x = max(6, (par.width() - w) // 2)
            self.setGeometry(x, y, w, h)
        self._input.clear()
        self._refilter("")
        self.raise_()
        self.setVisible(True)
        self._input.setFocus()

    def close_palette(self) -> None:
        self.setVisible(False)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is not self._input or event.type() != QEvent.Type.KeyPress:
            return super().eventFilter(obj, event)
        k = event.key()
        if k == Qt.Key.Key_Escape:
            self.close_palette()
            return True
        if k == Qt.Key.Key_Down:
            row = self._list.currentRow()
            if row + 1 < self._list.count():
                self._list.setCurrentRow(row + 1)
            return True
        if k == Qt.Key.Key_Up:
            row = self._list.currentRow()
            if row > 0:
                self._list.setCurrentRow(row - 1)
            return True
        return super().eventFilter(obj, event)

    def _refilter(self, query: str) -> None:
        q = query.strip().lower()
        tokens = q.split()
        self._list.clear()

        if len(tokens) == 2 and tokens[0] in ("opacity", "op", "alpha") and tokens[1].isdigit():
            pct = max(25, min(100, int(tokens[1])))
            it = QListWidgetItem(f"Set Opacity → {pct}%")
            it.setData(Qt.ItemDataRole.UserRole, f"opacity:{pct}")
            self._list.addItem(it)

        for cid, label, kw in self._commands:
            hay = f"{label} {kw} {cid}".lower()
            if all(t in hay for t in tokens):
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, cid)
                self._list.addItem(it)

        if self._list.count() > 0:
            self._list.setCurrentRow(0)

    def _run_selected(self) -> None:
        if self.isHidden():
            return
        it = self._list.currentItem()
        q = self._input.text().strip()
        self.close_palette()
        if it is None:
            return
        cid = str(it.data(Qt.ItemDataRole.UserRole) or "")
        if cid:
            self.command_chosen.emit(cid, q)

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self._title.setStyleSheet(f"color: {palette.accent}; background: transparent;")
        self._list.setStyleSheet(
            f"""
            QListWidget {{
                background: transparent;
                border: none;
                outline: none;
                font-family: {mono_css_stack()};
                font-size: 9px;
                color: {palette.text_primary};
            }}
            QListWidget::item {{
                padding: 4px 6px;
                border-radius: {min(5, design.button_radius)}px;
            }}
            QListWidget::item:selected {{
                background: {palette.accent};
                color: {palette.bg_ink};
            }}
            """
        )
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        pal = self._palette
        rad = min(10.0, float(self._design.card_radius))
        bg = QColor(pal.bg_shell)
        bg.setAlpha(242)
        p.setPen(QPen(QColor(pal.accent), 1.4))
        p.setBrush(bg)
        p.drawRoundedRect(r, rad, rad)


class HelpOverlay(QFrame):
    """Translucent 1-keystroke (?) keyboard shortcut & DCC/LLM quick-help overlay."""

    def __init__(self, palette: ThemePalette, parent: QWidget) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = DESIGNS["romulus"]
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setVisible(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        self._hdr = QLabel("RIGBAY KEYBINDINGS & TIPS  (CLICK OR PRESS ? / ESC)")
        self._hdr.setFont(mono_font(8, bold=True))
        lay.addWidget(self._hdr)

        win_tip = "\n  WIN TEMPS     RMB → Display & Speed → Setup LibreHardwareMonitor" if IS_WINDOWS else ""
        self._body = QLabel(
            "  / or Ctrl+K   Fuzzy Command Palette\n"
            "  D             Cycle 8 UI Designs (Romulus, NERV, LCARS, E-Ink…)\n"
            "  M             Cycle 12 Color Palettes\n"
            "  B             Toggle 42px Edge Dock Bar (BAR ↔ FULL)\n"
            "  P             Toggle Session Peaks Strip (Highs/Lows + Copy)\n"
            "  1 – 5         Switch Auto/Custom Views (ALL, LLM, DCC, GAME…)\n"
            "  E             Expand / Collapse All Modules\n"
            "  T / L         Window Position (Top/Float/Desktop) / Lock Drag\n"
            "  + / -         Opacity ±5%   |   A / S   Animations / Scanlines\n"
            "  HOVER SCOPE   Scrub historical CRT crosshair & timestamps\n"
            "  DCC / LLM     Right-click LLM strip for Web UI / API key;\n"
            "                Disk Breakdown → RECLAIM for Nuke/Houdini/DDC cache"
            + win_tip
        )
        self._body.setFont(mono_font(8))
        lay.addWidget(self._body)
        self.apply_design_and_theme(self._design, palette)

    def toggle_help(self) -> None:
        if self.isVisible():
            self.setVisible(False)
            return
        par = self.parentWidget()
        if par is not None:
            pref_h = 248 if IS_WINDOWS else 232
            w = min(max(240, par.width() - 12), max(330, par.width() - 28))
            y = min(42, max(6, par.height() // 10))
            h = min(pref_h, max(40, par.height() - y - 6))
            x = max(6, (par.width() - w) // 2)
            self.setGeometry(x, y, w, h)
        self.raise_()
        self.setVisible(True)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.setVisible(False)
        event.accept()

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self._hdr.setStyleSheet(f"color: {palette.accent}; background: transparent;")
        self._body.setStyleSheet(f"color: {palette.text_primary}; background: transparent;")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        pal = self._palette
        rad = min(10.0, float(self._design.card_radius))
        bg = QColor(pal.bg_shell)
        bg.setAlpha(244)
        p.setPen(QPen(QColor(pal.accent), 1.4))
        p.setBrush(bg)
        p.drawRoundedRect(r, rad, rad)
