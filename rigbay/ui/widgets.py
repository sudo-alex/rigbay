"""Multi-design QPainter widget library: Romulus, Pip-Boy, NERV/MAGI, Braun OP-1, Nothing Dot-Matrix, Cyberdeck."""

from __future__ import annotations

from collections import deque
import math

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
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
from ..theme import DESIGNS, ThemePalette, UIDesignSpec, hex_rgba, is_light_palette, mono_css_stack, pick_mono_font_family


def set_style_cached(widget: QWidget, css: str) -> None:
    """Apply a widget stylesheet only when the CSS string actually changes."""
    if getattr(widget, "_rigbay_cached_css", None) == css:
        return
    widget._rigbay_cached_css = css  # type: ignore[attr-defined]
    widget.setStyleSheet(css)


def mono_font(size: int = 10, bold: bool = False) -> QFont:
    f = QFont(pick_mono_font_family(), size)
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setBold(bold)
    return f


def fmt_bytes(num_bytes: float) -> str:
    val = float(max(0.0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if val < 1024.0 or unit == "TiB":
            if unit in ("B", "KiB"):
                return f"{val:.0f} {unit}"
            return f"{val:.1f} {unit}" if val < 100 else f"{val:.0f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TiB"


def fmt_kb(size_kb: int) -> str:
    if size_kb <= 0:
        return "—"
    if size_kb >= 1024 * 1024:
        return f"{size_kb / (1024 * 1024):.2f} GiB"
    if size_kb >= 1024:
        val = size_kb / 1024.0
        return f"{val:.1f} MiB" if val < 100 else f"{val:.0f} MiB"
    return f"{size_kb} KiB"


def _damp(current: float, target: float, speed: float, dt: float) -> float:
    if abs(target - current) < 0.05:
        return target
    alpha = 1.0 - math.exp(-speed * max(0.001, dt))
    return current + (target - current) * alpha


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(c1.red() + (c2.red() - c1.red()) * t),
        int(c1.green() + (c2.green() - c1.green()) * t),
        int(c1.blue() + (c2.blue() - c1.blue()) * t),
        int(c1.alpha() + (c2.alpha() - c1.alpha()) * t),
    )


class StatusTag(QLabel):
    def __init__(self, text: str = "", color: str = "#52ffa8", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setFont(mono_font(8, bold=True))
        self.set_tag_color(color)

    def set_tag_color(self, color: str) -> None:
        set_style_cached(
            self,
            f"background: {hex_rgba(color, 0.16)};"
            f"color: {color};"
            f"border: 1px solid {hex_rgba(color, 0.65)};"
            "padding: 0px 4px;",
        )


class TerminalCursor(QWidget):
    """Blinking phosphor block cursor (visible in CRT designs, subtle pulse in modern designs)."""

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._alpha = 1.0
        self.setFixedSize(8, 12)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def step_animation(self, dt: float, elapsed: float) -> bool:
        wave = 0.5 + 0.5 * math.sin(elapsed * 4.6)
        self._alpha = 1.0 if wave > 0.42 else 0.12
        self.update()
        return True

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        c = QColor(self._palette.accent)
        c.setAlphaF(self._alpha)
        p.fillRect(1, 1, self.width() - 2, self.height() - 2, c)


class HeartbeatOscilloscope(QWidget):
    """Live animated telemetry ECG/wave strip for Braun & Cyberdeck designs."""

    def __init__(self, palette: ThemePalette, width: int = 76, height: int = 22, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._phase = 0.0
        self._activity = 0.25
        self._target = 0.25
        self.setFixedSize(width, height)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_activity(self, level: float) -> None:
        self._target = max(0.12, min(1.0, float(level)))

    def step_animation(self, dt: float, elapsed: float) -> bool:
        self._activity = _damp(self._activity, self._target, 3.0, dt)
        self._phase = (self._phase + dt * (1.8 + self._activity * 3.4)) % (math.tau * 4.0)
        self.update()
        return True

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        bg = QColor(self._palette.bg_track)
        bg.setAlpha(155)
        p.setPen(QPen(QColor(self._palette.border_subtle), 0.8))
        p.setBrush(bg)
        p.drawRoundedRect(r, 5.0, 5.0)

        inner = r.adjusted(5.0, 4.0, -5.0, -4.0)
        mid_y = inner.center().y()
        amp = inner.height() * (0.24 + 0.26 * self._activity)
        steps = 28
        path = QPainterPath()
        for i in range(steps + 1):
            t = i / steps
            x = inner.left() + t * inner.width()
            u = t * math.tau * 2.0 - self._phase
            wave = math.sin(u) * 0.55 + math.sin(u * 2.3 + 0.7) * 0.45
            env = math.sin(t * math.pi)
            y = mid_y - wave * amp * (0.35 + 0.65 * env)
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        c = QColor(self._palette.hot if self._activity > 0.85 else self._palette.accent)
        glow = QColor(c)
        glow.setAlpha(65)
        p.setPen(QPen(glow, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.setPen(QPen(c, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(path)


class AnalogTachDial(QWidget):
    """Braun / OP-1 calibrated radial tachometer dial with sweeping spring-damped needle."""

    def __init__(self, palette: ThemePalette, label: str, size: int = 76, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._label = label
        self._target_pct = 0.0
        self._display_pct = 0.0
        self._value_text = "—"
        self._sub_text = ""
        self._color: str | None = None
        self._init = False
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_reading(self, pct: float, value_text: str, color: str | None = None, sub_text: str = "", animate: bool = True) -> None:
        v = max(0.0, min(100.0, float(pct)))
        self._target_pct = v
        if not self._init or not animate:
            self._display_pct = v
            self._init = True
        self._value_text = value_text
        self._sub_text = sub_text
        self._color = color
        self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        nxt = _damp(self._display_pct, self._target_pct, 8.5, dt)
        if abs(nxt - self._display_pct) > 0.04:
            self._display_pct = nxt
            self.update()
            return True
        return False

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        sz = float(min(self.width(), self.height()))
        cx, cy = self.width() * 0.5, self.height() * 0.5 + 1.0
        face_r = sz * 0.46
        arc_r = sz * 0.365
        arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
        active_c = QColor(self._color or self._palette.accent)

        face = QColor(self._palette.bg_track)
        face.setAlpha(150)
        p.setPen(QPen(QColor(self._palette.border_subtle), 0.9))
        p.setBrush(face)
        p.drawEllipse(QPointF(cx, cy), face_r, face_r)

        # Precision radial tick marks
        for i in range(21):
            frac = i / 20.0
            rad = math.radians(210.0 - 240.0 * frac)
            major = (i % 5 == 0)
            r_out = face_r - 2.0
            r_in = r_out - (4.0 if major else 2.2)
            lit = frac * 100.0 <= self._display_pct + 1.0
            tc = QColor(active_c if lit else self._palette.text_muted)
            tc.setAlpha(200 if (lit and major) else (120 if lit else 65))
            p.setPen(QPen(tc, 1.2 if major else 0.7))
            p.drawLine(
                QPointF(cx + r_in * math.cos(rad), cy - r_in * math.sin(rad)),
                QPointF(cx + r_out * math.cos(rad), cy - r_out * math.sin(rad)),
            )

        track_c = QColor(self._palette.border_subtle)
        track_c.setAlpha(95)
        p.setPen(QPen(track_c, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_rect, 210 * 16, -240 * 16)

        span_deg = -240.0 * (self._display_pct / 100.0)
        if abs(span_deg) > 0.5:
            p.setPen(QPen(active_c, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(arc_rect, 210 * 16, int(span_deg * 16))

        # Tapered bright needle marker
        n_rad = math.radians(210.0 - 240.0 * (self._display_pct / 100.0))
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(
            QPointF(cx + (arc_r - 6.5) * math.cos(n_rad), cy - (arc_r - 6.5) * math.sin(n_rad)),
            QPointF(cx + (arc_r + 1.8) * math.cos(n_rad), cy - (arc_r + 1.8) * math.sin(n_rad)),
        )

        p.setPen(QColor(self._palette.text_primary))
        p.setFont(mono_font(9, bold=True))
        p.drawText(QRectF(0, cy - 10.0, self.width(), 15.0), Qt.AlignmentFlag.AlignCenter, self._value_text)
        if self._sub_text:
            p.setPen(QColor(active_c))
            p.setFont(mono_font(7, bold=True))
            p.drawText(QRectF(0, cy + 4.0, self.width(), 10.0), Qt.AlignmentFlag.AlignCenter, self._sub_text)
        p.setPen(QColor(self._palette.text_muted))
        p.setFont(mono_font(6, bold=True))
        p.drawText(QRectF(0, self.height() - 14.0, self.width(), 11.0), Qt.AlignmentFlag.AlignCenter, self._label)


_DOT_FONT_3X5: dict[str, tuple[str, ...]] = {
    "0": ("111", "101", "101", "101", "111"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"),
    "3": ("111", "001", "111", "001", "111"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "111", "001", "111"),
    "6": ("111", "100", "111", "101", "111"),
    "7": ("111", "001", "001", "010", "010"),
    "8": ("111", "101", "111", "101", "111"),
    "9": ("111", "101", "111", "001", "111"),
    ".": ("000", "000", "000", "000", "010"),
    "%": ("101", "001", "010", "100", "101"),
    "W": ("101", "101", "111", "111", "101"),
    "G": ("111", "100", "101", "101", "111"),
    "C": ("111", "100", "100", "100", "111"),
    "K": ("101", "110", "100", "110", "101"),
    "T": ("111", "010", "010", "010", "010"),
    "-": ("000", "000", "111", "000", "000"),
    "/": ("001", "001", "010", "100", "100"),
    "°": ("010", "101", "010", "000", "000"),
    " ": ("000", "000", "000", "000", "000"),
}


def draw_dot_matrix_text(
    p: QPainter,
    text: str,
    rect: QRectF,
    lit_color: QColor,
    dim_color: QColor,
    pitch: float = 3.2,
    radius: float = 1.15,
) -> None:
    """Render crisp circular LED 3x5 dot-matrix characters centered inside rect."""
    s = text.upper()
    if not s:
        return
    char_cols = 3
    gap_cols = 1
    total_cols = len(s) * char_cols + max(0, len(s) - 1) * gap_cols
    grid_w = (total_cols - 1) * pitch
    grid_h = 4 * pitch
    ox = rect.center().x() - grid_w * 0.5
    oy = rect.center().y() - grid_h * 0.5

    p.setPen(Qt.PenStyle.NoPen)
    for ci, ch in enumerate(s):
        glyph = _DOT_FONT_3X5.get(ch, _DOT_FONT_3X5["-"])
        base_col = ci * (char_cols + gap_cols)
        for row_i, row_str in enumerate(glyph):
            for col_i, bit in enumerate(row_str):
                cx = ox + (base_col + col_i) * pitch
                cy = oy + row_i * pitch
                p.setBrush(lit_color if bit == "1" else dim_color)
                p.drawEllipse(QPointF(cx, cy), radius, radius)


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
        """Update active caution alerts. Dismissal is keyed on stable alert_keys so drift or partial clearing won't re-pop."""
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

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self._dismissed_keys = set(self._alert_keys or self._alerts)
            self.setVisible(False)
            self.dismissed.emit()
            event.accept()
        elif event.button() == Qt.MouseButton.LeftButton:
            if event.position().x() >= self.width() - 22:
                self._dismissed_keys = set(self._alert_keys or self._alerts)
                self.setVisible(False)
                self.dismissed.emit()
            else:
                self.clicked.emit(self._target_mod)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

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

        p.save()
        p.setClipPath(path)
        p.fillPath(path, bg)

        # Animated tactical hazard chevrons on left edge
        stripe = QColor(hot)
        stripe.setAlpha(int(120 + 90 * self._pulse))
        p.setPen(QPen(stripe, 3.0))
        for sx in range(-6, 26, 8):
            p.drawLine(QPointF(r.left() + sx, r.bottom()), QPointF(r.left() + sx + 10, r.top()))
        p.restore()

        rim = QColor(hot)
        rim.setAlpha(int(175 + 75 * self._pulse))
        p.setPen(QPen(rim, 1.1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if rad > 0:
            p.drawRoundedRect(r, rad, rad)
        else:
            p.drawRect(r)

        # Text readout
        msg = " ▲ CAUTION // " + " · ".join(self._alerts[:3])
        p.setPen(QColor(pal.text_primary))
        p.setFont(mono_font(8, bold=True))
        p.drawText(
            QRectF(r.left() + 26.0, r.top(), r.width() - 46.0, r.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            msg,
        )
        # Dismiss X
        p.setPen(QColor(pal.hot))
        p.drawText(
            QRectF(r.right() - 20.0, r.top(), 18.0, r.height()),
            Qt.AlignmentFlag.AlignCenter,
            "×",
        )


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

    def flash_copied(self) -> None:
        self._btn_copy.setText("OK!")
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(1100, lambda: self._btn_copy.setText("COPY"))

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
            w = max(320, par.width() - 28)
            h = min(285, max(210, par.height() - 44))
            self.setGeometry(14, 34, w, h)
        self._input.clear()
        self._refilter("")
        self.raise_()
        self.setVisible(True)
        self._input.setFocus()

    def close_palette(self) -> None:
        self.setVisible(False)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        from PyQt6.QtCore import QEvent
        if obj is self._input and event.type() == QEvent.Type.KeyPress:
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
        it = self._list.currentItem()
        q = self._input.text().strip()
        self.close_palette()
        if it is not None:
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

        win_tip = (
            "\n  WIN TEMPS     RMB → Display & Speed → Setup LibreHardwareMonitor"
            if IS_WINDOWS
            else ""
        )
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
            w = max(330, par.width() - 28)
            self.setGeometry(14, 42, w, 248 if IS_WINDOWS else 232)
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


class DesignHeroBanner(QWidget):
    """
    Top hero architectural element that transforms completely per UI Design:
    - romulus:   Weyland-Yutani diagonal hatch banner + inverted unit plate
    - fallout:   Pip-Boy 3000 double-rule notched Vault-Tec header
    - nerv:      Evangelion MAGI tri-node tactical header (MELCHIOR-1 · BALTHASAR-2 · CASPER-3)
    - braun:     3 live Analog Tachometer Dials (RIG PWR, VRAM POOL, CPU LOAD)
    - dotmatrix: Nothing OS LED Dot-Matrix monochrome hero digits + crimson live dot
    - cyberdeck: Sleek floating Neon Telemetry Pulse bar (live Heartbeat + stat pills)
    """

    def __init__(self, palette: ThemePalette, design: UIDesignSpec, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = design
        self._pulse = 0.5
        self._pwr_w = 0.0
        self._pwr_lim = 0.0
        self._vram_used = 0.0
        self._vram_tot = 0.0
        self._ram_used = 0.0
        self._ram_tot = 0.0
        self._cpu_pct = 0.0
        self._cpu_temp: float | None = None
        self._last_hero_pulse_ts = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(0)

        # Braun 3-Dial Analog Cluster container
        self._braun_box = QWidget()
        self._braun_box.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        bl = QHBoxLayout(self._braun_box)
        bl.setContentsMargins(6, 5, 6, 5)
        bl.setSpacing(6)
        self._d_pwr = AnalogTachDial(palette, "RIG PWR", 76)
        self._d_vram = AnalogTachDial(palette, "VRAM POOL", 76)
        self._d_cpu = AnalogTachDial(palette, "CPU LOAD", 76)
        bl.addWidget(self._d_pwr, 1, Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(self._d_vram, 1, Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(self._d_cpu, 1, Qt.AlignmentFlag.AlignCenter)
        self._lay.addWidget(self._braun_box)

        # Cyberdeck live pulse bar container
        self._cyber_box = QWidget()
        self._cyber_box.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        cl = QHBoxLayout(self._cyber_box)
        cl.setContentsMargins(8, 5, 8, 5)
        cl.setSpacing(8)
        self._heartbeat = HeartbeatOscilloscope(palette, 74, 22)
        self._cyber_pwr = QLabel("PWR —")
        self._cyber_vram = QLabel("VRAM —")
        self._cyber_cpu = QLabel("CPU —")
        for lbl in (self._cyber_pwr, self._cyber_vram, self._cyber_cpu):
            lbl.setFont(mono_font(8, bold=True))
        cl.addWidget(self._heartbeat)
        cl.addStretch(1)
        cl.addWidget(self._cyber_pwr)
        cl.addWidget(self._cyber_vram)
        cl.addWidget(self._cyber_cpu)
        self._lay.addWidget(self._cyber_box)

        self.apply_design_and_theme(design, palette)

    def update_summary(
        self,
        pwr_w: float,
        pwr_lim: float,
        vram_used: float,
        vram_tot: float,
        cpu_pct: float,
        cpu_temp: float | None,
        animate: bool = True,
        ram_used_gib: float = 0.0,
        ram_tot_gib: float = 0.0,
    ) -> None:
        self._pwr_w = pwr_w
        self._pwr_lim = pwr_lim
        self._vram_used = vram_used
        self._vram_tot = vram_tot
        self._ram_used = ram_used_gib
        self._ram_tot = ram_tot_gib
        self._cpu_pct = cpu_pct
        self._cpu_temp = cpu_temp

        pal = self._palette
        has_gpu = vram_tot > 0 or pwr_lim > 0
        pwr_pct = (pwr_w / pwr_lim * 100.0) if pwr_lim > 0 else 0.0
        vram_pct = (vram_used / vram_tot * 100.0) if vram_tot > 0 else 0.0
        vram_free = max(0.0, vram_tot - vram_used)
        ram_pct = (ram_used_gib / ram_tot_gib * 100.0) if ram_tot_gib > 0 else 0.0
        ram_free = max(0.0, ram_tot_gib - ram_used_gib)

        if has_gpu:
            self._d_pwr._label = "RIG PWR"
            self._d_vram._label = "VRAM POOL"
            self._d_pwr.set_reading(
                pwr_pct,
                f"{pwr_w:.0f}W" if pwr_lim > 0 else "—",
                pal.hot if pwr_pct >= 88 else pal.accent,
                sub_text=f"/{pwr_lim:.0f}W" if pwr_lim > 0 else "",
                animate=animate,
            )
            self._d_vram.set_reading(
                vram_pct,
                f"{vram_used:.1f}G" if vram_tot > 0 else "—",
                pal.hot if vram_pct >= 90 else pal.accent2,
                sub_text=f"{vram_free:.0f}G FREE" if vram_tot > 0 else "",
                animate=animate,
            )
            self._cyber_pwr.setText(f"PWR {pwr_w:.0f}W" if pwr_lim > 0 else "PWR —")
            self._cyber_vram.setText(f"VRAM {vram_used:.1f}/{vram_tot:.0f}G" if vram_tot > 0 else "VRAM —")
        else:
            # 0-GPU laptop/server fallback: show live RAM pressure & headroom instead of empty 0W/0G!
            self._d_pwr._label = "RAM USED"
            self._d_vram._label = "RAM FREE"
            self._d_pwr.set_reading(
                ram_pct,
                f"{ram_used_gib:.1f}G" if ram_tot_gib > 0 else "—",
                pal.hot if ram_pct >= 88 else pal.accent,
                sub_text=f"/{ram_tot_gib:.0f}G" if ram_tot_gib > 0 else "",
                animate=animate,
            )
            self._d_vram.set_reading(
                max(0.0, 100.0 - ram_pct),
                f"{ram_free:.1f}G" if ram_tot_gib > 0 else "—",
                pal.warn if ram_free < 4.5 else pal.accent2,
                sub_text="AVAIL",
                animate=animate,
            )
            self._cyber_pwr.setText(f"RAM {ram_used_gib:.1f}/{ram_tot_gib:.0f}G" if ram_tot_gib > 0 else "RAM —")
            self._cyber_vram.setText(f"FREE {ram_free:.1f}G" if ram_tot_gib > 0 else "FREE —")

        self._d_cpu.set_reading(
            cpu_pct,
            f"{cpu_pct:.0f}%",
            pal.hot if cpu_pct >= 88 else pal.accent,
            sub_text=f"{cpu_temp:.0f}°C" if cpu_temp is not None else "",
            animate=animate,
        )

        self._heartbeat.set_activity(max(0.15, min(1.0, max(pwr_pct if has_gpu else ram_pct, cpu_pct) / 100.0)))
        self._cyber_cpu.setText(f"CPU {cpu_pct:.0f}% · {cpu_temp:.0f}°C" if cpu_temp else f"CPU {cpu_pct:.0f}%")
        if self._design.top_widget in ("magi_banner", "dot_hero", "lcars_elbow", "eink_masthead"):
            self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        self._pulse = 0.5 + 0.5 * math.sin(elapsed * 3.6)
        if self._design.top_widget == "analog_cluster":
            d = self._d_pwr.step_animation(dt, elapsed)
            d |= self._d_vram.step_animation(dt, elapsed)
            d |= self._d_cpu.step_animation(dt, elapsed)
            return d
        if self._design.top_widget == "cyber_pulse":
            return self._heartbeat.step_animation(dt, elapsed)
        if self._design.top_widget in ("magi_banner", "dot_hero", "lcars_elbow"):
            if (elapsed - self._last_hero_pulse_ts) >= 0.16:
                self._last_hero_pulse_ts = elapsed
                self.update()
                return True
        return False

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette

        tw = design.top_widget
        self._braun_box.setVisible(tw == "analog_cluster")
        self._cyber_box.setVisible(tw == "cyber_pulse")
        if tw == "analog_cluster":
            self.setFixedHeight(88)
        elif tw == "dot_hero":
            self.setFixedHeight(54)
        elif tw == "eink_masthead":
            self.setFixedHeight(44)
        elif tw == "lcars_elbow":
            self.setFixedHeight(34)
        elif tw == "cyber_pulse":
            self.setFixedHeight(32)
        elif tw == "magi_banner":
            self.setFixedHeight(30)
        elif tw == "pipboy_banner":
            self.setFixedHeight(24)
        else:
            self.setFixedHeight(20)

        for d in (self._d_pwr, self._d_vram, self._d_cpu):
            d.apply_theme(palette)
        self._heartbeat.apply_theme(palette)
        self._cyber_pwr.setStyleSheet(f"color: {palette.accent}; background: transparent;")
        self._cyber_vram.setStyleSheet(f"color: {palette.accent2}; background: transparent;")
        self._cyber_cpu.setStyleSheet(f"color: {palette.text_primary}; background: transparent;")
        self.updateGeometry()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        tw = self._design.top_widget

        if tw == "corp_banner":
            bg = QColor(pal.bg_card_alt)
            bg.setAlpha(95)
            p.fillRect(r, bg)
            hatch = QColor(pal.accent)
            hatch.setAlpha(48)
            p.setPen(QPen(hatch, 1.0))
            p.save()
            p.setClipRect(r)
            for x in range(int(r.width() * 0.62), int(r.right()) + 20, 6):
                p.drawLine(x, int(r.bottom()), x + 12, int(r.top()))
            p.restore()
            p.setPen(QPen(QColor(pal.accent), 1.0))
            p.drawRect(r)
            p.setPen(QColor(pal.accent))
            p.setFont(mono_font(8, bold=True))
            p.drawText(QRectF(r.left() + 6, r.top(), r.width() * 0.68, r.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"◄╬► {pal.corp_banner}")
            p.setFont(mono_font(7, bold=True))
            fw = p.fontMetrics().horizontalAdvance(pal.unit_code) + 10
            plate = QRectF(r.right() - fw - 2, r.top() + 2.5, fw, r.height() - 5.0)
            p.fillRect(plate, QColor(pal.accent))
            p.setPen(QColor(pal.bg_ink))
            p.drawText(plate, Qt.AlignmentFlag.AlignCenter, pal.unit_code)

        elif tw == "pipboy_banner":
            mid_y = r.center().y()
            pen_hi = QPen(QColor(pal.accent), 1.5)
            p.setPen(pen_hi)
            p.drawLine(QPointF(r.left() + 2, r.bottom()), QPointF(r.left() + 2, mid_y))
            p.drawLine(QPointF(r.left() + 2, mid_y), QPointF(r.left() + 24, mid_y))
            p.drawLine(QPointF(r.right() - 2, r.bottom()), QPointF(r.right() - 2, mid_y))
            p.drawLine(QPointF(r.right() - 2, mid_y), QPointF(r.right() - 24, mid_y))

            title = f"╡ {pal.corp_banner} · {pal.unit_code} ╞"
            p.setFont(mono_font(8, bold=True))
            p.setPen(QColor(pal.accent))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, title)

        elif tw == "magi_banner":
            # Evangelion NERV / MAGI tri-node tactical bar with 45° chamfered core cells & hazard chevrons
            bg = QColor(pal.bg_card)
            bg.setAlpha(125)
            ch = 7.0
            poly = QPolygonF(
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
            p.setPen(QPen(QColor(pal.accent), 1.2))
            p.setBrush(bg)
            p.drawPolygon(poly)

            # Diagonal hazard stripe blocks on both ends
            p.save()
            clip_p = QPainterPath()
            clip_p.addPolygon(poly)
            p.setClipPath(clip_p)
            haz = QColor(pal.hot)
            haz.setAlpha(155)
            p.setPen(QPen(haz, 2.4))
            for dx in range(-4, 24, 7):
                p.drawLine(QPointF(r.left() + dx, r.bottom()), QPointF(r.left() + dx + 9, r.top()))
                p.drawLine(QPointF(r.right() - 24 + dx, r.bottom()), QPointF(r.right() - 24 + dx + 9, r.top()))
            p.restore()

            # 3 MAGI consensus nodes (MELCHIOR-1, BALTHASAR-2, CASPER-3)
            pwr_hot = self._pwr_lim > 0 and (self._pwr_w / self._pwr_lim) > 0.85
            vram_hot = self._vram_tot > 0 and (self._vram_used / self._vram_tot) > 0.88
            cpu_hot = self._cpu_pct > 82.0 or (self._cpu_temp is not None and self._cpu_temp >= 82.0)

            nodes = [
                ("MELCHIOR·1", pal.hot if pwr_hot else pal.accent2),
                ("BALTHASAR·2", pal.hot if vram_hot else pal.accent),
                ("CASPER·3", pal.hot if cpu_hot else pal.accent2),
            ]
            inner_l = r.left() + 26.0
            inner_w = r.width() - 52.0
            gap = 6.0
            nw = (inner_w - gap * 2) / 3.0
            for idx, (label, col_hex) in enumerate(nodes):
                nx = inner_l + idx * (nw + gap)
                nr = QRectF(nx, r.top() + 4.0, nw, r.height() - 8.0)
                nc = QColor(col_hex)
                fill = QColor(nc)
                fill.setAlpha(int(36 + 24 * self._pulse) if idx == 1 else 42)
                c = 4.0
                npoly = QPolygonF(
                    [
                        QPointF(nr.left() + c, nr.top()),
                        QPointF(nr.right(), nr.top()),
                        QPointF(nr.right() - c, nr.bottom()),
                        QPointF(nr.left(), nr.bottom()),
                    ]
                )
                p.setPen(QPen(nc, 1.0))
                p.setBrush(fill)
                p.drawPolygon(npoly)
                p.setPen(nc)
                p.setFont(mono_font(7, bold=True))
                p.drawText(nr, Qt.AlignmentFlag.AlignCenter, label)

        elif tw == "dot_hero":
            # Nothing OS Monochrome Glass Hero with custom 3x5 LED Dot-Matrix numerals + signature crimson dot!
            bg = QColor(pal.bg_card)
            bg.setAlpha(84)
            rim = QColor(pal.border_subtle)
            rim.setAlpha(180)
            p.setPen(QPen(rim, 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(r, 12.0, 12.0)

            # Signature pulsing Nothing crimson LED dot in top-right corner
            red = QColor(pal.accent2)
            glow = QColor(red)
            glow.setAlpha(int(65 + 75 * self._pulse))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(r.right() - 10.0, r.top() + 9.0), 5.0, 5.0)
            p.setBrush(red)
            p.drawEllipse(QPointF(r.right() - 10.0, r.top() + 9.0), 2.3, 2.3)

            has_gpu = self._vram_tot > 0 or self._pwr_lim > 0
            cpu_s = f"{self._cpu_pct:.0f}%"
            if has_gpu:
                pwr_s = f"{self._pwr_w:.0f}W" if self._pwr_lim > 0 else "--"
                vram_s = f"{self._vram_used:.0f}G" if self._vram_tot > 0 else "--"
                cols = [
                    ("RIG PWR", pwr_s, f"/{self._pwr_lim:.0f}W" if self._pwr_lim > 0 else "IDLE", False),
                    ("VRAM POOL", vram_s, f"/{self._vram_tot:.0f}G" if self._vram_tot > 0 else "N/A", self._vram_tot > 0 and (self._vram_used / self._vram_tot) > 0.88),
                    ("CPU LOAD", cpu_s, f"{self._cpu_temp:.0f}°C" if self._cpu_temp is not None else "NOMINAL", self._cpu_pct > 85.0),
                ]
            else:
                ram_free = max(0.0, self._ram_tot - self._ram_used)
                cols = [
                    ("RAM USED", f"{self._ram_used:.0f}G" if self._ram_tot > 0 else "--", f"/{self._ram_tot:.0f}G" if self._ram_tot > 0 else "N/A", self._ram_tot > 0 and (self._ram_used / self._ram_tot) > 0.88),
                    ("RAM FREE", f"{ram_free:.0f}G" if self._ram_tot > 0 else "--", "AVAIL", self._ram_tot > 0 and ram_free < 4.5),
                    ("CPU LOAD", cpu_s, f"{self._cpu_temp:.0f}°C" if self._cpu_temp is not None else "NOMINAL", self._cpu_pct > 85.0),
                ]
            col_w = (r.width() - 16.0) / 3.0
            dim_dot = QColor(pal.border_subtle)
            dim_dot.setAlpha(68)
            for idx, (lbl, big_txt, sub_txt, is_hot) in enumerate(cols):
                cx = r.left() + 8.0 + idx * col_w
                if idx > 0:
                    div = QColor(pal.border_subtle)
                    div.setAlpha(95)
                    p.setPen(QPen(div, 0.8, Qt.PenStyle.DotLine))
                    p.drawLine(QPointF(cx, r.top() + 8.0), QPointF(cx, r.bottom() - 8.0))
                p.setPen(QColor(pal.text_muted))
                p.setFont(mono_font(6, bold=True))
                p.drawText(QRectF(cx, r.top() + 3.0, col_w, 11.0), Qt.AlignmentFlag.AlignCenter, lbl)
                lit = QColor(pal.hot if is_hot else pal.text_primary)
                draw_dot_matrix_text(
                    p,
                    big_txt,
                    QRectF(cx + 4.0, r.top() + 15.0, col_w - 8.0, 22.0),
                    lit_color=lit,
                    dim_color=dim_dot,
                    pitch=3.1,
                    radius=1.1,
                )
                p.setPen(QColor(pal.accent2 if is_hot else pal.text_secondary))
                p.setFont(mono_font(7, bold=True))
                p.drawText(QRectF(cx, r.bottom() - 13.0, col_w, 11.0), Qt.AlignmentFlag.AlignCenter, sub_txt)

        elif tw == "lcars_elbow":
            amber = QColor(pal.accent)
            lilac = QColor(pal.accent2)
            blue = QColor(pal.ok)
            ink = QColor(pal.bg_ink)

            elbow = QPainterPath()
            elbow.moveTo(r.left() + 14.0, r.top())
            elbow.lineTo(r.left() + 104.0, r.top())
            elbow.lineTo(r.left() + 104.0, r.top() + 14.0)
            elbow.lineTo(r.left() + 58.0, r.top() + 14.0)
            elbow.quadTo(r.left() + 44.0, r.top() + 14.0, r.left() + 44.0, r.top() + 26.0)
            elbow.lineTo(r.left() + 44.0, r.bottom())
            elbow.lineTo(r.left(), r.bottom())
            elbow.lineTo(r.left(), r.top() + 14.0)
            elbow.quadTo(r.left(), r.top(), r.left() + 14.0, r.top())
            elbow.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(amber)
            p.drawPath(elbow)

            p.setPen(ink)
            p.setFont(mono_font(7, bold=True))
            p.drawText(QRectF(r.left() + 8.0, r.top(), 92.0, 14.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "LCARS 476")

            bar_x = r.left() + 108.0
            bar_r = r.right() - 12.0
            mid_w = max(40.0, bar_r - bar_x - 76.0)
            p.setBrush(lilac)
            p.drawRect(QRectF(bar_x, r.top(), mid_w, 14.0))
            p.setPen(ink)
            p.setFont(mono_font(7, bold=True))
            p.drawText(QRectF(bar_x + 6.0, r.top(), mid_w - 8.0, 14.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, pal.corp_banner)

            cap_x = bar_x + mid_w + 4.0
            cap_w = max(24.0, r.right() - cap_x)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(blue)
            p.drawRoundedRect(QRectF(cap_x, r.top(), cap_w, 14.0), 7.0, 7.0)
            p.setPen(ink)
            p.drawText(QRectF(cap_x, r.top(), cap_w, 14.0), Qt.AlignmentFlag.AlignCenter, pal.unit_code[:9])

            has_gpu = self._vram_tot > 0 or self._pwr_lim > 0
            if has_gpu:
                pwr_s = f"PWR {self._pwr_w:.0f}W" if self._pwr_lim > 0 else "PWR STBY"
                vram_s = f"VRAM {self._vram_used:.0f}/{self._vram_tot:.0f}G" if self._vram_tot > 0 else "VRAM N/A"
            else:
                ram_free = max(0.0, self._ram_tot - self._ram_used)
                pwr_s = f"RAM {self._ram_used:.0f}/{self._ram_tot:.0f}G" if self._ram_tot > 0 else "RAM —"
                vram_s = f"AVAIL {ram_free:.0f}G" if self._ram_tot > 0 else "SYS"
            cpu_s = f"CORE {self._cpu_pct:.0f}%"
            p.setPen(QColor(pal.accent))
            p.setFont(mono_font(8, bold=True))
            p.drawText(
                QRectF(r.left() + 52.0, r.top() + 16.0, r.width() - 56.0, r.height() - 16.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{pwr_s}  ·  {vram_s}  ·  {cpu_s}",
            )

        elif tw == "eink_masthead":
            bg = QColor(pal.bg_card)
            bg.setAlpha(170)
            p.fillRect(r, bg)
            p.setPen(QPen(QColor(pal.border_outer), 1.6))
            p.drawLine(r.topLeft(), r.topRight())
            p.setPen(QPen(QColor(pal.border_outer), 0.9))
            p.drawLine(QPointF(r.left(), r.bottom() - 2.0), QPointF(r.right(), r.bottom() - 2.0))
            p.drawLine(r.bottomLeft(), r.bottomRight())

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal.accent))
            p.drawRect(QRectF(r.left() + 6.0, r.top() + 6.0, 10.0, 10.0))

            p.setPen(QColor(pal.text_primary))
            p.setFont(mono_font(8, bold=True))
            p.drawText(QRectF(r.left() + 21.0, r.top() + 3.0, r.width() * 0.58, 16.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, pal.corp_banner)
            p.setPen(QColor(pal.text_muted))
            p.setFont(mono_font(7, bold=True))
            p.drawText(QRectF(r.left(), r.top() + 3.0, r.width() - 6.0, 16.0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, pal.unit_code)

            sep = QColor(pal.border_subtle)
            p.setPen(QPen(sep, 0.8))
            p.drawLine(QPointF(r.left() + 6.0, r.top() + 21.0), QPointF(r.right() - 6.0, r.top() + 21.0))
            has_gpu = self._vram_tot > 0 or self._pwr_lim > 0
            if has_gpu:
                pwr_s = f"PWR {self._pwr_w:.0f}/{self._pwr_lim:.0f}W" if self._pwr_lim > 0 else "PWR —"
                vram_s = f"VRAM {self._vram_used:.1f}/{self._vram_tot:.0f}G" if self._vram_tot > 0 else "VRAM —"
            else:
                ram_free = max(0.0, self._ram_tot - self._ram_used)
                pwr_s = f"RAM {self._ram_used:.1f}/{self._ram_tot:.0f}G" if self._ram_tot > 0 else "RAM —"
                vram_s = f"AVAIL {ram_free:.1f}G" if self._ram_tot > 0 else "SYS"
            cpu_s = f"CPU {self._cpu_pct:.0f}% · {self._cpu_temp:.0f}°C" if self._cpu_temp else f"CPU {self._cpu_pct:.0f}%"
            p.setPen(QColor(pal.text_primary))
            p.setFont(mono_font(8, bold=True))
            p.drawText(
                QRectF(r.left() + 6.0, r.top() + 22.0, r.width() - 12.0, r.height() - 25.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"{pwr_s}   |   {vram_s}   |   {cpu_s}",
            )

        elif tw == "analog_cluster":
            bg = QColor(pal.bg_card)
            bg.setAlpha(68)
            p.setPen(QPen(QColor(pal.border_subtle), 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(r, 8.0, 8.0)

        elif tw == "cyber_pulse":
            bg = QColor(pal.bg_card)
            bg.setAlpha(68)
            rim = QColor(pal.accent)
            rim.setAlpha(115)
            p.setPen(QPen(rim, 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(r, 9.0, 9.0)


class OpacityBar(QWidget):
    """Interactive draggable transparency bar right in the HUD top controls."""

    opacity_changed = pyqtSignal(float)

    def __init__(self, palette: ThemePalette, value: float = 0.72, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._radius = 0.0
        self._value = max(0.25, min(1.0, value))
        self._dragging = False
        self._hovered = False
        self.setFixedSize(108, 21)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Drag, click, or scroll wheel to adjust HUD transparency (25%–100%)")

    def set_value(self, val: float) -> None:
        self._value = max(0.25, min(1.0, float(val)))
        self.update()

    def apply_theme(self, palette: ThemePalette, radius: float = 0.0) -> None:
        self._palette = palette
        self._radius = radius
        self.update()

    def _value_from_x(self, x: float) -> float:
        left, right = 5.0, float(self.width()) - 34.0
        frac = max(0.0, min(1.0, (x - left) / max(1.0, right - left)))
        return round(0.25 + frac * 0.75, 2)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._value = self._value_from_x(event.position().x())
            self.update()
            self.opacity_changed.emit(self._value)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            v = self._value_from_x(event.position().x())
            if abs(v - self._value) >= 0.01:
                self._value = v
                self.update()
                self.opacity_changed.emit(v)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._dragging = False
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        dy = event.angleDelta().y()
        if dy != 0:
            self._value = max(0.25, min(1.0, round(self._value + (0.05 if dy > 0 else -0.05), 2)))
            self.update()
            self.opacity_changed.emit(self._value)
            event.accept()
        else:
            super().wheelEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette

        bg = QColor(pal.bg_track)
        bg.setAlpha(135)
        rim = QColor(pal.accent if (self._hovered or self._dragging) else pal.border_subtle)
        p.setPen(QPen(rim, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(r, self._radius, self._radius)

        segs = 8
        left = 5.0
        track_w = float(self.width()) - 38.0
        gap = 2.0
        cw = (track_w - gap * (segs - 1)) / segs
        lit = int(round(((self._value - 0.25) / 0.75) * segs))

        c_on = QColor(pal.accent)
        c_off = QColor(pal.border_subtle)
        c_off.setAlpha(75)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(segs):
            x = left + i * (cw + gap)
            p.setBrush(c_on if i < lit else c_off)
            p.drawRoundedRect(QRectF(x, 5.0, cw, r.height() - 9.0), min(1.5, self._radius), min(1.5, self._radius))

        p.setPen(QColor(pal.text_primary))
        p.setFont(mono_font(8, bold=True))
        p.drawText(QRectF(self.width() - 32.0, 0.0, 30.0, self.height()), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{int(round(self._value * 100))}%")


class _SectionHeaderBar(QFrame):
    """
    Design-aware clickable section header bar:
    - inverted (Romulus):     Solid phosphor bar + dark ink text when open; hollow wireframe when closed
    - pipboy_notch (Fallout): Classic notched horizontal Pip-Boy bracket line
    - studio_pill (Braun):    Matte rounded tray + colored pill index badge
    - glass_glow (Cyberdeck): Translucent rounded glass header + glowing status dot
    """

    clicked = pyqtSignal()
    context_requested = pyqtSignal(QPointF)

    def __init__(
        self,
        code: str,
        title: str,
        palette: ThemePalette,
        design: UIDesignSpec | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = design or DESIGNS["romulus"]
        self._expanded = True
        self._hovered = False
        self._pressed = False
        self._alert_color: str | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(25)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 0, 8, 0)
        lay.setSpacing(6)

        self._chev = QLabel("[-]")
        self._chev.setFont(mono_font(8, bold=True))
        self._chev.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._chev)

        self._code = QLabel(code)
        self._code.setFont(mono_font(8, bold=True))
        self._code.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._code)

        self._title = QLabel(title)
        self._title.setFont(mono_font(9, bold=True))
        self._title.setMinimumWidth(0)
        self._title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._title, 1)

        self._summary = QLabel("")
        self._summary.setFont(mono_font(8, bold=True))
        self._summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._summary.setMinimumWidth(0)
        self._summary.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._summary, 0)

        self.apply_design_and_theme(self._design, palette)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._sync_text_colors()
        self.update()

    def set_summary(self, text: str, alert_color: str | None = None) -> None:
        text_changed = text != self._summary.text()
        alert_changed = alert_color != self._alert_color
        if not text_changed and not alert_changed:
            return
        if text_changed:
            self._summary.setText(text)
        if alert_changed:
            self._alert_color = alert_color
            self._sync_text_colors()
            self.update()

    def _sync_text_colors(self) -> None:
        pal = self._palette
        hs = self._design.header_style

        lay = self.layout()
        if lay is not None:
            if hs == "lcars_bar":
                lay.setContentsMargins(9, 0, 10, 0)
                lay.setSpacing(10)
            else:
                lay.setContentsMargins(7, 0, 8, 0)
                lay.setSpacing(6)

        if hs == "inverted":
            self._chev.setText("[-]" if self._expanded else "[+]")
            if self._expanded:
                ink = pal.bg_ink
                set_style_cached(self._chev, f"color: {ink}; background: transparent;")
                set_style_cached(self._code, f"color: {ink}; background: transparent;")
                set_style_cached(self._title, f"color: {ink}; letter-spacing: 0.7px; background: transparent;")
                set_style_cached(self._summary, f"color: {ink}; background: transparent;")
            else:
                set_style_cached(self._chev, f"color: {pal.accent}; background: transparent;")
                set_style_cached(self._code, f"color: {pal.text_muted}; background: transparent;")
                set_style_cached(self._title, f"color: {pal.text_primary}; letter-spacing: 0.7px; background: transparent;")
                set_style_cached(self._summary, f"color: {self._alert_color or pal.text_secondary}; background: transparent;")
        elif hs == "pipboy_notch":
            self._chev.setText("[-]" if self._expanded else "[+]")
            set_style_cached(self._chev, f"color: {pal.accent}; background: transparent;")
            set_style_cached(self._code, f"color: {pal.accent}; background: transparent;")
            set_style_cached(self._title, f"color: {pal.accent if self._expanded else pal.text_secondary}; letter-spacing: 0.8px; background: transparent;")
            set_style_cached(self._summary, f"color: {self._alert_color or pal.text_primary}; background: transparent;")
        elif hs == "nerv_chevron":
            self._chev.setText("▼" if self._expanded else "▶")
            set_style_cached(self._chev, f"color: {self._alert_color or pal.hot if self._expanded else pal.accent}; background: transparent;")
            if self._expanded:
                set_style_cached(self._code, f"color: {pal.bg_ink}; background: {pal.accent}; padding: 0px 4px;")
            else:
                set_style_cached(self._code, f"color: {pal.accent}; background: {hex_rgba(pal.accent, 0.16)}; padding: 0px 4px;")
            set_style_cached(self._title, f"color: {pal.text_primary}; letter-spacing: 1.0px; background: transparent;")
            set_style_cached(self._summary, f"color: {self._alert_color or pal.accent2}; background: transparent;")
        elif hs == "dot_pill":
            self._chev.setText("●" if self._expanded else "○")
            dot_col = self._alert_color or (pal.accent2 if self._expanded else pal.text_muted)
            set_style_cached(self._chev, f"color: {dot_col}; background: transparent;")
            set_style_cached(self._code, f"color: {pal.text_muted}; background: transparent;")
            set_style_cached(self._title, f"color: {pal.text_primary}; letter-spacing: 1.1px; background: transparent;")
            set_style_cached(self._summary, f"color: {self._alert_color or pal.text_secondary}; background: transparent;")
        elif hs == "lcars_bar":
            self._chev.setText("●" if self._expanded else "○")
            ink = pal.bg_ink
            set_style_cached(self._chev, f"color: {ink}; background: transparent;")
            set_style_cached(self._code, f"color: {ink}; background: transparent;")
            set_style_cached(
                self._title,
                f"color: {ink if self._expanded else pal.accent}; letter-spacing: 1.0px; background: transparent;",
            )
            set_style_cached(
                self._summary,
                f"color: {ink if self._expanded else (self._alert_color or pal.accent2)}; background: transparent;",
            )
        elif hs == "eink_rule":
            self._chev.setText("■" if self._expanded else "□")
            set_style_cached(self._chev, f"color: {self._alert_color or pal.accent}; background: transparent;")
            set_style_cached(
                self._code,
                f"color: {pal.bg_shell}; background: {pal.text_primary}; padding: 0px 4px;",
            )
            set_style_cached(self._title, f"color: {pal.text_primary}; letter-spacing: 0.9px; background: transparent;")
            set_style_cached(self._summary, f"color: {self._alert_color or pal.text_secondary}; background: transparent;")
        elif hs == "studio_pill":
            self._chev.setText("▾" if self._expanded else "▸")
            set_style_cached(self._chev, f"color: {pal.text_secondary}; background: transparent;")
            if self._expanded:
                set_style_cached(self._code, f"color: {pal.bg_ink}; background: {pal.accent}; border-radius: 3px; padding: 0px 4px;")
            else:
                set_style_cached(self._code, f"color: {pal.accent}; background: {hex_rgba(pal.accent, 0.16)}; border-radius: 3px; padding: 0px 4px;")
            set_style_cached(self._title, f"color: {pal.text_primary}; letter-spacing: 0.5px; background: transparent;")
            set_style_cached(self._summary, f"color: {self._alert_color or pal.text_secondary}; background: transparent;")
        else:  # glass_glow (Cyberdeck)
            self._chev.setText("●" if self._expanded else "○")
            set_style_cached(self._chev, f"color: {self._alert_color or pal.accent}; background: transparent;")
            set_style_cached(self._code, f"color: {pal.accent}; background: transparent;")
            set_style_cached(self._title, f"color: {pal.text_primary}; letter-spacing: 0.9px; background: transparent;")
            set_style_cached(self._summary, f"color: {self._alert_color or pal.text_secondary}; background: transparent;")

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self._sync_text_colors()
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
            self.update()
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self.context_requested.emit(event.globalPosition())
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        hs = self._design.header_style
        rad = float(self._design.card_radius)

        if hs == "inverted":
            if self._expanded:
                fill = QColor(self._alert_color or pal.accent)
                fill.setAlpha(240 if self._hovered else 218)
                p.fillRect(r, fill)
            else:
                bg = QColor(pal.bg_card_alt)
                bg.setAlpha(110 if self._hovered else 50)
                p.fillRect(r, bg)
                pip = QColor(self._alert_color or pal.accent)
                pip.setAlpha(235 if self._hovered else 165)
                p.fillRect(QRectF(r.left(), r.top(), 3.0, r.height()), pip)
                p.setPen(QPen(QColor(pal.accent if self._hovered else pal.border_subtle), 1.0))
                p.drawRect(r)

        elif hs == "pipboy_notch":
            # Classic Fallout Pip-Boy open notched top line & corner drops
            bg = QColor(pal.bg_card_alt)
            bg.setAlpha(95 if self._hovered else (55 if self._expanded else 35))
            p.fillRect(r, bg)
            col = QColor(self._alert_color or pal.accent)
            col.setAlpha(240 if (self._expanded or self._hovered) else 145)
            p.setPen(QPen(col, 1.5))
            # Top rail + corner vertical drops
            p.drawLine(r.topLeft(), r.topRight())
            p.drawLine(r.topLeft(), QPointF(r.left(), r.bottom()))
            p.drawLine(r.topRight(), QPointF(r.right(), r.bottom()))
            if not self._expanded:
                # Subtle dashed bottom rule when collapsed
                dim = QColor(col)
                dim.setAlpha(90)
                p.setPen(QPen(dim, 1.0, Qt.PenStyle.DashLine))
                p.drawLine(r.bottomLeft(), r.bottomRight())

        elif hs == "nerv_chevron":
            # Evangelion NERV angled chamfered tactical header with top-right 45° clip & hazard bar
            ch = 8.0
            poly = QPolygonF(
                [
                    r.topLeft(),
                    QPointF(r.right() - ch, r.top()),
                    QPointF(r.right(), r.top() + ch),
                    r.bottomRight(),
                    r.bottomLeft(),
                ]
            )
            bg = QColor(pal.bg_card_alt)
            bg.setAlpha(155 if self._hovered else (128 if self._expanded else 68))
            rim = QColor(self._alert_color or pal.accent)
            rim.setAlpha(245 if (self._expanded or self._hovered) else 155)
            p.setPen(QPen(rim, 1.3 if self._expanded else 1.0))
            p.setBrush(bg)
            p.drawPolygon(poly)
            bar = QColor(self._alert_color or (pal.hot if self._expanded else pal.accent))
            p.fillRect(QRectF(r.left() + 0.5, r.top() + 0.5, 3.5, r.height() - 1.0), bar)
            if self._expanded:
                em = QColor(pal.accent2)
                em.setAlpha(150)
                p.setPen(QPen(em, 1.0))
                p.drawLine(QPointF(r.left() + 4.0, r.bottom()), QPointF(r.right() - 2.0, r.bottom()))

        elif hs == "dot_pill":
            # Nothing OS minimalist monochrome glass pill
            bg = QColor(pal.bg_card)
            bg.setAlpha(122 if self._hovered else (92 if self._expanded else 56))
            rim = QColor(pal.text_secondary if self._hovered else pal.border_subtle)
            rim.setAlpha(195 if self._hovered else (140 if self._expanded else 95))
            p.setPen(QPen(rim, 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(r, rad, rad)

        elif hs == "lcars_bar":
            cap_w = max(40.0, float(self._code.geometry().right()) + 6.0) if self._code.width() > 0 else 44.0
            bar_col = QColor(self._alert_color or (pal.accent if self._expanded else pal.accent2))
            cap_col = QColor(pal.accent2 if self._expanded else pal.accent)

            if self._expanded:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bar_col)
                p.drawRoundedRect(r, r.height() * 0.5, r.height() * 0.5)
                p.setBrush(cap_col)
                cap_path = QPainterPath()
                cap_path.addRoundedRect(QRectF(r.left(), r.top(), cap_w, r.height()), r.height() * 0.5, r.height() * 0.5)
                p.drawPath(cap_path)
                p.fillRect(QRectF(r.left() + r.height() * 0.5, r.top(), cap_w - r.height() * 0.5, r.height()), cap_col)
                p.fillRect(QRectF(r.left() + cap_w, r.top(), 3.5, r.height()), QColor(pal.bg_ink))
            else:
                bg = QColor(pal.bg_card_alt)
                bg.setAlpha(135 if self._hovered else 78)
                p.setPen(QPen(bar_col, 1.0))
                p.setBrush(bg)
                p.drawRoundedRect(r, r.height() * 0.5, r.height() * 0.5)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(cap_col)
                p.drawRoundedRect(QRectF(r.left(), r.top(), cap_w, r.height()), r.height() * 0.5, r.height() * 0.5)
                p.fillRect(QRectF(r.left() + r.height() * 0.5, r.top(), cap_w - r.height() * 0.5, r.height()), cap_col)
                p.fillRect(QRectF(r.left() + cap_w, r.top(), 3.0, r.height()), QColor(pal.bg_ink))

        elif hs == "eink_rule":
            bg = QColor(pal.bg_card_alt)
            bg.setAlpha(190 if self._hovered else (155 if self._expanded else 105))
            p.fillRect(r, bg)
            p.setPen(QPen(QColor(pal.border_outer), 1.3 if self._expanded else 0.9))
            p.drawLine(r.topLeft(), r.topRight())
            p.setPen(QPen(QColor(pal.border_subtle), 0.9))
            p.drawLine(r.bottomLeft(), r.bottomRight())
            if self._expanded:
                p.fillRect(QRectF(r.left(), r.top(), 3.0, r.height()), QColor(self._alert_color or pal.accent))

        elif hs == "studio_pill":
            bg = QColor(pal.bg_card_alt)
            bg.setAlpha(135 if self._hovered else (95 if self._expanded else 65))
            rim = QColor(pal.accent if self._hovered else pal.border_subtle)
            rim.setAlpha(190 if self._hovered else 145)
            p.setPen(QPen(rim, 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(r, rad, rad)

        else:  # glass_glow (Cyberdeck)
            bg = QColor(pal.bg_card)
            bg.setAlpha(115 if self._hovered else (80 if self._expanded else 54))
            rim = QColor(pal.accent if (self._hovered or self._expanded) else pal.border_subtle)
            rim.setAlpha(175 if self._hovered else (120 if self._expanded else 90))
            p.setPen(QPen(rim, 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(r, rad, rad)
            if self._expanded:
                bar = QColor(self._alert_color or pal.accent)
                bar.setAlpha(210)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bar)
                p.drawRoundedRect(QRectF(r.left() + 1.5, r.top() + 5.0, 2.5, r.height() - 10.0), 1.2, 1.2)


class TerminalSection(QFrame):
    """Collapsible / expandable hardware module container adapting cleanly to all 4 UI Designs."""

    toggled = pyqtSignal(str, bool)
    animation_finished = pyqtSignal()
    context_requested = pyqtSignal(str, QPointF)

    def __init__(
        self,
        module_id: str,
        code: str,
        title: str,
        body: QWidget,
        palette: ThemePalette,
        design: UIDesignSpec | None = None,
        expanded: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.module_id = module_id
        self.body = body
        self._palette = palette
        self._design = design or DESIGNS["romulus"]
        self._expanded = expanded
        self._animating = False
        self._cur_h = 0.0
        self._target_h = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAutoFillBackground(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._header = _SectionHeaderBar(code, title, palette, self._design, self)
        self._header.clicked.connect(self.toggle)
        self._header.context_requested.connect(lambda pt: self.context_requested.emit(self.module_id, pt))
        lay.addWidget(self._header)

        self._body_wrap = QFrame(self)
        self._body_wrap.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._body_wrap.setAutoFillBackground(False)
        bw_lay = QVBoxLayout(self._body_wrap)
        bw_lay.setContentsMargins(9, 7, 9, 8)
        bw_lay.setSpacing(0)
        bw_lay.addWidget(body)
        lay.addWidget(self._body_wrap)

        self._header.set_expanded(expanded)
        if not expanded:
            self._body_wrap.setMaximumHeight(0)
            self._body_wrap.setVisible(False)
        else:
            self._body_wrap.setMaximumHeight(16777215)
            self._body_wrap.setVisible(True)

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def set_summary(self, text: str, alert_color: str | None = None) -> None:
        self._header.set_summary(text, alert_color)

    def _can_animate(self) -> bool:
        win = self.window()
        if win is not None:
            timer = getattr(win, "_anim_timer", None)
            if timer is not None:
                return bool(timer.isActive())
        return True

    def toggle(self) -> None:
        self.set_expanded(not self._expanded, animate=self._can_animate())

    def set_expanded(self, expanded: bool, animate: bool = True, emit_signal: bool = True) -> None:
        if animate and not self._can_animate():
            animate = False
        if expanded == self._expanded and not self._animating:
            return
        self._expanded = expanded
        self._header.set_expanded(expanded)

        if not animate:
            self._animating = False
            if expanded:
                self._body_wrap.setVisible(True)
                self._body_wrap.setMaximumHeight(16777215)
            else:
                self._body_wrap.setMaximumHeight(0)
                self._body_wrap.setVisible(False)
            self.updateGeometry()
            self.update()
            if emit_signal:
                self.toggled.emit(self.module_id, expanded)
            self.animation_finished.emit()
            return

        if expanded:
            self._body_wrap.setVisible(True)
            self._body_wrap.setMaximumHeight(16777215)
            full_h = max(28, self._body_wrap.sizeHint().height())
            self._cur_h = float(self._body_wrap.height()) if self._animating else 0.0
            self._target_h = float(full_h)
            self._body_wrap.setMaximumHeight(int(self._cur_h))
        else:
            cur = self._body_wrap.height()
            if cur <= 0:
                self._body_wrap.setMaximumHeight(0)
                self._body_wrap.setVisible(False)
                self._animating = False
                if emit_signal:
                    self.toggled.emit(self.module_id, expanded)
                self.animation_finished.emit()
                return
            self._cur_h = float(cur)
            self._target_h = 0.0
        self._animating = True
        if emit_signal:
            self.toggled.emit(self.module_id, expanded)

    def step_animation(self, dt: float, elapsed: float) -> bool:
        dirty = False
        if self._animating:
            self._cur_h = _damp(self._cur_h, self._target_h, 18.0, dt)
            if abs(self._cur_h - self._target_h) < 1.5:
                self._animating = False
                if self._expanded:
                    self._body_wrap.setMaximumHeight(16777215)
                else:
                    self._body_wrap.setMaximumHeight(0)
                    self._body_wrap.setVisible(False)
                self.updateGeometry()
                self.animation_finished.emit()
            else:
                self._body_wrap.setMaximumHeight(max(0, int(round(self._cur_h))))
                self.updateGeometry()
            self.update()
            dirty = True

        if self._expanded and hasattr(self.body, "step_animation"):
            dirty |= bool(self.body.step_animation(dt, elapsed))
        return dirty

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self._header.apply_design_and_theme(design, palette)
        if hasattr(self.body, "apply_design_and_theme"):
            self.body.apply_design_and_theme(design, palette)
        elif hasattr(self.body, "apply_theme"):
            self.body.apply_theme(palette)
        self.update()

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(self._design, palette)

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._body_wrap.isVisible():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bw = self._body_wrap.geometry()
        if bw.height() <= 1:
            return
        r = QRectF(bw).adjusted(0.5, 0.0, -0.5, -0.5)
        pal = self._palette
        hs = self._design.header_style

        bg = QColor(pal.bg_card)
        bg.setAlpha(140 if is_light_palette(pal) else 46)

        if hs in ("studio_pill", "glass_glow", "dot_pill"):
            rad = float(self._design.card_radius)
            r_box = r.adjusted(0.0, 2.0, 0.0, 0.0)
            p.setPen(QPen(QColor(pal.border_subtle), 0.9))
            p.setBrush(bg)
            p.drawRoundedRect(r_box, rad, rad)
        elif hs == "lcars_bar":
            r_box = r.adjusted(0.0, 2.0, 0.0, 0.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(r_box, 8.0, 8.0)
            spine = QColor(pal.accent2)
            spine.setAlpha(210)
            p.setBrush(spine)
            p.drawRoundedRect(QRectF(r_box.left(), r_box.top(), 4.0, r_box.height()), 2.0, 2.0)
            rim = QColor(pal.border_subtle)
            rim.setAlpha(120)
            p.setPen(QPen(rim, 0.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r_box, 8.0, 8.0)
        elif hs == "eink_rule":
            p.fillRect(r, bg)
            p.setPen(QPen(QColor(pal.border_subtle), 0.9))
            p.drawLine(r.topLeft(), r.bottomLeft())
            p.drawLine(r.bottomLeft(), r.bottomRight())
            p.drawLine(r.bottomRight(), r.topRight())
        elif hs == "nerv_chevron":
            ch = 7.0
            poly = QPolygonF(
                [
                    r.topLeft(),
                    r.topRight(),
                    QPointF(r.right(), r.bottom() - ch),
                    QPointF(r.right() - ch, r.bottom()),
                    r.bottomLeft(),
                ]
            )
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawPolygon(poly)
            rim = QColor(pal.accent)
            rim.setAlpha(170)
            p.setPen(QPen(rim, 1.1))
            p.drawPolyline(
                QPolygonF(
                    [
                        r.topLeft(),
                        r.bottomLeft(),
                        QPointF(r.right() - ch, r.bottom()),
                        QPointF(r.right(), r.bottom() - ch),
                        r.topRight(),
                    ]
                )
            )
        else:
            p.fillRect(r, bg)
            rim = QColor(pal.border_subtle if hs == "inverted" else pal.accent)
            rim.setAlpha(175 if hs == "inverted" else 115)
            p.setPen(QPen(rim, 1.0))
            p.drawLine(r.topLeft(), r.bottomLeft())
            p.drawLine(r.bottomLeft(), r.bottomRight())
            p.drawLine(r.bottomRight(), r.topRight())

            tick = QColor(pal.accent)
            tick.setAlpha(190)
            p.setPen(QPen(tick, 1.3))
            p.drawLine(QPointF(r.left(), r.bottom() - 5), r.bottomLeft())
            p.drawLine(r.bottomLeft(), QPointF(r.left() + 5, r.bottom()))
            p.drawLine(QPointF(r.right(), r.bottom() - 5), r.bottomRight())
            p.drawLine(r.bottomRight(), QPointF(r.right() - 5, r.bottom()))


class PhosphorBar(QWidget):
    """
    4-style design-aware damped meter:
    - blocks (Romulus):       Stepped square phosphor blocks + peak-hold cap
    - pipboy_ticks (Fallout): Classic [||||||||....] bracketed vertical tick gauge
    - led_pills (Braun):      Tactile rounded LED pills with glossy sheen
    - smooth_glow (Cyberdeck): Continuous glowing neon gradient pill bar + tip orb
    """

    def __init__(
        self,
        palette: ThemePalette,
        height: int = 8,
        segments: int = 20,
        color_start: str | None = None,
        color_end: str | None = None,
        bar_style: str = "blocks",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._bar_style = bar_style
        self._segments = segments
        self._target = 0.0
        self._display = 0.0
        self._peak = 0.0
        self._peak_hold = 0.0
        self._c1 = color_start
        self._c2 = color_end
        self._initialized = False
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_bar_style(self, bar_style: str) -> None:
        self._bar_style = bar_style
        self.update()

    def set_value(self, pct: float, color_start: str | None = None, color_end: str | None = None, animate: bool = True) -> None:
        val = max(0.0, min(100.0, float(pct)))
        self._target = val
        if not self._initialized or not animate:
            self._display = val
            self._peak = max(self._peak, val) if animate else val
            self._initialized = True
        if val >= self._peak:
            self._peak = val
            self._peak_hold = 0.55
        if color_start is not None:
            self._c1 = color_start
        if color_end is not None:
            self._c2 = color_end
        self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        dirty = False
        nxt = _damp(self._display, self._target, 11.0, dt)
        if abs(nxt - self._display) > 0.03:
            self._display = nxt
            dirty = True
        if self._peak_hold > 0.0:
            self._peak_hold = max(0.0, self._peak_hold - dt)
        elif self._peak > self._display + 0.5:
            self._peak = max(self._display, self._peak - 34.0 * dt)
            dirty = True
        if dirty:
            self.update()
        return dirty

    def apply_theme(self, palette: ThemePalette, bar_style: str | None = None) -> None:
        self._palette = palette
        if bar_style is not None:
            self._bar_style = bar_style
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        if w < 12:
            return

        c_start = QColor(self._c1 or self._palette.accent)
        c_end = QColor(self._c2 or self._c1 or self._palette.accent2)

        if self._bar_style == "smooth_glow":
            # Cyberdeck: continuous smooth neon gradient pill + glowing orb tip
            r = h * 0.5
            track = QColor(self._palette.bg_track)
            track.setAlpha(155)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(track)
            p.drawRoundedRect(QRectF(0, 0, w, h), r, r)

            tick = QColor(self._palette.border_subtle)
            tick.setAlpha(95)
            p.setPen(QPen(tick, 0.8))
            for frac in (0.25, 0.50, 0.75):
                p.drawLine(QPointF(w * frac, 1.0), QPointF(w * frac, h - 1.0))

            fw = max(0.0, w * (self._display / 100.0))
            if fw > 1.5:
                grad = QLinearGradient(0, 0, max(fw, 12.0), 0)
                grad.setColorAt(0.0, c_start)
                grad.setColorAt(1.0, c_end)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(grad)
                p.drawRoundedRect(QRectF(0, 0, max(fw, h), h), r, r)
                p.setBrush(QColor(255, 255, 255, 210))
                tx = min(w - r, max(r, fw - r))
                p.drawEllipse(QPointF(tx, r), max(1.3, r * 0.44), max(1.3, r * 0.44))
            return

        if self._bar_style == "lcars_pills":
            segs = max(6, min(14, int(w // 12)))
            gap = 2.5
            cell_w = (w - gap * (segs - 1)) / segs
            rad = h * 0.48
            c_off = QColor(self._palette.border_subtle)
            c_off.setAlpha(70)
            lit_float = (self._display / 100.0) * segs
            lit_full = int(lit_float)
            frac_tail = lit_float - lit_full
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(segs):
                x = i * (cell_w + gap)
                rect = QRectF(x, 0.4, cell_w, h - 0.8)
                col = _lerp_color(c_start, c_end, i / max(1, segs - 1))
                if i < lit_full:
                    p.setBrush(col)
                    p.drawRoundedRect(rect, rad, rad)
                elif i == lit_full and frac_tail > 0.14:
                    p.setBrush(c_off)
                    p.drawRoundedRect(rect, rad, rad)
                    dim = QColor(col)
                    dim.setAlpha(int(235 * frac_tail))
                    p.setBrush(dim)
                    p.drawRoundedRect(rect, rad, rad)
                else:
                    p.setBrush(c_off)
                    p.drawRoundedRect(rect, rad, rad)
            return

        if self._bar_style == "eink_hairline":
            track = QColor(self._palette.bg_track)
            track.setAlpha(210)
            p.setPen(QPen(QColor(self._palette.border_subtle), 0.9))
            p.setBrush(track)
            p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))

            fw = max(0.0, (w - 2.0) * (self._display / 100.0))
            if fw > 0.8:
                fill_c = QColor(c_end if self._display >= 78.0 else self._palette.text_primary)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(fill_c)
                p.drawRect(QRectF(1.0, 1.0, fw, h - 2.0))
            p.setPen(QPen(QColor(self._palette.bg_shell), 0.9))
            for frac in (0.25, 0.50, 0.75):
                tx = w * frac
                p.drawLine(QPointF(tx, 1.0), QPointF(tx, h - 1.0))
            if self._peak > 4.0:
                px = max(1.5, min(w - 1.5, w * (self._peak / 100.0)))
                p.setPen(QPen(QColor(self._palette.accent), 1.6))
                p.drawLine(QPointF(px, 0.0), QPointF(px, h))
            return

        if self._bar_style == "nerv_slant":
            # Evangelion NERV slanted parallelogram tactical cells (///)
            segs = max(8, min(self._segments, int(w // 7)))
            skew = min(4.0, h * 0.45)
            gap = 2.0
            usable_w = max(8.0, w - skew - 1.0)
            cell_w = (usable_w - gap * (segs - 1)) / segs
            c_off = QColor(self._palette.bg_track)
            c_off.setAlpha(125)
            c_rim = QColor(self._palette.border_subtle)
            c_rim.setAlpha(135)
            lit_float = (self._display / 100.0) * segs
            lit_full = int(lit_float)
            frac_tail = lit_float - lit_full
            peak_idx = int((self._peak / 100.0) * segs) - 1

            for i in range(segs):
                x = 0.5 + i * (cell_w + gap)
                poly = QPolygonF(
                    [
                        QPointF(x + skew, 0.5),
                        QPointF(x + skew + cell_w, 0.5),
                        QPointF(x + cell_w, h - 0.5),
                        QPointF(x, h - 0.5),
                    ]
                )
                col = _lerp_color(c_start, c_end, i / max(1, segs - 1))
                if i < lit_full:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(col)
                    p.drawPolygon(poly)
                elif i == lit_full and frac_tail > 0.12:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(c_off)
                    p.drawPolygon(poly)
                    dim = QColor(col)
                    dim.setAlpha(int(230 * frac_tail))
                    p.setBrush(dim)
                    p.drawPolygon(poly)
                else:
                    p.setPen(QPen(c_rim, 0.7))
                    p.setBrush(c_off)
                    p.drawPolygon(poly)
                if peak_idx == i and peak_idx >= lit_full and self._peak > 4.0:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(self._palette.text_primary))
                    p.drawPolygon(poly)
            return

        if self._bar_style == "lcars_pills":
            segs = max(10, min(20, int(w // 12)))
            gap = 2.5
            cell_w = (w - gap * (segs - 1)) / segs
            rad = h * 0.48
            used_n = int(round((self._used_disp / 100.0) * segs))
            cache_n = int(round((self._cache_disp / 100.0) * segs))
            c_app1 = QColor(self._palette.accent)
            c_app2 = QColor(self._palette.hot if self._used_disp >= 90 else self._palette.accent2)
            c_cache = QColor(self._palette.ok)
            c_cache.setAlpha(155)
            c_off = QColor(self._palette.border_subtle)
            c_off.setAlpha(65)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(segs):
                x = i * (cell_w + gap)
                rect = QRectF(x, 0.5, cell_w, h - 1.0)
                if i < used_n:
                    p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
                elif i < used_n + cache_n:
                    p.setBrush(c_cache)
                else:
                    p.setBrush(c_off)
                p.drawRoundedRect(rect, rad, rad)
            return

        if self._bar_style == "eink_hairline":
            p.setPen(QPen(QColor(self._palette.border_subtle), 0.9))
            p.setBrush(QColor(self._palette.bg_track))
            p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))
            uw = (w - 2.0) * (self._used_disp / 100.0)
            cw = (w - 2.0) * (self._cache_disp / 100.0)
            p.setPen(Qt.PenStyle.NoPen)
            if uw > 0.8:
                p.setBrush(QColor(self._palette.hot if self._used_disp >= 90 else self._palette.text_primary))
                p.drawRect(QRectF(1.0, 1.0, uw, h - 2.0))
            if cw > 0.8:
                p.setBrush(QColor(self._palette.accent2))
                p.drawRect(QRectF(1.0 + uw + 1.0, 1.0, max(0.0, cw - 1.0), h - 2.0))
            p.setPen(QPen(QColor(self._palette.bg_shell), 0.9))
            for frac in (0.25, 0.50, 0.75):
                p.drawLine(QPointF(w * frac, 1.0), QPointF(w * frac, h - 1.0))
            return

        if self._bar_style == "dot_circles":
            # Nothing OS crisp circular LED dot meter (●●●●●○○○○)
            rad = max(1.8, min(3.4, (h - 1.2) * 0.5))
            diam = rad * 2.0
            gap = 2.6
            segs = max(8, min(self._segments + 4, int((w + gap) // (diam + gap))))
            step = (w - diam) / max(1, segs - 1)
            cy = h * 0.5
            lit_float = (self._display / 100.0) * segs
            lit_full = int(lit_float)
            frac_tail = lit_float - lit_full
            peak_idx = int((self._peak / 100.0) * segs) - 1
            c_off = QColor(self._palette.border_subtle)
            c_off.setAlpha(85)

            p.setPen(Qt.PenStyle.NoPen)
            for i in range(segs):
                cx = rad + i * step
                col = _lerp_color(c_start, c_end, i / max(1, segs - 1))
                if i < lit_full:
                    p.setBrush(col)
                    p.drawEllipse(QPointF(cx, cy), rad, rad)
                elif i == lit_full and frac_tail > 0.14:
                    p.setBrush(c_off)
                    p.drawEllipse(QPointF(cx, cy), rad, rad)
                    dim = QColor(col)
                    dim.setAlpha(int(230 * frac_tail))
                    p.setBrush(dim)
                    p.drawEllipse(QPointF(cx, cy), rad, rad)
                else:
                    p.setBrush(c_off)
                    p.drawEllipse(QPointF(cx, cy), rad * 0.85, rad * 0.85)
                if peak_idx == i and peak_idx >= lit_full and self._peak > 4.0:
                    p.setBrush(QColor(self._palette.accent2))
                    p.drawEllipse(QPointF(cx, cy), rad, rad)
            return

        if self._bar_style == "pipboy_ticks":
            # Fallout Pip-Boy: [|||||||||||.......] bracketed vertical ticks!
            bcol = QColor(self._palette.accent)
            bcol.setAlpha(195)
            p.setPen(QPen(bcol, 1.2))
            # Left [ and right ] brackets
            p.drawLine(QPointF(1.0, 0.5), QPointF(1.0, h - 0.5))
            p.drawLine(QPointF(1.0, 0.5), QPointF(4.0, 0.5))
            p.drawLine(QPointF(1.0, h - 0.5), QPointF(4.0, h - 0.5))
            p.drawLine(QPointF(w - 1.0, 0.5), QPointF(w - 1.0, h - 0.5))
            p.drawLine(QPointF(w - 4.0, 0.5), QPointF(w - 1.0, 0.5))
            p.drawLine(QPointF(w - 4.0, h - 0.5), QPointF(w - 1.0, h - 0.5))

            inner_x = 5.5
            inner_w = max(8.0, w - 11.0)
            ticks = max(12, int(inner_w // 4.5))
            step = inner_w / max(1, ticks)
            lit = int(round((self._display / 100.0) * ticks))
            c_dim = QColor(self._palette.border_subtle)
            c_dim.setAlpha(120)
            for i in range(ticks):
                tx = inner_x + i * step + step * 0.35
                if i < lit:
                    p.setPen(QPen(_lerp_color(c_start, c_end, i / max(1, ticks - 1)), 2.0))
                    p.drawLine(QPointF(tx, 1.5), QPointF(tx, h - 1.5))
                else:
                    p.setPen(QPen(c_dim, 1.0))
                    p.drawPoint(QPointF(tx, h * 0.5))
            return

        # blocks (Romulus, radius=0) or led_pills (Braun, rounded radius=2.5)
        rounded = (self._bar_style == "led_pills")
        rad = min(2.4, h * 0.36) if rounded else 0.0
        segs = max(8, min(self._segments, int(w // 6)))
        gap = 2.0
        cell_w = (w - gap * (segs - 1)) / segs

        c_off = QColor(self._palette.bg_track)
        c_off.setAlpha(115)
        c_rim = QColor(self._palette.border_subtle)
        c_rim.setAlpha(110)

        lit_float = (self._display / 100.0) * segs
        lit_full = int(lit_float)
        frac_tail = lit_float - lit_full
        peak_idx = int((self._peak / 100.0) * segs) - 1

        for i in range(segs):
            x = i * (cell_w + gap)
            rect = QRectF(x, 0.5, cell_w, h - 1.0)
            col = _lerp_color(c_start, c_end, i / max(1, segs - 1))

            if i < lit_full:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawRoundedRect(rect, rad, rad)
                if rounded:
                    p.setBrush(QColor(255, 255, 255, 65))
                    p.drawRoundedRect(QRectF(x + 0.5, 1.0, max(1.0, cell_w - 1.0), max(1.2, (h - 2.0) * 0.32)), 1.0, 1.0)
            elif i == lit_full and frac_tail > 0.12:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c_off)
                p.drawRoundedRect(rect, rad, rad)
                dim = QColor(col)
                dim.setAlpha(int(230 * frac_tail))
                p.setBrush(dim)
                p.drawRoundedRect(rect, rad, rad)
            else:
                p.setPen(QPen(c_rim, 0.6))
                p.setBrush(c_off)
                p.drawRoundedRect(rect, rad, rad)

            if peak_idx == i and peak_idx >= lit_full and self._peak > 4.0:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(self._palette.text_primary))
                p.drawRoundedRect(rect, rad, rad)


class SegmentedMemBar(QWidget):
    """Design-aware segmented memory bar (App Used + Page Cache + Free)."""

    def __init__(self, palette: ThemePalette, height: int = 9, bar_style: str = "blocks", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._bar_style = bar_style
        self._used_target = 0.0
        self._cache_target = 0.0
        self._used_disp = 0.0
        self._cache_disp = 0.0
        self._init = False
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_values(self, used_pct: float, cache_pct: float, animate: bool = True) -> None:
        self._used_target = max(0.0, min(100.0, used_pct))
        self._cache_target = max(0.0, min(100.0 - self._used_target, cache_pct))
        if not self._init or not animate:
            self._used_disp = self._used_target
            self._cache_disp = self._cache_target
            self._init = True
        self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        u = _damp(self._used_disp, self._used_target, 9.5, dt)
        c = _damp(self._cache_disp, self._cache_target, 9.5, dt)
        if abs(u - self._used_disp) > 0.03 or abs(c - self._cache_disp) > 0.03:
            self._used_disp = u
            self._cache_disp = c
            self.update()
            return True
        return False

    def apply_theme(self, palette: ThemePalette, bar_style: str | None = None) -> None:
        self._palette = palette
        if bar_style is not None:
            self._bar_style = bar_style
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        if w < 16:
            return

        if self._bar_style == "smooth_glow":
            r = h * 0.5
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(0, 0, w, h), r, r)
            p.setClipPath(clip)
            track = QColor(self._palette.bg_track)
            track.setAlpha(155)
            p.fillRect(QRectF(0, 0, w, h), track)
            uw = w * (self._used_disp / 100.0)
            cw = w * (self._cache_disp / 100.0)
            if uw > 0.5:
                grad = QLinearGradient(0, 0, max(uw, 10.0), 0)
                grad.setColorAt(0.0, QColor(self._palette.accent))
                grad.setColorAt(1.0, QColor(self._palette.hot if self._used_disp >= 90 else self._palette.accent2))
                p.fillRect(QRectF(0, 0, uw, h), grad)
            if cw > 0.5:
                cc = QColor(self._palette.ok)
                cc.setAlpha(125)
                p.fillRect(QRectF(uw + 1.5, 0, max(0.0, cw - 1.5), h), cc)
            return

        if self._bar_style == "lcars_pills":
            segs = max(10, min(20, int(w // 12)))
            gap = 2.5
            cell_w = (w - gap * (segs - 1)) / segs
            rad = h * 0.48
            used_n = int(round((self._used_disp / 100.0) * segs))
            cache_n = int(round((self._cache_disp / 100.0) * segs))
            c_app1 = QColor(self._palette.accent)
            c_app2 = QColor(self._palette.hot if self._used_disp >= 90 else self._palette.accent2)
            c_cache = QColor(self._palette.ok)
            c_cache.setAlpha(155)
            c_off = QColor(self._palette.border_subtle)
            c_off.setAlpha(65)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(segs):
                x = i * (cell_w + gap)
                rect = QRectF(x, 0.5, cell_w, h - 1.0)
                if i < used_n:
                    p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
                elif i < used_n + cache_n:
                    p.setBrush(c_cache)
                else:
                    p.setBrush(c_off)
                p.drawRoundedRect(rect, rad, rad)
            return

        if self._bar_style == "eink_hairline":
            p.setPen(QPen(QColor(self._palette.border_subtle), 0.9))
            p.setBrush(QColor(self._palette.bg_track))
            p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))
            uw = (w - 2.0) * (self._used_disp / 100.0)
            cw = (w - 2.0) * (self._cache_disp / 100.0)
            p.setPen(Qt.PenStyle.NoPen)
            if uw > 0.8:
                p.setBrush(QColor(self._palette.hot if self._used_disp >= 90 else self._palette.text_primary))
                p.drawRect(QRectF(1.0, 1.0, uw, h - 2.0))
            if cw > 0.8:
                p.setBrush(QColor(self._palette.accent2))
                p.drawRect(QRectF(1.0 + uw + 1.0, 1.0, max(0.0, cw - 1.0), h - 2.0))
            p.setPen(QPen(QColor(self._palette.bg_shell), 0.9))
            for frac in (0.25, 0.50, 0.75):
                p.drawLine(QPointF(w * frac, 1.0), QPointF(w * frac, h - 1.0))
            return

        if self._bar_style == "dot_circles":
            rad = max(2.0, min(3.8, (h - 1.2) * 0.5))
            diam = rad * 2.0
            gap = 2.6
            segs = max(12, min(34, int((w + gap) // (diam + gap))))
            step = (w - diam) / max(1, segs - 1)
            cy = h * 0.5
            used_n = int(round((self._used_disp / 100.0) * segs))
            cache_n = int(round((self._cache_disp / 100.0) * segs))
            c_app1 = QColor(self._palette.accent)
            c_app2 = QColor(self._palette.hot if self._used_disp >= 90 else self._palette.text_primary)
            c_cache = QColor(self._palette.text_muted)
            c_cache.setAlpha(180)
            c_off = QColor(self._palette.border_subtle)
            c_off.setAlpha(80)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(segs):
                cx = rad + i * step
                if i < used_n:
                    p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
                    p.drawEllipse(QPointF(cx, cy), rad, rad)
                elif i < used_n + cache_n:
                    p.setBrush(c_cache)
                    p.drawEllipse(QPointF(cx, cy), rad * 0.9, rad * 0.9)
                else:
                    p.setBrush(c_off)
                    p.drawEllipse(QPointF(cx, cy), rad * 0.8, rad * 0.8)
            return

        if self._bar_style == "lcars_pills":
            segs = max(6, min(14, int(w // 12)))
            gap = 2.5
            cell_w = (w - gap * (segs - 1)) / segs
            rad = h * 0.48
            c_off = QColor(self._palette.border_subtle)
            c_off.setAlpha(70)
            lit_float = (self._display / 100.0) * segs
            lit_full = int(lit_float)
            frac_tail = lit_float - lit_full
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(segs):
                x = i * (cell_w + gap)
                rect = QRectF(x, 0.4, cell_w, h - 0.8)
                col = _lerp_color(c_start, c_end, i / max(1, segs - 1))
                if i < lit_full:
                    p.setBrush(col)
                    p.drawRoundedRect(rect, rad, rad)
                elif i == lit_full and frac_tail > 0.14:
                    p.setBrush(c_off)
                    p.drawRoundedRect(rect, rad, rad)
                    dim = QColor(col)
                    dim.setAlpha(int(235 * frac_tail))
                    p.setBrush(dim)
                    p.drawRoundedRect(rect, rad, rad)
                else:
                    p.setBrush(c_off)
                    p.drawRoundedRect(rect, rad, rad)
            return

        if self._bar_style == "eink_hairline":
            track = QColor(self._palette.bg_track)
            track.setAlpha(210)
            p.setPen(QPen(QColor(self._palette.border_subtle), 0.9))
            p.setBrush(track)
            p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))

            fw = max(0.0, (w - 2.0) * (self._display / 100.0))
            if fw > 0.8:
                fill_c = QColor(c_end if self._display >= 78.0 else self._palette.text_primary)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(fill_c)
                p.drawRect(QRectF(1.0, 1.0, fw, h - 2.0))
            p.setPen(QPen(QColor(self._palette.bg_shell), 0.9))
            for frac in (0.25, 0.50, 0.75):
                tx = w * frac
                p.drawLine(QPointF(tx, 1.0), QPointF(tx, h - 1.0))
            if self._peak > 4.0:
                px = max(1.5, min(w - 1.5, w * (self._peak / 100.0)))
                p.setPen(QPen(QColor(self._palette.accent), 1.6))
                p.drawLine(QPointF(px, 0.0), QPointF(px, h))
            return

        if self._bar_style == "nerv_slant":
            segs = max(12, min(28, int(w // 10)))
            skew = min(4.0, h * 0.45)
            gap = 2.0
            usable_w = max(8.0, w - skew - 1.0)
            cell_w = (usable_w - gap * (segs - 1)) / segs
            used_n = int(round((self._used_disp / 100.0) * segs))
            cache_n = int(round((self._cache_disp / 100.0) * segs))
            c_app1 = QColor(self._palette.accent)
            c_app2 = QColor(self._palette.hot if self._used_disp >= 90 else self._palette.accent2)
            c_cache = QColor(self._palette.text_muted)
            c_cache.setAlpha(175)
            c_off = QColor(self._palette.bg_track)
            c_off.setAlpha(115)
            c_rim = QColor(self._palette.border_subtle)
            c_rim.setAlpha(120)
            for i in range(segs):
                x = 0.5 + i * (cell_w + gap)
                poly = QPolygonF(
                    [
                        QPointF(x + skew, 0.5),
                        QPointF(x + skew + cell_w, 0.5),
                        QPointF(x + cell_w, h - 0.5),
                        QPointF(x, h - 0.5),
                    ]
                )
                if i < used_n:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
                    p.drawPolygon(poly)
                elif i < used_n + cache_n:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(c_cache)
                    p.drawPolygon(poly)
                else:
                    p.setPen(QPen(c_rim, 0.6))
                    p.setBrush(c_off)
                    p.drawPolygon(poly)
            return

        rad = 2.2 if self._bar_style == "led_pills" else 0.0
        segs = max(14, min(30, int(w // 9)))
        gap = 2.0
        cell_w = (w - gap * (segs - 1)) / segs
        used_n = int(round((self._used_disp / 100.0) * segs))
        cache_n = int(round((self._cache_disp / 100.0) * segs))

        c_app1 = QColor(self._palette.accent)
        c_app2 = QColor(self._palette.hot if self._used_disp >= 90 else self._palette.accent2)
        c_cache = QColor(self._palette.text_muted)
        c_cache.setAlpha(175)
        c_off = QColor(self._palette.bg_track)
        c_off.setAlpha(110)
        c_rim = QColor(self._palette.border_subtle)
        c_rim.setAlpha(115)

        for i in range(segs):
            x = i * (cell_w + gap)
            rect = QRectF(x, 0.5, cell_w, h - 1.0)
            if i < used_n:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
                p.drawRoundedRect(rect, rad, rad)
            elif i < used_n + cache_n:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c_cache)
                p.drawRoundedRect(rect, rad, rad)
            else:
                p.setPen(QPen(c_rim, 0.6))
                p.setBrush(c_off)
                p.drawRoundedRect(rect, rad, rad)


class PhosphorScope(QWidget):
    """Design-aware vector oscilloscope / glass area chart with interactive hover crosshair."""

    def __init__(
        self,
        palette: ThemePalette,
        max_points: int = 48,
        height: int = 38,
        max_val: float | None = 100.0,
        color1: str | None = None,
        color2: str | None = None,
        unit: str = "%",
        sample_interval_s: float = 1.0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._radius = 0.0
        self._max_points = max_points
        self._max_val = max_val
        self._c1 = color1
        self._c2 = color2
        self._unit = unit
        self._sample_interval_s = max(0.2, float(sample_interval_s))
        self._series1: deque[float] = deque([0.0] * max_points, maxlen=max_points)
        self._series2: deque[float] | None = None
        self._head1_disp = 0.0
        self._head2_disp = 0.0
        self._pulse = 0.5
        self._hover_idx: int | None = None
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def set_sample_interval(self, seconds: float) -> None:
        self._sample_interval_s = max(0.2, float(seconds))

    def set_hover_index(self, idx: int | None) -> None:
        if idx is None:
            self._hover_idx = None
        else:
            n = len(self._series1)
            self._hover_idx = max(0, min(n - 1, int(idx))) if n > 0 else None
        self.update()

    @property
    def hover_index(self) -> int | None:
        return self._hover_idx

    def hover_readout_text(self) -> str:
        """Return compact formatted scrubbing text for the active hover sample (or '')."""
        if self._hover_idx is None or not self._series1:
            return ""
        n = len(self._series1)
        idx = max(0, min(n - 1, self._hover_idx))
        age_s = (n - 1 - idx) * self._sample_interval_s
        t_lbl = "NOW" if age_s < 0.5 else f"-{age_s:.0f}s"
        v1 = self._series1[idx]
        u = self._unit

        def _fmt_v(val: float) -> str:
            if u == "%":
                return f"{val:.0f}%"
            if val >= 100.0:
                return f"{val:.0f}{u}"
            return f"{val:.1f}{u}"

        if self._series2 is not None and idx < len(self._series2):
            v2 = self._series2[idx]
            return f"{t_lbl} {_fmt_v(v1)}/{_fmt_v(v2)}"
        return f"{t_lbl} {_fmt_v(v1)}"

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        inner_l = 3.5
        inner_w = max(1.0, float(self.width()) - 7.5)
        n = len(self._series1)
        if n >= 2:
            frac = max(0.0, min(1.0, (event.position().x() - inner_l) / inner_w))
            self._hover_idx = int(round(frac * (n - 1)))
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()
        super().leaveEvent(event)

    def push(self, val1: float, val2: float | None = None) -> None:
        v1 = max(0.0, float(val1))
        prev1 = self._series1[-1] if self._series1 else v1
        self._series1.append(v1)
        self._head1_disp = prev1
        if val2 is not None:
            v2 = max(0.0, float(val2))
            if self._series2 is None:
                self._series2 = deque([0.0] * self._max_points, maxlen=self._max_points)
                self._head2_disp = v2
            else:
                self._head2_disp = self._series2[-1]
            self._series2.append(v2)
        self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        self._pulse = 0.5 + 0.5 * math.sin(elapsed * 4.5)
        moving = False
        if self._series1:
            t1 = self._series1[-1]
            if abs(self._head1_disp - t1) > 0.12:
                self._head1_disp = _damp(self._head1_disp, t1, 9.0, dt)
                moving = True
            else:
                self._head1_disp = t1
        if self._series2:
            t2 = self._series2[-1]
            if abs(self._head2_disp - t2) > 0.12:
                self._head2_disp = _damp(self._head2_disp, t2, 9.0, dt)
                moving = True
            else:
                self._head2_disp = t2
        # Repaint at 30 FPS while trace head converges; throttle idle glow pulse to ~4 FPS (Conky-light)
        last_p = getattr(self, "_last_pulse_ts", 0.0)
        if moving or self._hover_idx is not None or (elapsed - last_p) >= 0.25:
            self._last_pulse_ts = elapsed
            self.update()
            return True
        return False

    def set_colors(self, color1: str | None = None, color2: str | None = None) -> None:
        if color1 is not None:
            self._c1 = color1
        if color2 is not None:
            self._c2 = color2
        self.update()

    def apply_theme(self, palette: ThemePalette, radius: float = 0.0) -> None:
        self._palette = palette
        self._radius = radius
        self.update()

    def _draw_trace(self, p: QPainter, vals: deque[float], head_override: float, peak: float, color_hex: str, rect: QRectF, fill_alpha: int, dashed: bool = False) -> None:
        n = len(vals)
        if n < 2:
            return
        step = rect.width() / (n - 1)
        pts = [
            QPointF(rect.left() + i * step, rect.bottom() - (min(head_override if i == n - 1 else v, peak) / peak) * rect.height())
            for i, v in enumerate(vals)
        ]
        line_path = QPainterPath(pts[0])
        for i in range(1, n):
            prev, cur = pts[i - 1], pts[i]
            mx = (prev.x() + cur.x()) * 0.5
            line_path.cubicTo(QPointF(mx, prev.y()), QPointF(mx, cur.y()), cur)

        c = QColor(color_hex)
        if not dashed:
            fill_path = QPainterPath(line_path)
            fill_path.lineTo(QPointF(pts[-1].x(), rect.bottom()))
            fill_path.lineTo(QPointF(pts[0].x(), rect.bottom()))
            fill_path.closeSubpath()
            grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
            c_top, c_bot = QColor(c), QColor(c)
            c_top.setAlpha(fill_alpha)
            c_bot.setAlpha(4)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            p.fillPath(fill_path, grad)
            bloom = QColor(c)
            bloom.setAlpha(62)
            p.setPen(QPen(bloom, 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(line_path)

        p.setPen(QPen(c, 1.3, Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(line_path)

        last = pts[-1]
        rad = 4.0 + 1.8 * self._pulse
        halo = QRadialGradient(last, rad)
        hc = QColor(c)
        hc.setAlpha(int(125 + 65 * self._pulse))
        halo.setColorAt(0.0, hc)
        halo.setColorAt(1.0, QColor(c.red(), c.green(), c.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(last, rad, rad)
        p.setBrush(QColor(255, 255, 255, 235))
        p.drawEllipse(last, 1.4, 1.4)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        well = QColor(self._palette.bg_track)
        well.setAlpha(185 if is_light_palette(self._palette) else 115)
        rim = QColor(self._palette.border_subtle)
        rim.setAlpha(200 if is_light_palette(self._palette) else 160)
        p.setPen(QPen(rim, 0.9))
        p.setBrush(well)
        p.drawRoundedRect(outer, self._radius, self._radius)

        grid = QColor(self._palette.border_subtle)
        grid.setAlpha(70)
        p.setPen(QPen(grid, 0.8, Qt.PenStyle.DotLine))
        mid_y = outer.center().y()
        p.drawLine(QPointF(outer.left() + 4.0, mid_y), QPointF(outer.right() - 4.0, mid_y))
        for frac in (0.25, 0.50, 0.75):
            gx = outer.left() + outer.width() * frac
            p.drawLine(QPointF(gx, outer.top() + 3.0), QPointF(gx, outer.bottom() - 3.0))

        inner = outer.adjusted(3.0, 4.0, -4.0, -3.0)
        if self._max_val is not None:
            peak = self._max_val
        else:
            mx = max(self._series1)
            if self._series2 is not None:
                mx = max(mx, max(self._series2))
            peak = max(10.0, mx * 1.18)

        if self._series2 is not None:
            self._draw_trace(p, self._series2, self._head2_disp, peak, self._c2 or self._palette.text_secondary, inner, 32, dashed=True)
        self._draw_trace(p, self._series1, self._head1_disp, peak, self._c1 or self._palette.accent, inner, 64, dashed=False)

        # Interactive hover CRT crosshair + reticle + inline timestamped readout pill
        if self._hover_idx is not None and len(self._series1) >= 2:
            n = len(self._series1)
            idx = max(0, min(n - 1, self._hover_idx))
            step = inner.width() / (n - 1)
            hx = inner.left() + idx * step

            xh = QColor(self._palette.text_primary)
            xh.setAlpha(165)
            p.setPen(QPen(xh, 0.9, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(hx, outer.top() + 2.0), QPointF(hx, outer.bottom() - 2.0))

            y1 = inner.bottom() - (min(self._series1[idx], peak) / peak) * inner.height()
            p.setPen(QPen(QColor(self._c1 or self._palette.accent), 1.3))
            p.setBrush(QColor(self._palette.bg_shell))
            p.drawEllipse(QPointF(hx, y1), 3.0, 3.0)

            if self._series2 is not None and idx < len(self._series2):
                y2 = inner.bottom() - (min(self._series2[idx], peak) / peak) * inner.height()
                p.setPen(QPen(QColor(self._c2 or self._palette.accent2), 1.2))
                p.drawEllipse(QPointF(hx, y2), 2.5, 2.5)

            txt = self.hover_readout_text()
            if txt and outer.width() >= 58:
                p.setFont(mono_font(7, bold=True))
                tw = min(outer.width() - 8.0, p.fontMetrics().horizontalAdvance(txt) + 8.0)
                th = 13.0
                on_right = hx < outer.center().x()
                bx = (outer.right() - tw - 3.0) if on_right else (outer.left() + 3.0)
                by = outer.top() + 2.5
                pill = QRectF(bx, by, tw, th)
                pbg = QColor(self._palette.bg_shell)
                pbg.setAlpha(225)
                p.setPen(QPen(QColor(self._palette.accent), 0.9))
                p.setBrush(pbg)
                p.drawRoundedRect(pill, min(3.0, self._radius), min(3.0, self._radius))
                p.setPen(QColor(self._palette.text_primary))
                p.drawText(pill, Qt.AlignmentFlag.AlignCenter, txt)


class SpectrumEqualizer(QWidget):
    """Design-aware per-core spectrum analyzer (stacked CRT bricks or smooth rounded pill bars)."""

    def __init__(self, palette: ThemePalette, height: int = 38, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._radius = 0.0
        self._smooth_bars = False
        self._dot_mode = False
        self._targets: list[float] = []
        self._display: list[float] = []
        self._peaks: list[float] = []
        self._peak_holds: list[float] = []
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_cores(self, values: list[float], animate: bool = True) -> None:
        vals = [max(0.0, min(100.0, float(v))) for v in values]
        self._targets = vals
        if len(self._display) != len(vals) or not animate:
            self._display = list(vals)
            self._peaks = list(vals)
            self._peak_holds = [0.4] * len(vals)
        else:
            for i, v in enumerate(vals):
                if v >= self._peaks[i]:
                    self._peaks[i] = v
                    self._peak_holds[i] = 0.55
        self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        dirty = False
        for i in range(len(self._targets)):
            nxt = _damp(self._display[i], self._targets[i], 11.0, dt)
            if abs(nxt - self._display[i]) > 0.05:
                self._display[i] = nxt
                dirty = True
            if self._peak_holds[i] > 0.0:
                self._peak_holds[i] = max(0.0, self._peak_holds[i] - dt)
            elif self._peaks[i] > self._display[i] + 0.5:
                self._peaks[i] = max(self._display[i], self._peaks[i] - 36.0 * dt)
                dirty = True
        if dirty:
            self.update()
        return dirty

    def apply_theme(self, palette: ThemePalette, radius: float = 0.0, smooth_bars: bool = False, dot_mode: bool = False) -> None:
        self._palette = palette
        self._radius = radius
        self._smooth_bars = smooth_bars
        self._dot_mode = dot_mode
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        well = QColor(self._palette.bg_track)
        well.setAlpha(185 if is_light_palette(self._palette) else 115)
        rim = QColor(self._palette.border_subtle)
        rim.setAlpha(200 if is_light_palette(self._palette) else 160)
        p.setPen(QPen(rim, 0.9))
        p.setBrush(well)
        p.drawRoundedRect(outer, self._radius, self._radius)

        n = len(self._display)
        if n == 0:
            return

        pad_x, pad_y = 5.0, 4.0
        gap_x = 3.0 if n <= 12 else 1.5
        col_w = max(2.0, (outer.width() - pad_x * 2 - gap_x * (n - 1)) / n)
        usable_h = outer.height() - pad_y * 2

        if self._dot_mode:
            # Nothing Dot-Matrix circular LED column array
            rows = 6
            gap_y = 2.0
            dot_r = max(1.4, min(2.4, min(col_w * 0.42, (usable_h - gap_y * (rows - 1)) / (rows * 2.0))))
            step_y = (usable_h - dot_r * 2.0) / max(1, rows - 1)
            c_lit = QColor(self._palette.text_primary)
            c_hi = QColor(self._palette.accent2)
            c_off = QColor(self._palette.border_subtle)
            c_off.setAlpha(68)
            p.setPen(Qt.PenStyle.NoPen)
            for col_i, val in enumerate(self._display):
                cx = outer.left() + pad_x + col_i * (col_w + gap_x) + col_w * 0.5
                lit_rows = int(math.ceil((val / 100.0) * rows)) if val > 2.0 else 0
                peak_row = int((self._peaks[col_i] / 100.0) * rows) - 1
                for r_i in range(rows):
                    cy = outer.bottom() - pad_y - dot_r - r_i * step_y
                    if r_i < lit_rows:
                        p.setBrush(c_hi if r_i >= rows - 1 else c_lit)
                        p.drawEllipse(QPointF(cx, cy), dot_r, dot_r)
                    elif r_i == peak_row and self._peaks[col_i] > 6.0:
                        p.setBrush(c_hi)
                        p.drawEllipse(QPointF(cx, cy), dot_r, dot_r)
                    else:
                        p.setBrush(c_off)
                        p.drawEllipse(QPointF(cx, cy), dot_r * 0.82, dot_r * 0.82)
            return

        if self._smooth_bars:
            p.setPen(Qt.PenStyle.NoPen)
            for col_i, val in enumerate(self._display):
                x = outer.left() + pad_x + col_i * (col_w + gap_x)
                slot = QColor(self._palette.border_subtle)
                slot.setAlpha(55)
                p.setBrush(slot)
                p.drawRoundedRect(QRectF(x, outer.top() + pad_y, col_w, usable_h), 2.0, 2.0)

                bh = max(2.0, usable_h * (val / 100.0))
                y = outer.bottom() - pad_y - bh
                grad = QLinearGradient(0, outer.top() + pad_y, 0, outer.bottom() - pad_y)
                grad.setColorAt(0.0, QColor(self._palette.hot if val >= 88 else self._palette.accent))
                grad.setColorAt(1.0, QColor(self._palette.accent2))
                p.setBrush(grad)
                p.drawRoundedRect(QRectF(x, y, col_w, bh), 2.0, 2.0)
            return

        rows = 7
        gap_y = 1.6
        brick_h = (usable_h - gap_y * (rows - 1)) / rows
        c_low = QColor(self._palette.accent)
        c_mid = QColor(self._palette.accent2)
        c_hi = QColor(self._palette.hot)
        c_off = QColor(self._palette.border_subtle)
        c_off.setAlpha(60)
        brad = min(1.5, self._radius * 0.25)

        p.setPen(Qt.PenStyle.NoPen)
        for col_i, val in enumerate(self._display):
            x = outer.left() + pad_x + col_i * (col_w + gap_x)
            lit_rows = int(math.ceil((val / 100.0) * rows)) if val > 2.0 else 0
            peak_row = int((self._peaks[col_i] / 100.0) * rows) - 1
            for r_i in range(rows):
                y = outer.bottom() - pad_y - (r_i + 1) * brick_h - r_i * gap_y
                rect = QRectF(x, y, col_w, brick_h)
                if r_i < lit_rows:
                    frac = r_i / max(1, rows - 1)
                    col = _lerp_color(c_low, c_mid, frac * 1.2) if frac < 0.84 else c_hi
                    p.setBrush(col)
                    p.drawRoundedRect(rect, brad, brad)
                elif r_i == peak_row and self._peaks[col_i] > 6.0:
                    p.setBrush(QColor(self._palette.text_primary))
                    p.drawRoundedRect(rect, brad, brad)
                else:
                    p.setBrush(c_off)
                    p.drawRoundedRect(rect, brad, brad)


class HtopCoreMatrix(QWidget):
    """
    Pure-QPainter htop-style per-core visualizer built to scale cleanly from 4T to 256T+ CPUs:
    - 'htop': Adaptive multi-column htop bars (1/2/4/8 cols) with stacked USR (accent) + SYS (hot) + IOW (warn)
    - 'heat': Ultra-dense 2D LED core heatmap grid (up to 16x16 = 256 cores) with CCD/NUMA group spacing
    Hover any core cell to inspect exact CORE # · TOTAL% (USR / SYS / IOW).
    """

    def __init__(self, palette: ThemePalette, mode: str = "htop", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = DESIGNS["romulus"]
        self._mode = mode if mode in ("htop", "heat") else "htop"
        self._targets: list[tuple[float, float, float]] = []
        self._display: list[tuple[float, float, float]] = []
        self._cell_rects: list[QRectF] = []
        self._hover_idx: int | None = None
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(64)

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def hover_core(self) -> int | None:
        return self._hover_idx

    def set_hover_core(self, idx: int | None) -> None:
        if idx is None or not self._display:
            self._hover_idx = None
        else:
            self._hover_idx = max(0, min(len(self._display) - 1, int(idx)))
        self.update()

    def hover_readout_text(self) -> str:
        if self._hover_idx is None or not (0 <= self._hover_idx < len(self._display)):
            return ""
        u, s, iw = self._display[self._hover_idx]
        tot = min(100.0, u + s + iw)
        pad = 3 if len(self._display) >= 100 else 2
        return f"C{self._hover_idx:0{pad}d} {tot:3.0f}% (U{u:.0f} S{s:.0f} W{iw:.0f})"

    def set_mode(self, mode: str) -> None:
        if mode in ("htop", "heat") and mode != self._mode:
            self._mode = mode
            self._sync_height()
            self.update()

    def set_cores(self, splits: list[tuple[float, float, float]], animate: bool = True) -> None:
        cleaned = [
            (max(0.0, min(100.0, float(u))), max(0.0, min(100.0, float(s))), max(0.0, min(100.0, float(iw))))
            for u, s, iw in splits
        ]
        prev_n = len(self._targets)
        self._targets = cleaned
        if len(self._display) != len(cleaned) or not animate:
            self._display = list(cleaned)
        if len(cleaned) != prev_n:
            self._sync_height()
        self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        dirty = False
        for i, (tu, ts, tiw) in enumerate(self._targets):
            du, ds, diw = self._display[i]
            nu = _damp(du, tu, 11.0, dt)
            ns = _damp(ds, ts, 11.0, dt)
            niw = _damp(diw, tiw, 11.0, dt)
            if abs(nu - du) > 0.08 or abs(ns - ds) > 0.08 or abs(niw - diw) > 0.08:
                self._display[i] = (nu, ns, niw)
                dirty = True
        if dirty:
            self.update()
        return dirty

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._design = design
        self._palette = palette
        self.update()

    @staticmethod
    def layout_spec(n_cores: int, mode: str) -> tuple[int, int, int]:
        """Return (cols, rows, preferred_height_px) cleanly scaling from 1 to 256+ cores."""
        n = max(1, n_cores)
        if mode == "heat":
            if n <= 8:
                cols, cell_h = 4, 21
            elif n <= 16:
                cols, cell_h = 8, 19
            elif n <= 32:
                cols, cell_h = 8, 16
            elif n <= 64:
                cols, cell_h = 16, 15
            elif n <= 128:
                cols, cell_h = 16, 13
            else:
                cols, cell_h = 16, 11
            rows = (n + cols - 1) // cols
            # Extra 3px CCD/NUMA group gap every 4 rows on >=64T CPUs
            extra_gaps = max(0, (rows - 1) // 4) * 3 if n >= 64 else 0
            h = min(244, rows * (cell_h + 2) + 8 + extra_gaps)
            return cols, rows, max(36, h)

        # mode == "htop"
        if n <= 4:
            cols, row_h = 1, 15
        elif n <= 16:
            cols, row_h = 2, 14
        elif n <= 32:
            cols, row_h = 4, 13
        elif n <= 64:
            cols, row_h = 4, 11
        else:
            cols, row_h = 8, 11 if n <= 128 else 9
        rows = (n + cols - 1) // cols
        extra_gaps = max(0, (rows - 1) // 8) * 3 if n >= 64 else 0
        h = min(244, rows * (row_h + 2) + 8 + extra_gaps)
        return cols, rows, max(38, h)

    def _sync_height(self) -> None:
        n = len(self._display) or 8
        _cols, _rows, h = self.layout_spec(n, self._mode)
        if self.height() != h or self.minimumHeight() != h or self.maximumHeight() != h:
            self.setFixedHeight(h)
            self.updateGeometry()
            parent = self.parentWidget()
            while parent is not None:
                lay = parent.layout()
                if lay is not None:
                    lay.invalidate()
                    lay.activate()
                parent.updateGeometry()
                if parent.isWindow():
                    break
                parent = parent.parentWidget()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pt = event.position()
        hit: int | None = None
        for idx, rc in enumerate(self._cell_rects):
            if rc.contains(pt):
                hit = idx
                break
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        des = self._design
        rad = min(6.0, float(des.card_radius) * 0.65)
        light = is_light_palette(pal)

        well = QColor(pal.bg_track)
        well.setAlpha(185 if light else 118)
        rim = QColor(pal.border_subtle)
        rim.setAlpha(200 if light else 160)
        p.setPen(QPen(rim, 0.9))
        p.setBrush(well)
        p.drawRoundedRect(outer, rad, rad)

        n = len(self._display)
        self._cell_rects = []
        if n == 0:
            return

        cols, rows, _ = self.layout_spec(n, self._mode)
        pad_x, pad_y = 5.0, 4.0
        inner = outer.adjusted(pad_x, pad_y, -pad_x, -pad_y)

        if self._mode == "heat":
            self._paint_heatmap(p, inner, n, cols, rows)
        else:
            self._paint_htop_bars(p, inner, n, cols, rows)

        # Interactive floating hover core telemetry pill
        if self._hover_idx is not None and 0 <= self._hover_idx < len(self._cell_rects):
            hrc = self._cell_rects[self._hover_idx]
            p.setPen(QPen(QColor(pal.text_primary), 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(hrc.adjusted(-0.5, -0.5, 0.5, 0.5), 2.0, 2.0)

            txt = self.hover_readout_text()
            if txt:
                p.setFont(mono_font(7, bold=True))
                tw = min(outer.width() - 10.0, p.fontMetrics().horizontalAdvance(txt) + 10.0)
                th = 14.0
                on_right = hrc.center().x() < outer.center().x()
                on_bot = hrc.center().y() < outer.center().y() and outer.height() >= 48
                bx = (outer.right() - tw - 4.0) if on_right else (outer.left() + 4.0)
                by = (outer.bottom() - th - 3.0) if on_bot else (outer.top() + 3.0)
                pill = QRectF(bx, by, tw, th)
                pbg = QColor(pal.bg_shell)
                pbg.setAlpha(235)
                p.setPen(QPen(QColor(pal.accent), 1.0))
                p.setBrush(pbg)
                p.drawRoundedRect(pill, min(3.0, rad), min(3.0, rad))
                p.setPen(QColor(pal.text_primary))
                p.drawText(pill, Qt.AlignmentFlag.AlignCenter, txt)

    def _paint_htop_bars(self, p: QPainter, inner: QRectF, n: int, cols: int, rows: int) -> None:
        pal = self._palette
        bs = self._design.bar_style
        light = is_light_palette(pal)

        col_gap = 7.0 if cols <= 2 else (6.0 if cols == 4 else 3.0)
        row_gap = 2.0
        group_breaks = max(0, (rows - 1) // 8) if n >= 64 else 0
        cell_w = (inner.width() - col_gap * (cols - 1)) / cols
        cell_h = max(7.0, (inner.height() - row_gap * max(0, rows - 1) - group_breaks * 3.0) / rows)

        c_usr = QColor(pal.text_primary if light else pal.accent)
        c_sys = QColor(pal.hot)
        c_iow = QColor(pal.accent2 if light else pal.warn)
        c_track = QColor(pal.border_subtle)
        c_track.setAlpha(75 if not light else 115)
        c_lbl = QColor(pal.text_muted)
        c_val = QColor(pal.text_secondary)

        idx_w = 17.0 if cols <= 2 else (14.0 if cols == 4 else (16.0 if n >= 100 else 12.0))
        pct_w = 26.0 if cols <= 2 else (20.0 if cols == 4 else 0.0)
        use_ticks = bs in ("blocks", "pipboy_ticks", "nerv_slant")
        use_dots = bs == "dot_circles"
        bar_rad = (cell_h * 0.35) if bs in ("lcars_pills", "smooth_glow", "led_pills") else 0.0

        for i, (u, s, iw) in enumerate(self._display):
            # Column-major htop order (like real htop: left column 0..N/2-1, right column N/2..N-1)
            col_i = i // rows
            row_i = i % rows
            if col_i >= cols:
                col_i = i % cols
                row_i = i // cols
            extra_y = (row_i // 8) * 3.0 if n >= 64 else 0.0
            x = inner.left() + col_i * (cell_w + col_gap)
            y = inner.top() + row_i * (cell_h + row_gap) + extra_y
            rc = QRectF(x, y, cell_w, cell_h)
            self._cell_rects.append(rc)

            tot = min(100.0, u + s + iw)
            # Core index label (00..63 or 000..127 without wrapping!)
            p.setPen(QColor(pal.accent if tot >= 75.0 else c_lbl))
            p.setFont(mono_font(7 if cols <= 4 else 6, bold=(tot >= 75.0)))
            lbl_txt = f"{i:02d}" if n < 100 else f"{i:03d}"
            p.drawText(QRectF(x, y, idx_w, cell_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, lbl_txt)

            bx = x + idx_w + 2.0
            bw = max(8.0, cell_w - idx_w - pct_w - (4.0 if pct_w > 0 else 2.0))
            bh = max(4.0, cell_h - 3.0)
            by = y + (cell_h - bh) * 0.5
            brect = QRectF(bx, by, bw, bh)

            if use_ticks and bw >= 22.0:
                # Authentic htop [||||||.....] vertical tick bars!
                ticks = max(6, int(bw // 3.4))
                step = bw / ticks
                u_n = int(round((u / 100.0) * ticks))
                s_n = int(round((s / 100.0) * ticks))
                iw_n = int(round((iw / 100.0) * ticks))
                if tot > 2.0 and (u_n + s_n + iw_n) == 0:
                    u_n = 1
                for ti in range(ticks):
                    tx = bx + ti * step + step * 0.45
                    if ti < u_n:
                        p.setPen(QPen(c_usr, 1.8))
                        p.drawLine(QPointF(tx, by + 0.5), QPointF(tx, by + bh - 0.5))
                    elif ti < u_n + s_n:
                        p.setPen(QPen(c_sys, 1.8))
                        p.drawLine(QPointF(tx, by + 0.5), QPointF(tx, by + bh - 0.5))
                    elif ti < u_n + s_n + iw_n:
                        p.setPen(QPen(c_iow, 1.8))
                        p.drawLine(QPointF(tx, by + 0.5), QPointF(tx, by + bh - 0.5))
                    else:
                        p.setPen(QPen(c_track, 1.0))
                        p.drawPoint(QPointF(tx, by + bh * 0.5))
            elif use_dots and bw >= 20.0:
                dr = max(1.3, min(2.3, bh * 0.42))
                dots = max(5, int(bw // (dr * 2.0 + 1.8)))
                step = (bw - dr * 2.0) / max(1, dots - 1)
                u_n = int(round((u / 100.0) * dots))
                s_n = int(round((s / 100.0) * dots))
                iw_n = int(round((iw / 100.0) * dots))
                p.setPen(Qt.PenStyle.NoPen)
                for ti in range(dots):
                    cx = bx + dr + ti * step
                    if ti < u_n:
                        p.setBrush(c_usr)
                    elif ti < u_n + s_n:
                        p.setBrush(c_sys)
                    elif ti < u_n + s_n + iw_n:
                        p.setBrush(c_iow)
                    else:
                        p.setBrush(c_track)
                    p.drawEllipse(QPointF(cx, by + bh * 0.5), dr, dr)
            else:
                # Stacked smooth/hairline horizontal htop bar (optimal for 64–256T & Cyberdeck/LCARS/E-Ink)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c_track)
                p.drawRoundedRect(brect, bar_rad, bar_rad)
                uw = bw * (u / 100.0)
                sw = bw * (s / 100.0)
                iww = bw * (iw / 100.0)
                if uw > 0.6:
                    p.setBrush(c_usr)
                    p.drawRoundedRect(QRectF(bx, by, uw, bh), bar_rad, bar_rad)
                if sw > 0.6:
                    p.setBrush(c_sys)
                    p.drawRoundedRect(QRectF(bx + uw, by, min(bw - uw, sw), bh), bar_rad, bar_rad)
                if iww > 0.6:
                    p.setBrush(c_iow)
                    p.drawRoundedRect(QRectF(bx + uw + sw, by, min(bw - uw - sw, iww), bh), bar_rad, bar_rad)

            if pct_w > 0:
                p.setPen(QColor(pal.hot if tot >= 90 else (pal.warn if tot >= 72 else c_val)))
                p.setFont(mono_font(7, bold=(tot >= 72)))
                ptxt = f"{tot:3.0f}%" if cols <= 2 else f"{tot:2.0f}"
                p.drawText(
                    QRectF(x + cell_w - pct_w, y, pct_w, cell_h),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    ptxt,
                )

    def _paint_heatmap(self, p: QPainter, inner: QRectF, n: int, cols: int, rows: int) -> None:
        pal = self._palette
        light = is_light_palette(pal)
        use_dots = self._design.bar_style == "dot_circles"

        # Subtle horizontal & vertical CCD/NUMA block gaps on high-core CPUs (>= 32T)
        h_gap = 2.0
        v_gap = 2.0
        mid_col_gap = 4.0 if (cols >= 16 and n >= 64) else 0.0
        group_row_gaps = max(0, (rows - 1) // 4) * 3.0 if n >= 64 else 0.0

        tile_w = (inner.width() - h_gap * (cols - 1) - mid_col_gap) / cols
        tile_h = max(7.0, (inner.height() - v_gap * max(0, rows - 1) - group_row_gaps) / rows)
        trad = min(3.0, float(self._design.button_radius) * 0.45)

        c_idle = QColor(pal.bg_card if light else pal.border_subtle)
        c_idle.setAlpha(175 if light else 62)
        c_low = QColor(pal.text_primary if light else pal.accent)
        c_mid = QColor(pal.accent if light else pal.accent2)
        c_hot = QColor(pal.hot)
        c_iow = QColor(pal.warn)

        for i, (u, s, iw) in enumerate(self._display):
            row_i = i // cols
            col_i = i % cols
            gx = mid_col_gap if (mid_col_gap > 0 and col_i >= cols // 2) else 0.0
            gy = (row_i // 4) * 3.0 if n >= 64 else 0.0
            x = inner.left() + col_i * (tile_w + h_gap) + gx
            y = inner.top() + row_i * (tile_h + v_gap) + gy
            rc = QRectF(x, y, tile_w, tile_h)
            self._cell_rects.append(rc)

            tot = min(100.0, u + s + iw)
            if tot < 2.0:
                fill = c_idle
            else:
                frac = tot / 100.0
                if s >= 20.0 or frac >= 0.88:
                    fill = _lerp_color(c_mid, c_hot, min(1.0, max((frac - 0.65) / 0.35, s / 40.0)))
                elif frac >= 0.45:
                    fill = _lerp_color(c_low, c_mid, (frac - 0.45) / 0.45)
                else:
                    fill = _lerp_color(c_idle, c_low, 0.25 + frac * 1.65)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            if use_dots:
                r_dot = max(2.0, min(tile_w, tile_h) * 0.44)
                p.drawEllipse(rc.center(), r_dot, r_dot)
            else:
                p.drawRoundedRect(rc, trad, trad)

            # Tiny kernel-sys (top-right red pip) or iowait (bottom-right amber pip) markers on dense tiles
            if not use_dots and tile_w >= 12.0 and tile_h >= 10.0:
                if s >= 12.0:
                    p.setBrush(c_hot)
                    p.drawRect(QRectF(rc.right() - 3.0, rc.top() + 1.0, 2.2, 2.2))
                if iw >= 8.0:
                    p.setBrush(c_iow)
                    p.drawRect(QRectF(rc.right() - 3.0, rc.bottom() - 3.2, 2.2, 2.2))

            # Crisp label inside tiles when tile size allows (<=32 cores)
            if not use_dots and tile_w >= 26.0 and tile_h >= 14.0:
                ink_col = QColor(pal.bg_ink if (tot >= 48.0 and not light) else (pal.bg_shell if (tot >= 52.0 and light) else pal.text_primary))
                p.setPen(ink_col)
                p.setFont(mono_font(7 if tile_w >= 44.0 else 6, bold=True))
                lbl = f"C{i:02d} {tot:2.0f}%" if tile_w >= 56.0 else f"{tot:2.0f}%"
                p.drawText(rc, Qt.AlignmentFlag.AlignCenter, lbl)
