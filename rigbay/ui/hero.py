"""Design-specific hero widgets: HeartbeatOscilloscope, AnalogTachDial, draw_dot_matrix_text, DesignHeroBanner."""

from __future__ import annotations

from collections.abc import Callable
import math

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..config import AlertThresholds
from ..theme import ThemePalette, UIDesignSpec
from .widget_utils import _damp, mono_font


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
            y = mid_y - wave * amp * (0.35 + 0.65 * math.sin(t * math.pi))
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

    def _paint_ticks_and_arc(self, p: QPainter, cx: float, cy: float, face_r: float, arc_r: float, active_c: QColor) -> None:
        for i in range(21):
            frac = i / 20.0
            rad = math.radians(210.0 - 240.0 * frac)
            major = i % 5 == 0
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

        arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
        track_c = QColor(self._palette.border_subtle)
        track_c.setAlpha(95)
        p.setPen(QPen(track_c, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_rect, 210 * 16, -240 * 16)

        span_deg = -240.0 * (self._display_pct / 100.0)
        if abs(span_deg) > 0.5:
            p.setPen(QPen(active_c, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(arc_rect, 210 * 16, int(span_deg * 16))

        n_rad = math.radians(210.0 - 240.0 * (self._display_pct / 100.0))
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(
            QPointF(cx + (arc_r - 6.5) * math.cos(n_rad), cy - (arc_r - 6.5) * math.sin(n_rad)),
            QPointF(cx + (arc_r + 1.8) * math.cos(n_rad), cy - (arc_r + 1.8) * math.sin(n_rad)),
        )

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        sz = float(min(self.width(), self.height()))
        cx, cy = self.width() * 0.5, self.height() * 0.5 + 1.0
        face_r, arc_r = sz * 0.46, sz * 0.365
        active_c = QColor(self._color or self._palette.accent)

        face = QColor(self._palette.bg_track)
        face.setAlpha(150)
        p.setPen(QPen(QColor(self._palette.border_subtle), 0.9))
        p.setBrush(face)
        p.drawEllipse(QPointF(cx, cy), face_r, face_r)
        self._paint_ticks_and_arc(p, cx, cy, face_r, arc_r, active_c)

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


def _draw_dot_glyph(
    p: QPainter,
    glyph: tuple[str, ...],
    ox: float,
    oy: float,
    base_col: int,
    pitch: float,
    radius: float,
    lit_color: QColor,
    dim_color: QColor,
) -> None:
    for row_i, row_str in enumerate(glyph):
        for col_i, bit in enumerate(row_str):
            p.setBrush(lit_color if bit == "1" else dim_color)
            p.drawEllipse(QPointF(ox + (base_col + col_i) * pitch, oy + row_i * pitch), radius, radius)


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
    total_cols = len(s) * 3 + max(0, len(s) - 1)
    ox = rect.center().x() - ((total_cols - 1) * pitch) * 0.5
    oy = rect.center().y() - (4 * pitch) * 0.5
    p.setPen(Qt.PenStyle.NoPen)
    for ci, ch in enumerate(s):
        _draw_dot_glyph(p, _DOT_FONT_3X5.get(ch, _DOT_FONT_3X5["-"]), ox, oy, ci * 4, pitch, radius, lit_color, dim_color)


_HERO_HEIGHTS: dict[str, int] = {
    "analog_cluster": 88,
    "dot_hero": 54,
    "eink_masthead": 44,
    "lcars_elbow": 34,
    "cyber_pulse": 32,
    "magi_banner": 30,
    "pipboy_banner": 24,
    "corp_banner": 20,
}


def _paint_hero_corp(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    pal = hero._palette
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


def _paint_hero_pipboy(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    pal = hero._palette
    mid_y = r.center().y()
    p.setPen(QPen(QColor(pal.accent), 1.5))
    p.drawLine(QPointF(r.left() + 2, r.bottom()), QPointF(r.left() + 2, mid_y))
    p.drawLine(QPointF(r.left() + 2, mid_y), QPointF(r.left() + 24, mid_y))
    p.drawLine(QPointF(r.right() - 2, r.bottom()), QPointF(r.right() - 2, mid_y))
    p.drawLine(QPointF(r.right() - 2, mid_y), QPointF(r.right() - 24, mid_y))
    p.setFont(mono_font(8, bold=True))
    p.setPen(QColor(pal.accent))
    p.drawText(r, Qt.AlignmentFlag.AlignCenter, f"╡ {pal.corp_banner} · {pal.unit_code} ╞")


def _paint_hero_magi(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    pal = hero._palette
    bg = QColor(pal.bg_card)
    bg.setAlpha(125)
    ch = 7.0
    poly = QPolygonF([
        QPointF(r.left() + ch, r.top()),
        QPointF(r.right() - ch, r.top()),
        QPointF(r.right(), r.top() + ch),
        QPointF(r.right(), r.bottom() - ch),
        QPointF(r.right() - ch, r.bottom()),
        QPointF(r.left() + ch, r.bottom()),
        QPointF(r.left(), r.bottom() - ch),
        QPointF(r.left(), r.top() + ch),
    ])
    p.setPen(QPen(QColor(pal.accent), 1.2))
    p.setBrush(bg)
    p.drawPolygon(poly)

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
    _paint_magi_nodes(hero, p, r)


def _paint_magi_nodes(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    pal = hero._palette
    thr = hero._thresholds
    pwr_hot = hero._pwr_lim > 0 and (hero._pwr_w / hero._pwr_lim) > 0.85
    vram_hot = hero._vram_tot > 0 and (hero._vram_used / hero._vram_tot) * 100.0 >= thr.vram_pct
    cpu_hot = hero._cpu_pct > 82.0 or (hero._cpu_temp is not None and hero._cpu_temp >= thr.cpu_temp_c)
    nodes = [
        ("MELCHIOR·1", pal.hot if pwr_hot else pal.accent2),
        ("BALTHASAR·2", pal.hot if vram_hot else pal.accent),
        ("CASPER·3", pal.hot if cpu_hot else pal.accent2),
    ]
    nw = (r.width() - 64.0) / 3.0
    for idx, (label, col_hex) in enumerate(nodes):
        nr = QRectF(r.left() + 26.0 + idx * (nw + 6.0), r.top() + 4.0, nw, r.height() - 8.0)
        nc = QColor(col_hex)
        fill = QColor(nc)
        fill.setAlpha(int(36 + 24 * hero._pulse) if idx == 1 else 42)
        npoly = QPolygonF([
            QPointF(nr.left() + 4.0, nr.top()),
            QPointF(nr.right(), nr.top()),
            QPointF(nr.right() - 4.0, nr.bottom()),
            QPointF(nr.left(), nr.bottom()),
        ])
        p.setPen(QPen(nc, 1.0))
        p.setBrush(fill)
        p.drawPolygon(npoly)
        p.setPen(nc)
        p.setFont(mono_font(7, bold=True))
        p.drawText(nr, Qt.AlignmentFlag.AlignCenter, label)


def _dot_hero_gpu_cols(hero: "DesignHeroBanner") -> list[tuple[str, str, str, bool]]:
    thr = hero._thresholds
    vram_hot = hero._vram_tot > 0 and (hero._vram_used / hero._vram_tot) * 100.0 >= thr.vram_pct
    cpu_hot = hero._cpu_pct > 85.0 or (hero._cpu_temp is not None and hero._cpu_temp >= thr.cpu_temp_c)
    pwr_s = f"{hero._pwr_w:.0f}W" if hero._pwr_lim > 0 else "--"
    pwr_sub = f"/{hero._pwr_lim:.0f}W" if hero._pwr_lim > 0 else "IDLE"
    vram_s = f"{hero._vram_used:.0f}G" if hero._vram_tot > 0 else "--"
    vram_sub = f"/{hero._vram_tot:.0f}G" if hero._vram_tot > 0 else "N/A"
    cpu_sub = f"{hero._cpu_temp:.0f}°C" if hero._cpu_temp is not None else "NOMINAL"
    return [
        ("RIG PWR", pwr_s, pwr_sub, False),
        ("VRAM POOL", vram_s, vram_sub, vram_hot),
        ("CPU LOAD", f"{hero._cpu_pct:.0f}%", cpu_sub, cpu_hot),
    ]


def _dot_hero_ram_cols(hero: "DesignHeroBanner") -> list[tuple[str, str, str, bool]]:
    thr = hero._thresholds
    ram_free = max(0.0, hero._ram_tot - hero._ram_used)
    ram_hot = hero._ram_tot > 0 and (hero._ram_used / hero._ram_tot) * 100.0 >= thr.vram_pct
    cpu_hot = hero._cpu_pct > 85.0 or (hero._cpu_temp is not None and hero._cpu_temp >= thr.cpu_temp_c)
    used_s = f"{hero._ram_used:.0f}G" if hero._ram_tot > 0 else "--"
    used_sub = f"/{hero._ram_tot:.0f}G" if hero._ram_tot > 0 else "N/A"
    free_s = f"{ram_free:.0f}G" if hero._ram_tot > 0 else "--"
    cpu_sub = f"{hero._cpu_temp:.0f}°C" if hero._cpu_temp is not None else "NOMINAL"
    return [
        ("RAM USED", used_s, used_sub, ram_hot),
        ("RAM FREE", free_s, "AVAIL", hero._ram_tot > 0 and ram_free < thr.ram_avail_gib),
        ("CPU LOAD", f"{hero._cpu_pct:.0f}%", cpu_sub, cpu_hot),
    ]


def _dot_hero_columns(hero: "DesignHeroBanner") -> list[tuple[str, str, str, bool]]:
    if hero._vram_tot > 0 or hero._pwr_lim > 0:
        return _dot_hero_gpu_cols(hero)
    return _dot_hero_ram_cols(hero)


def _paint_hero_dot(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    pal = hero._palette
    bg = QColor(pal.bg_card)
    bg.setAlpha(84)
    rim = QColor(pal.border_subtle)
    rim.setAlpha(180)
    p.setPen(QPen(rim, 1.0))
    p.setBrush(bg)
    p.drawRoundedRect(r, 12.0, 12.0)

    red = QColor(pal.accent2)
    glow = QColor(red)
    glow.setAlpha(int(65 + 75 * hero._pulse))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(glow)
    p.drawEllipse(QPointF(r.right() - 10.0, r.top() + 9.0), 5.0, 5.0)
    p.setBrush(red)
    p.drawEllipse(QPointF(r.right() - 10.0, r.top() + 9.0), 2.3, 2.3)

    cols = _dot_hero_columns(hero)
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
        draw_dot_matrix_text(p, big_txt, QRectF(cx + 4.0, r.top() + 15.0, col_w - 8.0, 22.0), QColor(pal.hot if is_hot else pal.text_primary), dim_dot, pitch=3.1, radius=1.1)
        p.setPen(QColor(pal.accent2 if is_hot else pal.text_secondary))
        p.setFont(mono_font(7, bold=True))
        p.drawText(QRectF(cx, r.bottom() - 13.0, col_w, 11.0), Qt.AlignmentFlag.AlignCenter, sub_txt)


def _paint_hero_lcars(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    pal = hero._palette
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
    p.setBrush(QColor(pal.accent))
    p.drawPath(elbow)
    p.setPen(ink)
    p.setFont(mono_font(7, bold=True))
    p.drawText(QRectF(r.left() + 8.0, r.top(), 92.0, 14.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{hero._design.short_tag} 476")

    bar_x = r.left() + 108.0
    mid_w = max(40.0, r.right() - 12.0 - bar_x - 76.0)
    p.setBrush(QColor(pal.accent2))
    p.drawRect(QRectF(bar_x, r.top(), mid_w, 14.0))
    p.setPen(ink)
    p.drawText(QRectF(bar_x + 6.0, r.top(), mid_w - 8.0, 14.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, pal.corp_banner)

    cap_x = bar_x + mid_w + 4.0
    cap_w = max(24.0, r.right() - cap_x)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(pal.ok))
    p.drawRoundedRect(QRectF(cap_x, r.top(), cap_w, 14.0), 7.0, 7.0)
    p.setPen(ink)
    p.drawText(QRectF(cap_x, r.top(), cap_w, 14.0), Qt.AlignmentFlag.AlignCenter, pal.unit_code[:9])

    pwr_s, vram_s = _hero_summary_strings(hero, compact=True)
    p.setPen(QColor(pal.accent))
    p.setFont(mono_font(8, bold=True))
    p.drawText(
        QRectF(r.left() + 52.0, r.top() + 16.0, r.width() - 56.0, r.height() - 16.0),
        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        f"{pwr_s}  ·  {vram_s}  ·  CORE {hero._cpu_pct:.0f}%",
    )


def _hero_summary_strings(hero: "DesignHeroBanner", compact: bool = False) -> tuple[str, str]:
    has_gpu = hero._vram_tot > 0 or hero._pwr_lim > 0
    if has_gpu:
        if compact:
            pwr_s = f"PWR {hero._pwr_w:.0f}W" if hero._pwr_lim > 0 else "PWR STBY"
            vram_s = f"VRAM {hero._vram_used:.0f}/{hero._vram_tot:.0f}G" if hero._vram_tot > 0 else "VRAM N/A"
        else:
            pwr_s = f"PWR {hero._pwr_w:.0f}/{hero._pwr_lim:.0f}W" if hero._pwr_lim > 0 else "PWR —"
            vram_s = f"VRAM {hero._vram_used:.1f}/{hero._vram_tot:.0f}G" if hero._vram_tot > 0 else "VRAM —"
        return pwr_s, vram_s
    ram_free = max(0.0, hero._ram_tot - hero._ram_used)
    if compact:
        pwr_s = f"RAM {hero._ram_used:.0f}/{hero._ram_tot:.0f}G" if hero._ram_tot > 0 else "RAM —"
        vram_s = f"AVAIL {ram_free:.0f}G" if hero._ram_tot > 0 else "SYS"
    else:
        pwr_s = f"RAM {hero._ram_used:.1f}/{hero._ram_tot:.0f}G" if hero._ram_tot > 0 else "RAM —"
        vram_s = f"AVAIL {ram_free:.1f}G" if hero._ram_tot > 0 else "SYS"
    return pwr_s, vram_s


def _paint_hero_eink(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    pal = hero._palette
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
    p.drawText(QRectF(r.left(), r.top() + 3.0, r.width() - 6.0, 16.0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{hero._design.short_tag} · {pal.unit_code}")

    p.setPen(QPen(QColor(pal.border_subtle), 0.8))
    p.drawLine(QPointF(r.left() + 6.0, r.top() + 21.0), QPointF(r.right() - 6.0, r.top() + 21.0))
    pwr_s, vram_s = _hero_summary_strings(hero, compact=False)
    cpu_s = f"CPU {hero._cpu_pct:.0f}% · {hero._cpu_temp:.0f}°C" if hero._cpu_temp else f"CPU {hero._cpu_pct:.0f}%"
    p.setPen(QColor(pal.text_primary))
    p.setFont(mono_font(8, bold=True))
    p.drawText(QRectF(r.left() + 6.0, r.top() + 22.0, r.width() - 12.0, r.height() - 25.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{pwr_s}   |   {vram_s}   |   {cpu_s}")


def _paint_hero_analog(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    bg = QColor(hero._palette.bg_card)
    bg.setAlpha(68)
    p.setPen(QPen(QColor(hero._palette.border_subtle), 1.0))
    p.setBrush(bg)
    p.drawRoundedRect(r, 8.0, 8.0)


def _paint_hero_cyber(hero: "DesignHeroBanner", p: QPainter, r: QRectF) -> None:
    bg = QColor(hero._palette.bg_card)
    bg.setAlpha(68)
    rim = QColor(hero._palette.accent)
    rim.setAlpha(115)
    p.setPen(QPen(rim, 1.0))
    p.setBrush(bg)
    p.drawRoundedRect(r, 9.0, 9.0)


_HERO_PAINTERS: dict[str, Callable[["DesignHeroBanner", QPainter, QRectF], None]] = {
    "corp_banner": _paint_hero_corp,
    "pipboy_banner": _paint_hero_pipboy,
    "magi_banner": _paint_hero_magi,
    "dot_hero": _paint_hero_dot,
    "lcars_elbow": _paint_hero_lcars,
    "eink_masthead": _paint_hero_eink,
    "analog_cluster": _paint_hero_analog,
    "cyber_pulse": _paint_hero_cyber,
}


class DesignHeroBanner(QWidget):
    """Top hero architectural element transforming per UI Design via dispatch tables."""

    def __init__(
        self,
        palette: ThemePalette,
        design: UIDesignSpec,
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._design = design
        self._thresholds = thresholds or AlertThresholds()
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

        self._braun_box = self._build_braun_box(palette)
        self._lay.addWidget(self._braun_box)
        self._cyber_box = self._build_cyber_box(palette)
        self._lay.addWidget(self._cyber_box)
        self.apply_design_and_theme(design, palette)

    def _build_braun_box(self, palette: ThemePalette) -> QWidget:
        box = QWidget()
        box.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        bl = QHBoxLayout(box)
        bl.setContentsMargins(6, 5, 6, 5)
        bl.setSpacing(6)
        self._d_pwr = AnalogTachDial(palette, "RIG PWR", 76)
        self._d_vram = AnalogTachDial(palette, "VRAM POOL", 76)
        self._d_cpu = AnalogTachDial(palette, "CPU LOAD", 76)
        for d in (self._d_pwr, self._d_vram, self._d_cpu):
            bl.addWidget(d, 1, Qt.AlignmentFlag.AlignCenter)
        return box

    def _build_cyber_box(self, palette: ThemePalette) -> QWidget:
        box = QWidget()
        box.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        cl = QHBoxLayout(box)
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
        return box

    def set_thresholds(self, thresholds: AlertThresholds | None) -> None:
        self._thresholds = thresholds or AlertThresholds()
        self.update()

    def _update_gpu_dials(self, pwr_pct: float, animate: bool) -> None:
        pal, thr = self._palette, self._thresholds
        vram_pct = (self._vram_used / self._vram_tot * 100.0) if self._vram_tot > 0 else 0.0
        vram_free = max(0.0, self._vram_tot - self._vram_used)
        self._d_pwr._label, self._d_vram._label = "RIG PWR", "VRAM POOL"
        self._d_pwr.set_reading(
            pwr_pct,
            f"{self._pwr_w:.0f}W" if self._pwr_lim > 0 else "—",
            pal.hot if pwr_pct >= 88 else pal.accent,
            sub_text=f"/{self._pwr_lim:.0f}W" if self._pwr_lim > 0 else "",
            animate=animate,
        )
        self._d_vram.set_reading(
            vram_pct,
            f"{self._vram_used:.1f}G" if self._vram_tot > 0 else "—",
            pal.hot if vram_pct >= thr.vram_pct else pal.accent2,
            sub_text=f"{vram_free:.0f}G FREE" if self._vram_tot > 0 else "",
            animate=animate,
        )
        self._cyber_pwr.setText(f"PWR {self._pwr_w:.0f}W" if self._pwr_lim > 0 else "PWR —")
        self._cyber_vram.setText(f"VRAM {self._vram_used:.1f}/{self._vram_tot:.0f}G" if self._vram_tot > 0 else "VRAM —")

    def _update_ram_dials(self, ram_pct: float, animate: bool) -> None:
        pal, thr = self._palette, self._thresholds
        ram_free = max(0.0, self._ram_tot - self._ram_used)
        self._d_pwr._label, self._d_vram._label = "RAM USED", "RAM FREE"
        self._d_pwr.set_reading(
            ram_pct,
            f"{self._ram_used:.1f}G" if self._ram_tot > 0 else "—",
            pal.hot if ram_pct >= thr.vram_pct else pal.accent,
            sub_text=f"/{self._ram_tot:.0f}G" if self._ram_tot > 0 else "",
            animate=animate,
        )
        self._d_vram.set_reading(
            max(0.0, 100.0 - ram_pct),
            f"{ram_free:.1f}G" if self._ram_tot > 0 else "—",
            pal.warn if ram_free < thr.ram_avail_gib else pal.accent2,
            sub_text="AVAIL",
            animate=animate,
        )
        self._cyber_pwr.setText(f"RAM {self._ram_used:.1f}/{self._ram_tot:.0f}G" if self._ram_tot > 0 else "RAM —")
        self._cyber_vram.setText(f"FREE {ram_free:.1f}G" if self._ram_tot > 0 else "FREE —")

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
        self._pwr_w, self._pwr_lim = pwr_w, pwr_lim
        self._vram_used, self._vram_tot = vram_used, vram_tot
        self._ram_used, self._ram_tot = ram_used_gib, ram_tot_gib
        self._cpu_pct, self._cpu_temp = cpu_pct, cpu_temp

        pal, thr = self._palette, self._thresholds
        has_gpu = vram_tot > 0 or pwr_lim > 0
        pwr_pct = (pwr_w / pwr_lim * 100.0) if pwr_lim > 0 else 0.0
        ram_pct = (ram_used_gib / ram_tot_gib * 100.0) if ram_tot_gib > 0 else 0.0
        if has_gpu:
            self._update_gpu_dials(pwr_pct, animate)
        else:
            self._update_ram_dials(ram_pct, animate)

        cpu_hot = cpu_pct >= 88 or (cpu_temp is not None and cpu_temp >= thr.cpu_temp_c)
        self._d_cpu.set_reading(cpu_pct, f"{cpu_pct:.0f}%", pal.hot if cpu_hot else pal.accent, sub_text=f"{cpu_temp:.0f}°C" if cpu_temp is not None else "", animate=animate)
        self._heartbeat.set_activity(max(0.15, min(1.0, max(pwr_pct if has_gpu else ram_pct, cpu_pct) / 100.0)))
        self._cyber_cpu.setText(f"CPU {cpu_pct:.0f}% · {cpu_temp:.0f}°C" if cpu_temp else f"CPU {cpu_pct:.0f}%")
        if self._design.top_widget in ("magi_banner", "dot_hero", "lcars_elbow", "eink_masthead"):
            self.update()

    def step_animation(self, dt: float, elapsed: float) -> bool:
        self._pulse = 0.5 + 0.5 * math.sin(elapsed * 3.6)
        tw = self._design.top_widget
        if tw == "analog_cluster":
            d = self._d_pwr.step_animation(dt, elapsed)
            d |= self._d_vram.step_animation(dt, elapsed)
            d |= self._d_cpu.step_animation(dt, elapsed)
            return d
        if tw == "cyber_pulse":
            return self._heartbeat.step_animation(dt, elapsed)
        if tw in ("magi_banner", "dot_hero", "lcars_elbow") and (elapsed - self._last_hero_pulse_ts) >= 0.16:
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
        self.setFixedHeight(_HERO_HEIGHTS.get(tw, 20))
        self.setToolTip(f"{design.brand_glyph} {design.short_tag} · {design.name}")
        for d in (self._d_pwr, self._d_vram, self._d_cpu):
            d.apply_theme(palette)
        self._heartbeat.apply_theme(palette)
        self._cyber_pwr.setStyleSheet(f"color: {palette.accent}; background: transparent;")
        self._cyber_vram.setStyleSheet(f"color: {palette.accent2}; background: transparent;")
        self._cyber_cpu.setStyleSheet(f"color: {palette.text_primary}; background: transparent;")
        self.updateGeometry()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter_fn = _HERO_PAINTERS.get(self._design.top_widget)
        if painter_fn is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter_fn(self, p, r)
