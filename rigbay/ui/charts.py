"""Design-aware vector charts, bars, oscilloscopes, spectrum equalizers, and CPU core matrices."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable

from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt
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
from PyQt6.QtWidgets import QSizePolicy, QWidget

from ..config import AlertThresholds
from ..theme import DESIGNS, ThemePalette, UIDesignSpec, is_light_palette
from .widget_utils import _damp, _lerp_color, mono_font


def _paint_pbar_smooth_glow(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    r = h * 0.5
    track = QColor(bar._palette.bg_track)
    track.setAlpha(155)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(track)
    p.drawRoundedRect(QRectF(0, 0, w, h), r, r)

    tick = QColor(bar._palette.border_subtle)
    tick.setAlpha(95)
    p.setPen(QPen(tick, 0.8))
    for frac in (0.25, 0.50, 0.75):
        p.drawLine(QPointF(w * frac, 1.0), QPointF(w * frac, h - 1.0))

    fw = max(0.0, w * (bar._display / 100.0))
    if fw <= 1.5:
        return
    grad = QLinearGradient(0, 0, max(fw, 12.0), 0)
    grad.setColorAt(0.0, c_start)
    grad.setColorAt(1.0, c_end)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(QRectF(0, 0, max(fw, h), h), r, r)
    p.setBrush(QColor(255, 255, 255, 210))
    tx = min(w - r, max(r, fw - r))
    p.drawEllipse(QPointF(tx, r), max(1.3, r * 0.44), max(1.3, r * 0.44))


def _paint_pbar_lcars_pills(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    segs = max(6, min(14, int(w // 12)))
    gap = 2.5
    cell_w = (w - gap * (segs - 1)) / segs
    rad = h * 0.48
    c_off = QColor(bar._palette.border_subtle)
    c_off.setAlpha(70)
    lit_float = (bar._display / 100.0) * segs
    lit_full = int(lit_float)
    frac_tail = lit_float - lit_full
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(segs):
        rect = QRectF(i * (cell_w + gap), 0.4, cell_w, h - 0.8)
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


def _paint_pbar_eink_hairline(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    track = QColor(bar._palette.bg_track)
    track.setAlpha(210)
    p.setPen(QPen(QColor(bar._palette.border_subtle), 0.9))
    p.setBrush(track)
    p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))

    fw = max(0.0, (w - 2.0) * (bar._display / 100.0))
    if fw > 0.8:
        hot_pct = min(bar._thresholds.vram_pct, 88.0)
        fill_c = QColor(c_end if bar._display >= hot_pct else bar._palette.text_primary)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill_c)
        p.drawRect(QRectF(1.0, 1.0, fw, h - 2.0))
    p.setPen(QPen(QColor(bar._palette.bg_shell), 0.9))
    for frac in (0.25, 0.50, 0.75):
        p.drawLine(QPointF(w * frac, 1.0), QPointF(w * frac, h - 1.0))
    if bar._peak > 4.0:
        px = max(1.5, min(w - 1.5, w * (bar._peak / 100.0)))
        p.setPen(QPen(QColor(bar._palette.accent), 1.6))
        p.drawLine(QPointF(px, 0.0), QPointF(px, h))


def _paint_pbar_nerv_slant(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    segs = max(8, min(bar._segments, int(w // 7)))
    skew = min(4.0, h * 0.45)
    gap = 2.0
    cell_w = (max(8.0, w - skew - 1.0) - gap * (segs - 1)) / segs
    c_off = QColor(bar._palette.bg_track)
    c_off.setAlpha(125)
    c_rim = QColor(bar._palette.border_subtle)
    c_rim.setAlpha(135)
    lit_float = (bar._display / 100.0) * segs
    lit_full = int(lit_float)
    frac_tail = lit_float - lit_full
    peak_idx = int((bar._peak / 100.0) * segs) - 1

    for i in range(segs):
        x = 0.5 + i * (cell_w + gap)
        poly = QPolygonF([QPointF(x + skew, 0.5), QPointF(x + skew + cell_w, 0.5), QPointF(x + cell_w, h - 0.5), QPointF(x, h - 0.5)])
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
        if peak_idx == i and peak_idx >= lit_full and bar._peak > 4.0:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(bar._palette.text_primary))
            p.drawPolygon(poly)


def _paint_pbar_dot_circles(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    rad = max(1.8, min(3.4, (h - 1.2) * 0.5))
    diam, gap = rad * 2.0, 2.6
    segs = max(8, min(bar._segments + 4, int((w + gap) // (diam + gap))))
    step = (w - diam) / max(1, segs - 1)
    cy = h * 0.5
    lit_float = (bar._display / 100.0) * segs
    lit_full = int(lit_float)
    frac_tail = lit_float - lit_full
    peak_idx = int((bar._peak / 100.0) * segs) - 1
    c_off = QColor(bar._palette.border_subtle)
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
        if peak_idx == i and peak_idx >= lit_full and bar._peak > 4.0:
            p.setBrush(QColor(bar._palette.accent2))
            p.drawEllipse(QPointF(cx, cy), rad, rad)


def _paint_pbar_pipboy_ticks(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    bcol = QColor(bar._palette.accent)
    bcol.setAlpha(195)
    p.setPen(QPen(bcol, 1.2))
    p.drawLine(QPointF(1.0, 0.5), QPointF(1.0, h - 0.5))
    p.drawLine(QPointF(1.0, 0.5), QPointF(4.0, 0.5))
    p.drawLine(QPointF(1.0, h - 0.5), QPointF(4.0, h - 0.5))
    p.drawLine(QPointF(w - 1.0, 0.5), QPointF(w - 1.0, h - 0.5))
    p.drawLine(QPointF(w - 4.0, 0.5), QPointF(w - 1.0, 0.5))
    p.drawLine(QPointF(w - 4.0, h - 0.5), QPointF(w - 1.0, h - 0.5))

    inner_x, inner_w = 5.5, max(8.0, w - 11.0)
    ticks = max(12, int(inner_w // 4.5))
    step = inner_w / max(1, ticks)
    lit = int(round((bar._display / 100.0) * ticks))
    c_dim = QColor(bar._palette.border_subtle)
    c_dim.setAlpha(120)
    for i in range(ticks):
        tx = inner_x + i * step + step * 0.35
        if i < lit:
            p.setPen(QPen(_lerp_color(c_start, c_end, i / max(1, ticks - 1)), 2.0))
            p.drawLine(QPointF(tx, 1.5), QPointF(tx, h - 1.5))
        else:
            p.setPen(QPen(c_dim, 1.0))
            p.drawPoint(QPointF(tx, h * 0.5))


def _draw_pbar_unlit_rects(p: QPainter, rects: list[QRectF], rad: float, rim_pen: QPen, c_off: QColor) -> None:
    if not rects:
        return
    p.setPen(rim_pen)
    p.setBrush(c_off)
    if rad <= 0.0:
        p.drawRects(rects)
        return
    for rect in rects:
        p.drawRoundedRect(rect, rad, rad)


def _paint_pbar_blocks_impl(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor, rounded: bool) -> None:
    rad = min(2.4, h * 0.36) if rounded else 0.0
    segs = max(8, min(bar._segments, int(w // 6)))
    gap = 2.0
    cell_w = (w - gap * (segs - 1)) / segs
    c_off = QColor(bar._palette.bg_track)
    c_off.setAlpha(115)
    c_rim = QColor(bar._palette.border_subtle)
    c_rim.setAlpha(110)
    rim_pen = QPen(c_rim, 0.6)
    hi_brush = QColor(255, 255, 255, 65)
    lit_float = (bar._display / 100.0) * segs
    lit_full = int(lit_float)
    frac_tail = lit_float - lit_full
    peak_idx = int((bar._peak / 100.0) * segs) - 1
    inv_span = 1.0 / max(1, segs - 1)
    step = cell_w + gap

    p.setPen(Qt.PenStyle.NoPen)
    unlit_rects: list[QRectF] = []
    for i in range(segs):
        x = i * step
        rect = QRectF(x, 0.5, cell_w, h - 1.0)
        if i < lit_full:
            p.setBrush(_lerp_color(c_start, c_end, i * inv_span))
            p.drawRoundedRect(rect, rad, rad) if rad > 0.0 else p.drawRect(rect)
            if rounded:
                p.setBrush(hi_brush)
                p.drawRoundedRect(QRectF(x + 0.5, 1.0, max(1.0, cell_w - 1.0), max(1.2, (h - 2.0) * 0.32)), 1.0, 1.0)
        elif i == lit_full and frac_tail > 0.12:
            p.setBrush(c_off)
            p.drawRoundedRect(rect, rad, rad) if rad > 0.0 else p.drawRect(rect)
            dim = QColor(_lerp_color(c_start, c_end, i * inv_span))
            dim.setAlpha(int(230 * frac_tail))
            p.setBrush(dim)
            p.drawRoundedRect(rect, rad, rad) if rad > 0.0 else p.drawRect(rect)
        else:
            unlit_rects.append(rect)

    _draw_pbar_unlit_rects(p, unlit_rects, rad, rim_pen, c_off)
    if 0 <= peak_idx < segs and peak_idx >= lit_full and bar._peak > 4.0:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(bar._palette.text_primary))
        prect = QRectF(peak_idx * step, 0.5, cell_w, h - 1.0)
        p.drawRoundedRect(prect, rad, rad) if rad > 0.0 else p.drawRect(prect)


def _paint_pbar_blocks(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    _paint_pbar_blocks_impl(bar, p, w, h, c_start, c_end, rounded=False)


def _paint_pbar_led_pills(bar: PhosphorBar, p: QPainter, w: float, h: float, c_start: QColor, c_end: QColor) -> None:
    _paint_pbar_blocks_impl(bar, p, w, h, c_start, c_end, rounded=True)


_PHOSPHOR_BAR_PAINTERS: dict[str, Callable[[PhosphorBar, QPainter, float, float, QColor, QColor], None]] = {
    "smooth_glow": _paint_pbar_smooth_glow,
    "lcars_pills": _paint_pbar_lcars_pills,
    "eink_hairline": _paint_pbar_eink_hairline,
    "nerv_slant": _paint_pbar_nerv_slant,
    "dot_circles": _paint_pbar_dot_circles,
    "pipboy_ticks": _paint_pbar_pipboy_ticks,
    "blocks": _paint_pbar_blocks,
    "led_pills": _paint_pbar_led_pills,
}


class PhosphorBar(QWidget):
    """Design-aware damped meter rendered via flat style dispatch table."""

    def __init__(
        self,
        palette: ThemePalette,
        height: int = 8,
        segments: int = 20,
        color_start: str | None = None,
        color_end: str | None = None,
        bar_style: str = "blocks",
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._thresholds = thresholds or AlertThresholds()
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

    def set_thresholds(self, thresholds: AlertThresholds | None) -> None:
        self._thresholds = thresholds or AlertThresholds()
        self.update()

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
        w, h = float(self.width()), float(self.height())
        if w < 12:
            return
        c_start = QColor(self._c1 or self._palette.accent)
        c_end = QColor(self._c2 or self._c1 or self._palette.accent2)
        painter_fn = _PHOSPHOR_BAR_PAINTERS.get(self._bar_style, _paint_pbar_blocks)
        painter_fn(self, p, w, h, c_start, c_end)


def _mbar_colors(bar: SegmentedMemBar) -> tuple[QColor, QColor, QColor]:
    pal = bar._palette
    hot_pct = bar._thresholds.vram_pct
    c_app1 = QColor(pal.accent)
    c_app2 = QColor(pal.hot if bar._used_disp >= hot_pct else pal.accent2)
    c_cache = QColor(pal.ok if bar._bar_style in ("smooth_glow", "lcars_pills") else pal.text_muted)
    c_cache.setAlpha(155 if bar._bar_style in ("smooth_glow", "lcars_pills") else 175)
    return c_app1, c_app2, c_cache


def _paint_mbar_smooth_glow(bar: SegmentedMemBar, p: QPainter, w: float, h: float) -> None:
    r = h * 0.5
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), r, r)
    p.setClipPath(clip)
    track = QColor(bar._palette.bg_track)
    track.setAlpha(155)
    p.fillRect(QRectF(0, 0, w, h), track)
    uw, cw = w * (bar._used_disp / 100.0), w * (bar._cache_disp / 100.0)
    c_app1, c_app2, c_cache = _mbar_colors(bar)
    if uw > 0.5:
        grad = QLinearGradient(0, 0, max(uw, 10.0), 0)
        grad.setColorAt(0.0, c_app1)
        grad.setColorAt(1.0, c_app2)
        p.fillRect(QRectF(0, 0, uw, h), grad)
    if cw > 0.5:
        c_cache.setAlpha(125)
        p.fillRect(QRectF(uw + 1.5, 0, max(0.0, cw - 1.5), h), c_cache)


def _paint_mbar_lcars_pills(bar: SegmentedMemBar, p: QPainter, w: float, h: float) -> None:
    segs = max(10, min(20, int(w // 12)))
    gap = 2.5
    cell_w = (w - gap * (segs - 1)) / segs
    rad = h * 0.48
    used_n = int(round((bar._used_disp / 100.0) * segs))
    cache_n = int(round((bar._cache_disp / 100.0) * segs))
    c_app1, c_app2, c_cache = _mbar_colors(bar)
    c_off = QColor(bar._palette.border_subtle)
    c_off.setAlpha(65)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(segs):
        rect = QRectF(i * (cell_w + gap), 0.5, cell_w, h - 1.0)
        if i < used_n:
            p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
        elif i < used_n + cache_n:
            p.setBrush(c_cache)
        else:
            p.setBrush(c_off)
        p.drawRoundedRect(rect, rad, rad)


def _paint_mbar_eink_hairline(bar: SegmentedMemBar, p: QPainter, w: float, h: float) -> None:
    pal = bar._palette
    p.setPen(QPen(QColor(pal.border_subtle), 0.9))
    p.setBrush(QColor(pal.bg_track))
    p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))
    uw, cw = (w - 2.0) * (bar._used_disp / 100.0), (w - 2.0) * (bar._cache_disp / 100.0)
    p.setPen(Qt.PenStyle.NoPen)
    if uw > 0.8:
        p.setBrush(QColor(pal.hot if bar._used_disp >= bar._thresholds.vram_pct else pal.text_primary))
        p.drawRect(QRectF(1.0, 1.0, uw, h - 2.0))
    if cw > 0.8:
        p.setBrush(QColor(pal.accent2))
        p.drawRect(QRectF(1.0 + uw + 1.0, 1.0, max(0.0, cw - 1.0), h - 2.0))
    p.setPen(QPen(QColor(pal.bg_shell), 0.9))
    for frac in (0.25, 0.50, 0.75):
        p.drawLine(QPointF(w * frac, 1.0), QPointF(w * frac, h - 1.0))


def _paint_mbar_dot_circles(bar: SegmentedMemBar, p: QPainter, w: float, h: float) -> None:
    rad = max(2.0, min(3.8, (h - 1.2) * 0.5))
    diam, gap = rad * 2.0, 2.6
    segs = max(12, min(34, int((w + gap) // (diam + gap))))
    step = (w - diam) / max(1, segs - 1)
    cy = h * 0.5
    used_n = int(round((bar._used_disp / 100.0) * segs))
    cache_n = int(round((bar._cache_disp / 100.0) * segs))
    c_app1 = QColor(bar._palette.accent)
    c_app2 = QColor(bar._palette.hot if bar._used_disp >= bar._thresholds.vram_pct else bar._palette.text_primary)
    c_cache = QColor(bar._palette.text_muted)
    c_cache.setAlpha(180)
    c_off = QColor(bar._palette.border_subtle)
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


def _paint_mbar_nerv_slant(bar: SegmentedMemBar, p: QPainter, w: float, h: float) -> None:
    segs = max(12, min(28, int(w // 10)))
    skew, gap = min(4.0, h * 0.45), 2.0
    cell_w = (max(8.0, w - skew - 1.0) - gap * (segs - 1)) / segs
    used_n = int(round((bar._used_disp / 100.0) * segs))
    cache_n = int(round((bar._cache_disp / 100.0) * segs))
    c_app1, c_app2, c_cache = _mbar_colors(bar)
    c_off = QColor(bar._palette.bg_track)
    c_off.setAlpha(115)
    c_rim = QColor(bar._palette.border_subtle)
    c_rim.setAlpha(120)
    for i in range(segs):
        x = 0.5 + i * (cell_w + gap)
        poly = QPolygonF([QPointF(x + skew, 0.5), QPointF(x + skew + cell_w, 0.5), QPointF(x + cell_w, h - 0.5), QPointF(x, h - 0.5)])
        if i < used_n:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
        elif i < used_n + cache_n:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c_cache)
        else:
            p.setPen(QPen(c_rim, 0.6))
            p.setBrush(c_off)
        p.drawPolygon(poly)


def _paint_mbar_pipboy_ticks(bar: SegmentedMemBar, p: QPainter, w: float, h: float) -> None:
    bcol = QColor(bar._palette.accent)
    bcol.setAlpha(195)
    p.setPen(QPen(bcol, 1.2))
    p.drawLine(QPointF(1.0, 0.5), QPointF(1.0, h - 0.5))
    p.drawLine(QPointF(1.0, 0.5), QPointF(4.0, 0.5))
    p.drawLine(QPointF(1.0, h - 0.5), QPointF(4.0, h - 0.5))
    p.drawLine(QPointF(w - 1.0, 0.5), QPointF(w - 1.0, h - 0.5))
    p.drawLine(QPointF(w - 4.0, 0.5), QPointF(w - 1.0, 0.5))
    p.drawLine(QPointF(w - 4.0, h - 0.5), QPointF(w - 1.0, h - 0.5))

    inner_x, inner_w = 5.5, max(8.0, w - 11.0)
    ticks = max(12, int(inner_w // 4.5))
    step = inner_w / max(1, ticks)
    used_n = int(round((bar._used_disp / 100.0) * ticks))
    cache_n = int(round((bar._cache_disp / 100.0) * ticks))
    c_app1, c_app2, c_cache = _mbar_colors(bar)
    c_dim = QColor(bar._palette.border_subtle)
    c_dim.setAlpha(120)
    for i in range(ticks):
        tx = inner_x + i * step + step * 0.35
        if i < used_n:
            p.setPen(QPen(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)), 2.0))
            p.drawLine(QPointF(tx, 1.5), QPointF(tx, h - 1.5))
        elif i < used_n + cache_n:
            p.setPen(QPen(c_cache, 1.8))
            p.drawLine(QPointF(tx, 1.5), QPointF(tx, h - 1.5))
        else:
            p.setPen(QPen(c_dim, 1.0))
            p.drawPoint(QPointF(tx, h * 0.5))


def _paint_mbar_blocks(bar: SegmentedMemBar, p: QPainter, w: float, h: float) -> None:
    rad = 2.2 if bar._bar_style == "led_pills" else 0.0
    segs = max(14, min(30, int(w // 9)))
    gap = 2.0
    cell_w = (w - gap * (segs - 1)) / segs
    used_n = int(round((bar._used_disp / 100.0) * segs))
    cache_n = int(round((bar._cache_disp / 100.0) * segs))
    c_app1, c_app2, c_cache = _mbar_colors(bar)
    c_off = QColor(bar._palette.bg_track)
    c_off.setAlpha(110)
    c_rim = QColor(bar._palette.border_subtle)
    c_rim.setAlpha(115)
    for i in range(segs):
        rect = QRectF(i * (cell_w + gap), 0.5, cell_w, h - 1.0)
        if i < used_n:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_lerp_color(c_app1, c_app2, i / max(1, used_n - 1)))
        elif i < used_n + cache_n:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c_cache)
        else:
            p.setPen(QPen(c_rim, 0.6))
            p.setBrush(c_off)
        p.drawRoundedRect(rect, rad, rad)


_SEG_MEM_BAR_PAINTERS: dict[str, Callable[[SegmentedMemBar, QPainter, float, float], None]] = {
    "smooth_glow": _paint_mbar_smooth_glow,
    "lcars_pills": _paint_mbar_lcars_pills,
    "eink_hairline": _paint_mbar_eink_hairline,
    "dot_circles": _paint_mbar_dot_circles,
    "nerv_slant": _paint_mbar_nerv_slant,
    "pipboy_ticks": _paint_mbar_pipboy_ticks,
    "blocks": _paint_mbar_blocks,
    "led_pills": _paint_mbar_blocks,
}


class SegmentedMemBar(QWidget):
    """Design-aware segmented memory bar (App Used + Page Cache + Free)."""

    def __init__(
        self,
        palette: ThemePalette,
        height: int = 9,
        bar_style: str = "blocks",
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._thresholds = thresholds or AlertThresholds()
        self._bar_style = bar_style
        self._used_target = 0.0
        self._cache_target = 0.0
        self._used_disp = 0.0
        self._cache_disp = 0.0
        self._init = False
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_thresholds(self, thresholds: AlertThresholds | None) -> None:
        self._thresholds = thresholds or AlertThresholds()
        self.update()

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
        w, h = float(self.width()), float(self.height())
        if w < 16:
            return
        painter_fn = _SEG_MEM_BAR_PAINTERS.get(self._bar_style, _paint_mbar_blocks)
        painter_fn(self, p, w, h)


def _fmt_scope_val(val: float, unit: str) -> str:
    if unit == "%":
        return f"{val:.0f}%"
    return f"{val:.0f}{unit}" if val >= 100.0 else f"{val:.1f}{unit}"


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
        v1 = _fmt_scope_val(self._series1[idx], self._unit)
        if self._series2 is not None and idx < len(self._series2):
            return f"{t_lbl} {v1}/{_fmt_scope_val(self._series2[idx], self._unit)}"
        return f"{t_lbl} {v1}"

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        inner_l, inner_w = 3.5, max(1.0, float(self.width()) - 7.5)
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
        self._head1_disp = self._series1[-1] if self._series1 else v1
        self._series1.append(v1)
        if val2 is not None:
            v2 = max(0.0, float(val2))
            if self._series2 is None:
                self._series2 = deque([0.0] * self._max_points, maxlen=self._max_points)
                self._head2_disp = v2
            else:
                self._head2_disp = self._series2[-1]
            self._series2.append(v2)
        self.update()

    def _damp_head(self, series: deque[float] | None, head_val: float, dt: float) -> tuple[float, bool]:
        if not series:
            return head_val, False
        target = series[-1]
        if abs(head_val - target) > 0.12:
            return _damp(head_val, target, 9.0, dt), True
        return target, False

    def step_animation(self, dt: float, elapsed: float) -> bool:
        self._pulse = 0.5 + 0.5 * math.sin(elapsed * 4.5)
        self._head1_disp, m1 = self._damp_head(self._series1, self._head1_disp, dt)
        self._head2_disp, m2 = self._damp_head(self._series2, self._head2_disp, dt)
        if m1 or m2 or self._hover_idx is not None:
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

    def _paint_hover_crosshair(self, p: QPainter, outer: QRectF, inner: QRectF, peak: float) -> None:
        if self._hover_idx is None or len(self._series1) < 2:
            return
        n = len(self._series1)
        idx = max(0, min(n - 1, self._hover_idx))
        hx = inner.left() + idx * (inner.width() / (n - 1))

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
        if not (txt and outer.width() >= 58):
            return
        p.setFont(mono_font(7, bold=True))
        tw = min(outer.width() - 8.0, p.fontMetrics().horizontalAdvance(txt) + 8.0)
        bx = (outer.right() - tw - 3.0) if hx < outer.center().x() else (outer.left() + 3.0)
        pill = QRectF(bx, outer.top() + 2.5, tw, 13.0)
        pbg = QColor(self._palette.bg_shell)
        pbg.setAlpha(225)
        p.setPen(QPen(QColor(self._palette.accent), 0.9))
        p.setBrush(pbg)
        p.drawRoundedRect(pill, min(3.0, self._radius), min(3.0, self._radius))
        p.setPen(QColor(self._palette.text_primary))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, txt)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        light = is_light_palette(self._palette)

        well = QColor(self._palette.bg_track)
        well.setAlpha(185 if light else 115)
        rim = QColor(self._palette.border_subtle)
        rim.setAlpha(200 if light else 160)
        p.setPen(QPen(rim, 0.9))
        p.setBrush(well)
        p.drawRoundedRect(outer, self._radius, self._radius)

        grid = QColor(self._palette.border_subtle)
        grid.setAlpha(70)
        p.setPen(QPen(grid, 0.8, Qt.PenStyle.DotLine))
        p.drawLine(QPointF(outer.left() + 4.0, outer.center().y()), QPointF(outer.right() - 4.0, outer.center().y()))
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
        self._paint_hover_crosshair(p, outer, inner, peak)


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

    def _paint_dots(self, p: QPainter, outer: QRectF, col_w: float, gap_x: float, usable_h: float) -> None:
        rows, pad_x, pad_y = 6, 5.0, 4.0
        dot_r = max(1.4, min(2.4, min(col_w * 0.42, (usable_h - 2.0 * (rows - 1)) / (rows * 2.0))))
        step_y = (usable_h - dot_r * 2.0) / max(1, rows - 1)
        c_lit, c_hi = QColor(self._palette.text_primary), QColor(self._palette.accent2)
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

    def _paint_smooth(self, p: QPainter, outer: QRectF, col_w: float, gap_x: float, usable_h: float) -> None:
        pad_x, pad_y = 5.0, 4.0
        slot = QColor(self._palette.border_subtle)
        slot.setAlpha(55)
        p.setPen(Qt.PenStyle.NoPen)
        for col_i, val in enumerate(self._display):
            x = outer.left() + pad_x + col_i * (col_w + gap_x)
            p.setBrush(slot)
            p.drawRoundedRect(QRectF(x, outer.top() + pad_y, col_w, usable_h), 2.0, 2.0)
            bh = max(2.0, usable_h * (val / 100.0))
            grad = QLinearGradient(0, outer.top() + pad_y, 0, outer.bottom() - pad_y)
            grad.setColorAt(0.0, QColor(self._palette.hot if val >= 88 else self._palette.accent))
            grad.setColorAt(1.0, QColor(self._palette.accent2))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(x, outer.bottom() - pad_y - bh, col_w, bh), 2.0, 2.0)

    def _paint_bricks(self, p: QPainter, outer: QRectF, col_w: float, gap_x: float, usable_h: float) -> None:
        rows, pad_x, pad_y, gap_y = 7, 5.0, 4.0, 1.6
        brick_h = (usable_h - gap_y * (rows - 1)) / rows
        c_low, c_mid, c_hi = QColor(self._palette.accent), QColor(self._palette.accent2), QColor(self._palette.hot)
        c_off = QColor(self._palette.border_subtle)
        c_off.setAlpha(60)
        brad = min(1.5, self._radius * 0.25)
        p.setPen(Qt.PenStyle.NoPen)
        for col_i, val in enumerate(self._display):
            x = outer.left() + pad_x + col_i * (col_w + gap_x)
            lit_rows = int(math.ceil((val / 100.0) * rows)) if val > 2.0 else 0
            peak_row = int((self._peaks[col_i] / 100.0) * rows) - 1
            for r_i in range(rows):
                rect = QRectF(x, outer.bottom() - pad_y - (r_i + 1) * brick_h - r_i * gap_y, col_w, brick_h)
                if r_i < lit_rows:
                    frac = r_i / max(1, rows - 1)
                    p.setBrush(_lerp_color(c_low, c_mid, frac * 1.2) if frac < 0.84 else c_hi)
                elif r_i == peak_row and self._peaks[col_i] > 6.0:
                    p.setBrush(QColor(self._palette.text_primary))
                else:
                    p.setBrush(c_off)
                p.drawRoundedRect(rect, brad, brad)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        light = is_light_palette(self._palette)

        well = QColor(self._palette.bg_track)
        well.setAlpha(185 if light else 115)
        rim = QColor(self._palette.border_subtle)
        rim.setAlpha(200 if light else 160)
        p.setPen(QPen(rim, 0.9))
        p.setBrush(well)
        p.drawRoundedRect(outer, self._radius, self._radius)

        n = len(self._display)
        if n == 0:
            return
        gap_x = 3.0 if n <= 12 else 1.5
        col_w = max(2.0, (outer.width() - 10.0 - gap_x * (n - 1)) / n)
        usable_h = outer.height() - 8.0
        if self._dot_mode:
            self._paint_dots(p, outer, col_w, gap_x, usable_h)
        elif self._smooth_bars:
            self._paint_smooth(p, outer, col_w, gap_x, usable_h)
        else:
            self._paint_bricks(p, outer, col_w, gap_x, usable_h)


class HtopCoreMatrix(QWidget):
    """Pure-QPainter htop-style per-core visualizer scaling cleanly from 4T to 256T+ CPUs."""

    def __init__(
        self,
        palette: ThemePalette,
        mode: str = "htop",
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = DESIGNS["romulus"]
        self._thresholds = thresholds or AlertThresholds()
        self._mode = mode if mode in ("htop", "heat") else "htop"
        self._targets: list[tuple[float, float, float]] = []
        self._display: list[tuple[float, float, float]] = []
        self._cell_rects: list[QRectF] = []
        self._hover_idx: int | None = None
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(64)

    def set_thresholds(self, thresholds: AlertThresholds | None) -> None:
        self._thresholds = thresholds or AlertThresholds()
        self.update()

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
            nu, ns, niw = _damp(du, tu, 11.0, dt), _damp(ds, ts, 11.0, dt), _damp(diw, tiw, 11.0, dt)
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
            cols, cell_h = (4, 21) if n <= 8 else ((8, 19) if n <= 16 else ((8, 16) if n <= 32 else ((16, 15) if n <= 64 else ((16, 13) if n <= 128 else (16, 11)))))
            rows = (n + cols - 1) // cols
            extra_gaps = max(0, (rows - 1) // 4) * 3 if n >= 64 else 0
            return cols, rows, max(36, min(244, rows * (cell_h + 2) + 8 + extra_gaps))

        cols, row_h = (1, 15) if n <= 4 else ((2, 14) if n <= 16 else ((4, 13) if n <= 32 else ((4, 11) if n <= 64 else (8, 11 if n <= 128 else 9))))
        rows = (n + cols - 1) // cols
        extra_gaps = max(0, (rows - 1) // 8) * 3 if n >= 64 else 0
        return cols, rows, max(38, min(244, rows * (row_h + 2) + 8 + extra_gaps))

    def _sync_height(self) -> None:
        n = len(self._display) or 8
        _cols, _rows, h = self.layout_spec(n, self._mode)
        if self.height() == h and self.minimumHeight() == h and self.maximumHeight() == h:
            return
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
        hit = next((idx for idx, rc in enumerate(self._cell_rects) if rc.contains(pt)), None)
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()
        super().leaveEvent(event)

    def _paint_hover_pill(self, p: QPainter, outer: QRectF, rad: float) -> None:
        if self._hover_idx is None or not (0 <= self._hover_idx < len(self._cell_rects)):
            return
        pal = self._palette
        hrc = self._cell_rects[self._hover_idx]
        p.setPen(QPen(QColor(pal.text_primary), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(hrc.adjusted(-0.5, -0.5, 0.5, 0.5), 2.0, 2.0)

        txt = self.hover_readout_text()
        if not txt:
            return
        p.setFont(mono_font(7, bold=True))
        tw = min(outer.width() - 10.0, p.fontMetrics().horizontalAdvance(txt) + 10.0)
        on_right = hrc.center().x() < outer.center().x()
        on_bot = hrc.center().y() < outer.center().y() and outer.height() >= 48
        bx = (outer.right() - tw - 4.0) if on_right else (outer.left() + 4.0)
        by = (outer.bottom() - 17.0) if on_bot else (outer.top() + 3.0)
        pill = QRectF(bx, by, tw, 14.0)
        pbg = QColor(pal.bg_shell)
        pbg.setAlpha(235)
        p.setPen(QPen(QColor(pal.accent), 1.0))
        p.setBrush(pbg)
        p.drawRoundedRect(pill, min(3.0, rad), min(3.0, rad))
        p.setPen(QColor(pal.text_primary))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, txt)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        rad = min(6.0, float(self._design.card_radius) * 0.65)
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
        inner = outer.adjusted(5.0, 4.0, -5.0, -4.0)
        if self._mode == "heat":
            self._paint_heatmap(p, inner, n, cols, rows)
        else:
            self._paint_htop_bars(p, inner, n, cols, rows)
        self._paint_hover_pill(p, outer, rad)

    @staticmethod
    def _draw_htop_ticks(
        p: QPainter,
        brect: QRectF,
        splits: tuple[float, float, float],
        pens: tuple[QPen, QPen, QPen, QPen],
    ) -> None:
        u, s, iw = splits
        pen_usr, pen_sys, pen_iow, pen_track = pens
        ticks = max(6, int(brect.width() // 3.4))
        step = brect.width() / ticks
        u_n = int(round((u / 100.0) * ticks))
        s_n = int(round((s / 100.0) * ticks))
        iw_n = int(round((iw / 100.0) * ticks))
        if min(100.0, u + s + iw) > 2.0 and (u_n + s_n + iw_n) == 0:
            u_n = 1

        left = brect.left() + step * 0.45
        y0, y1, ym = brect.top() + 0.5, brect.bottom() - 0.5, brect.center().y()
        end_u = min(ticks, u_n)
        end_s = min(ticks, u_n + s_n)
        end_iw = min(ticks, u_n + s_n + iw_n)

        for lo, hi, pen in ((0, end_u, pen_usr), (end_u, end_s, pen_sys), (end_s, end_iw, pen_iow)):
            if hi > lo:
                p.setPen(pen)
                p.drawLines([QLineF(left + ti * step, y0, left + ti * step, y1) for ti in range(lo, hi)])
        if end_iw < ticks:
            p.setPen(pen_track)
            p.drawPoints([QPointF(left + ti * step, ym) for ti in range(end_iw, ticks)])

    def _draw_htop_dots(self, p: QPainter, brect: QRectF, splits: tuple[float, float, float], colors: tuple[QColor, QColor, QColor, QColor]) -> None:
        u, s, iw = splits
        c_usr, c_sys, c_iow, c_track = colors
        dr = max(1.3, min(2.3, brect.height() * 0.42))
        dots = max(5, int(brect.width() // (dr * 2.0 + 1.8)))
        step = (brect.width() - dr * 2.0) / max(1, dots - 1)
        u_n, s_n, iw_n = int(round((u / 100.0) * dots)), int(round((s / 100.0) * dots)), int(round((iw / 100.0) * dots))
        p.setPen(Qt.PenStyle.NoPen)
        for ti in range(dots):
            cx = brect.left() + dr + ti * step
            p.setBrush(c_usr if ti < u_n else (c_sys if ti < u_n + s_n else (c_iow if ti < u_n + s_n + iw_n else c_track)))
            p.drawEllipse(QPointF(cx, brect.center().y()), dr, dr)

    def _draw_htop_stacked(self, p: QPainter, brect: QRectF, splits: tuple[float, float, float], colors: tuple[QColor, QColor, QColor, QColor], bar_rad: float) -> None:
        u, s, iw = splits
        c_usr, c_sys, c_iow, c_track = colors
        bx, by, bw, bh = brect.left(), brect.top(), brect.width(), brect.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c_track)
        p.drawRoundedRect(brect, bar_rad, bar_rad)
        uw, sw, iww = bw * (u / 100.0), bw * (s / 100.0), bw * (iw / 100.0)
        if uw > 0.6:
            p.setBrush(c_usr)
            p.drawRoundedRect(QRectF(bx, by, uw, bh), bar_rad, bar_rad)
        if sw > 0.6:
            p.setBrush(c_sys)
            p.drawRoundedRect(QRectF(bx + uw, by, min(bw - uw, sw), bh), bar_rad, bar_rad)
        if iww > 0.6:
            p.setBrush(c_iow)
            p.drawRoundedRect(QRectF(bx + uw + sw, by, min(bw - uw - sw, iww), bh), bar_rad, bar_rad)

    def _draw_htop_cell(
        self,
        p: QPainter,
        i: int,
        n: int,
        cols: int,
        rc: QRectF,
        splits: tuple[float, float, float],
        idx_w: float,
        pct_w: float,
        bar_mode: tuple[bool, bool, float],
        colors: tuple[QColor, QColor, QColor, QColor],
        tick_pens: tuple[QPen, QPen, QPen, QPen],
        fonts: tuple[QFont, QFont, QFont, QFont],
    ) -> None:
        pal = self._palette
        use_ticks, use_dots, bar_rad = bar_mode
        idx_norm, idx_bold, pct_norm, pct_bold = fonts
        tot = min(100.0, sum(splits))
        p.setPen(QColor(pal.accent if tot >= 75.0 else pal.text_muted))
        p.setFont(idx_bold if tot >= 75.0 else idx_norm)
        lbl = f"{i:02d}" if n < 100 else f"{i:03d}"
        p.drawText(QRectF(rc.left(), rc.top(), idx_w, rc.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, lbl)

        bx = rc.left() + idx_w + 2.0
        bw = max(8.0, rc.width() - idx_w - pct_w - (4.0 if pct_w > 0 else 2.0))
        bh = max(4.0, rc.height() - 3.0)
        brect = QRectF(bx, rc.top() + (rc.height() - bh) * 0.5, bw, bh)
        if use_ticks and bw >= 22.0:
            self._draw_htop_ticks(p, brect, splits, tick_pens)
        elif use_dots and bw >= 20.0:
            self._draw_htop_dots(p, brect, splits, colors)
        else:
            self._draw_htop_stacked(p, brect, splits, colors, bar_rad)

        if pct_w <= 0:
            return
        p.setPen(QColor(pal.hot if tot >= 90 else (pal.warn if tot >= 72 else pal.text_secondary)))
        p.setFont(pct_bold if tot >= 72 else pct_norm)
        ptxt = f"{tot:3.0f}%" if cols <= 2 else f"{tot:2.0f}"
        p.drawText(QRectF(rc.right() - pct_w, rc.top(), pct_w, rc.height()), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, ptxt)

    @staticmethod
    def _htop_grid_metrics(n: int, cols: int, rows: int, inner: QRectF, bs: str) -> tuple[float, float, float, float, float, tuple[bool, bool, float]]:
        col_gap = 7.0 if cols <= 2 else (6.0 if cols == 4 else 3.0)
        group_breaks = max(0, (rows - 1) // 8) if n >= 64 else 0
        cell_w = (inner.width() - col_gap * (cols - 1)) / cols
        cell_h = max(7.0, (inner.height() - 2.0 * max(0, rows - 1) - group_breaks * 3.0) / rows)
        idx_w = 17.0 if cols <= 2 else (14.0 if cols == 4 else (16.0 if n >= 100 else 12.0))
        pct_w = 26.0 if cols <= 2 else (20.0 if cols == 4 else 0.0)
        bar_rad = (cell_h * 0.35) if bs in ("lcars_pills", "smooth_glow", "led_pills") else 0.0
        bar_mode = (bs in ("blocks", "pipboy_ticks", "nerv_slant"), bs == "dot_circles", bar_rad)
        return col_gap, cell_w, cell_h, idx_w, pct_w, bar_mode

    def _paint_htop_bars(self, p: QPainter, inner: QRectF, n: int, cols: int, rows: int) -> None:
        pal, light = self._palette, is_light_palette(self._palette)
        col_gap, cell_w, cell_h, idx_w, pct_w, bar_mode = self._htop_grid_metrics(n, cols, rows, inner, self._design.bar_style)
        c_track = QColor(pal.border_subtle)
        c_track.setAlpha(75 if not light else 115)
        colors = (QColor(pal.text_primary if light else pal.accent), QColor(pal.hot), QColor(pal.accent2 if light else pal.warn), c_track)
        tick_pens = (QPen(colors[0], 1.8), QPen(colors[1], 1.8), QPen(colors[2], 1.8), QPen(colors[3], 1.0))
        idx_sz = 7 if cols <= 4 else 6
        fonts = (mono_font(idx_sz, bold=False), mono_font(idx_sz, bold=True), mono_font(7, bold=False), mono_font(7, bold=True))

        for i, splits in enumerate(self._display):
            col_i, row_i = (i // rows, i % rows) if (i // rows) < cols else (i % cols, i // cols)
            x = inner.left() + col_i * (cell_w + col_gap)
            y = inner.top() + row_i * (cell_h + 2.0) + ((row_i // 8) * 3.0 if n >= 64 else 0.0)
            rc = QRectF(x, y, cell_w, cell_h)
            self._cell_rects.append(rc)
            self._draw_htop_cell(p, i, n, cols, rc, splits, idx_w, pct_w, bar_mode, colors, tick_pens, fonts)

    @staticmethod
    def _heatmap_fill(tot: float, sys_pct: float, c_idle: QColor, c_low: QColor, c_mid: QColor, c_hot: QColor) -> QColor:
        if tot < 2.0:
            return c_idle
        frac = tot / 100.0
        if sys_pct >= 20.0 or frac >= 0.88:
            return _lerp_color(c_mid, c_hot, min(1.0, max((frac - 0.65) / 0.35, sys_pct / 40.0)))
        if frac >= 0.45:
            return _lerp_color(c_low, c_mid, (frac - 0.45) / 0.45)
        return _lerp_color(c_idle, c_low, 0.25 + frac * 1.65)

    def _draw_heatmap_tile(
        self,
        p: QPainter,
        i: int,
        rc: QRectF,
        splits: tuple[float, float, float],
        use_dots: bool,
        trad: float,
        palette_cols: tuple[QColor, QColor, QColor, QColor, QColor],
        light: bool,
    ) -> None:
        _, s, iw = splits
        c_idle, c_low, c_mid, c_hot, c_iow = palette_cols
        tot = min(100.0, sum(splits))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._heatmap_fill(tot, s, c_idle, c_low, c_mid, c_hot))
        if use_dots:
            r_dot = max(2.0, min(rc.width(), rc.height()) * 0.44)
            p.drawEllipse(rc.center(), r_dot, r_dot)
            return
        p.drawRoundedRect(rc, trad, trad)
        if rc.width() >= 12.0 and rc.height() >= 10.0:
            if s >= 12.0:
                p.setBrush(c_hot)
                p.drawRect(QRectF(rc.right() - 3.0, rc.top() + 1.0, 2.2, 2.2))
            if iw >= 8.0:
                p.setBrush(c_iow)
                p.drawRect(QRectF(rc.right() - 3.0, rc.bottom() - 3.2, 2.2, 2.2))
        if rc.width() >= 26.0 and rc.height() >= 14.0:
            pal = self._palette
            ink = pal.bg_ink if (tot >= 48.0 and not light) else (pal.bg_shell if (tot >= 52.0 and light) else pal.text_primary)
            p.setPen(QColor(ink))
            p.setFont(mono_font(7 if rc.width() >= 44.0 else 6, bold=True))
            p.drawText(rc, Qt.AlignmentFlag.AlignCenter, f"C{i:02d} {tot:2.0f}%" if rc.width() >= 56.0 else f"{tot:2.0f}%")

    def _paint_heatmap(self, p: QPainter, inner: QRectF, n: int, cols: int, rows: int) -> None:
        pal, light = self._palette, is_light_palette(self._palette)
        use_dots = self._design.bar_style == "dot_circles"
        mid_col_gap = 4.0 if (cols >= 16 and n >= 64) else 0.0
        group_row_gaps = max(0, (rows - 1) // 4) * 3.0 if n >= 64 else 0.0
        tile_w = (inner.width() - 2.0 * (cols - 1) - mid_col_gap) / cols
        tile_h = max(7.0, (inner.height() - 2.0 * max(0, rows - 1) - group_row_gaps) / rows)
        trad = min(3.0, float(self._design.button_radius) * 0.45)

        c_idle = QColor(pal.bg_card if light else pal.border_subtle)
        c_idle.setAlpha(175 if light else 62)
        palette_cols = (c_idle, QColor(pal.text_primary if light else pal.accent), QColor(pal.accent if light else pal.accent2), QColor(pal.hot), QColor(pal.warn))

        for i, splits in enumerate(self._display):
            row_i, col_i = i // cols, i % cols
            gx = mid_col_gap if (mid_col_gap > 0 and col_i >= cols // 2) else 0.0
            gy = (row_i // 4) * 3.0 if n >= 64 else 0.0
            rc = QRectF(inner.left() + col_i * (tile_w + 2.0) + gx, inner.top() + row_i * (tile_h + 2.0) + gy, tile_w, tile_h)
            self._cell_rects.append(rc)
            self._draw_heatmap_tile(p, i, rc, splits, use_dots, trad, palette_cols, light)
