"""Shared UI widget utilities, formatters, color/damping helpers, and basic indicators."""

from __future__ import annotations

from collections.abc import Callable
import math

from PyQt6.QtCore import QObject, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QLabel, QWidget

from ..theme import ThemePalette, hex_rgba, pick_mono_font_family


def set_style_cached(widget: QWidget, css: str) -> None:
    """Apply a widget stylesheet only when the CSS string actually changes."""
    if getattr(widget, "_rigbay_cached_css", None) == css:
        return
    widget._rigbay_cached_css = css  # type: ignore[attr-defined]
    widget.setStyleSheet(css)


def schedule_once(parent: QObject, msec: int, slot: Callable[[], None]) -> QTimer:
    """Run a single-shot QTimer bound to a parent QObject so destruction cancels it."""
    timer = QTimer(parent)
    timer.setSingleShot(True)
    timer.timeout.connect(slot)
    timer.timeout.connect(timer.deleteLater)
    timer.start(msec)
    return timer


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
        nxt = 1.0 if wave > 0.42 else 0.12
        if abs(nxt - self._alpha) < 0.02:
            return False
        self._alpha = nxt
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
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self._dragging = True
        self._value = self._value_from_x(event.position().x())
        self.update()
        self.opacity_changed.emit(self._value)
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not (self._dragging and (event.buttons() & Qt.MouseButton.LeftButton)):
            super().mouseMoveEvent(event)
            return
        v = self._value_from_x(event.position().x())
        if abs(v - self._value) >= 0.01:
            self._value = v
            self.update()
            self.opacity_changed.emit(v)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if not self._dragging:
            super().mouseReleaseEvent(event)
            return
        self._dragging = False
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802
        dy = event.angleDelta().y()
        if dy == 0:
            super().wheelEvent(event)
            return
        self._value = max(0.25, min(1.0, round(self._value + (0.05 if dy > 0 else -0.05), 2)))
        self.update()
        self.opacity_changed.emit(self._value)
        event.accept()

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
        seg_rad = min(1.5, self._radius)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(segs):
            x = left + i * (cw + gap)
            p.setBrush(c_on if i < lit else c_off)
            p.drawRoundedRect(QRectF(x, 5.0, cw, r.height() - 9.0), seg_rad, seg_rad)

        p.setPen(QColor(pal.text_primary))
        p.setFont(mono_font(8, bold=True))
        pct_txt = f"{int(round(self._value * 100))}%"
        p.drawText(QRectF(self.width() - 32.0, 0.0, 30.0, self.height()), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, pct_txt)
