"""Cached shell chassis painter, procedural backdrops, bezels, and CRT boot overlay for Rigbay."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import QWidget

from ..theme import ThemePalette, UIDesignSpec, is_light_palette
from .widget_utils import schedule_once

_LOG = logging.getLogger(__name__)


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
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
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

        veil_alpha = max(0.0, 1.0 - t * 1.15)
        if veil_alpha > 0.01:
            veil = QColor(pal.bg_shell)
            veil.setAlphaF(min(0.92, veil_alpha))
            p.fillRect(r, veil)

        beam_h = max(2.0, r.height() * min(1.0, (t / 0.55) ** 1.6))
        beam_w = r.width() * min(1.0, t / 0.25) if t < 0.25 else r.width()
        cx, cy = r.center().x(), r.center().y()
        glow_alpha = max(0.0, 1.0 - abs(t - 0.30) / 0.70)

        acc = QColor(pal.accent)
        acc.setAlphaF(min(0.65, glow_alpha * 0.55))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(acc)
        p.drawRect(QRectF(cx - beam_w * 0.5, cy - beam_h * 0.5, beam_w, beam_h))

        line_a = max(0.0, 1.0 - t * 1.55)
        if line_a > 0.02:
            c_line = QColor(255, 255, 255)
            c_line.setAlphaF(line_a)
            p.fillRect(QRectF(cx - beam_w * 0.5, cy - 1.5, beam_w, 3.0), c_line)


# ---------------- Procedural Backdrops ----------------


def _paint_backdrop_blueprint(p: QPainter, r: QRectF, pal: ThemePalette) -> None:
    light = is_light_palette(pal)
    c1 = QColor(pal.accent)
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


def _paint_backdrop_hexmesh(p: QPainter, r: QRectF, pal: ThemePalette) -> None:
    light = is_light_palette(pal)
    line = QColor(pal.accent)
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


def _paint_backdrop_starfield(p: QPainter, r: QRectF, pal: ThemePalette) -> None:
    light = is_light_palette(pal)
    rad_max = max(r.width(), r.height())
    for pos, col_hex, rad_f, alpha_d, alpha_l in (
        (QPointF(r.left() + r.width() * 0.22, r.top() + r.height() * 0.20), pal.accent, 0.55, 20, 14),
        (QPointF(r.right() - r.width() * 0.18, r.bottom() - r.height() * 0.25), pal.accent2, 0.50, 18, 12),
    ):
        grad = QRadialGradient(pos, rad_max * rad_f)
        nc = QColor(col_hex)
        nc.setAlpha(alpha_d if not light else alpha_l)
        grad.setColorAt(0.0, nc)
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(r, grad)

    p.setPen(Qt.PenStyle.NoPen)
    star = QColor(pal.text_primary)
    w_i, h_i = max(1, int(r.width())), max(1, int(r.height()))
    for i in range(64):
        sx = r.left() + ((i * 197 + 43) % w_i)
        sy = r.top() + ((i * 313 + 71) % h_i)
        star.setAlpha(28 + (i % 4) * 14)
        p.setBrush(star)
        rad_s = 0.7 if (i % 5) else 1.15
        p.drawEllipse(QPointF(sx, sy), rad_s, rad_s)


def _paint_backdrop_topo(p: QPainter, r: QRectF, pal: ThemePalette) -> None:
    ring = QColor(pal.accent)
    ring.setAlpha(18 if not is_light_palette(pal) else 26)
    p.setPen(QPen(ring, 0.9))
    p.setBrush(Qt.BrushStyle.NoBrush)
    cx1, cy1 = r.left() + r.width() * 0.18, r.top() + r.height() * 0.28
    cx2, cy2 = r.right() - r.width() * 0.14, r.bottom() - r.height() * 0.22
    for k in range(1, 9):
        rad_k = k * 34.0
        p.drawEllipse(QPointF(cx1, cy1), rad_k * 1.15, rad_k * 0.78)
        p.drawEllipse(QPointF(cx2, cy2), rad_k * 0.95, rad_k * 1.12)


_BACKDROP_PAINTERS: dict[str, Callable[[QPainter, QRectF, ThemePalette], None]] = {
    "blueprint": _paint_backdrop_blueprint,
    "hexmesh": _paint_backdrop_hexmesh,
    "starfield": _paint_backdrop_starfield,
    "topo": _paint_backdrop_topo,
}


def paint_procedural_backdrop(p: QPainter, r: QRectF, preset: str, pal: ThemePalette) -> None:
    fn = _BACKDROP_PAINTERS.get(preset)
    if fn is not None:
        fn(p, r, pal)


# ---------------- Custom Background Image Loader & Painter ----------------


def load_bg_image(
    path: str,
    loaded_path: str,
    loaded_mtime: float,
    loaded_img: QImage | None,
) -> tuple[QImage | None, str, float]:
    """Load and cache custom background image on disk, invalidating when mtime changes."""
    clean = path.strip()
    if not clean:
        return None, "", 0.0
    try:
        st = os.stat(clean)
    except OSError as exc:
        _LOG.debug("Background image stat failed for %s: %s", clean, exc)
        return None, "", 0.0
    if st.st_size <= 0 or st.st_size > 32 * 1024 * 1024:
        return None, "", 0.0
    mtime = float(st.st_mtime)
    if loaded_img is not None and loaded_path == clean and loaded_mtime == mtime:
        return loaded_img, loaded_path, loaded_mtime
    img = QImage(clean)
    if img.isNull():
        return None, "", 0.0
    return img.convertToFormat(QImage.Format.Format_ARGB32), clean, mtime


def _scale_bg_image(bg_img: QImage, iw: int, ih: int, mode: str, blur: bool) -> QImage:
    if mode == "fit":
        scaled = bg_img.scaled(iw, ih, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    elif mode == "stretch":
        scaled = bg_img.scaled(iw, ih, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    else:
        scaled = bg_img.scaled(iw, ih, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        ox = max(0, (scaled.width() - iw) // 2)
        oy = max(0, (scaled.height() - ih) // 2)
        scaled = scaled.copy(ox, oy, iw, ih)
    if not (blur and scaled.width() > 36 and scaled.height() > 36):
        return scaled
    small = scaled.scaled(
        max(16, scaled.width() // 6),
        max(16, scaled.height() // 6),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    return small.scaled(
        scaled.width(),
        scaled.height(),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def _paint_bg_image(
    p: QPainter, r: QRectF, bg_img: QImage, pal: ThemePalette, mode: str, blur: bool
) -> None:
    if mode == "tile":
        p.fillRect(r, QBrush(QPixmap.fromImage(bg_img)))
        return
    iw, ih = max(1, int(r.width())), max(1, int(r.height()))
    scaled = _scale_bg_image(bg_img, iw, ih, mode, blur)
    if mode == "fit":
        p.fillRect(r, QColor(pal.bg_shell))
        dx = r.left() + (r.width() - scaled.width()) * 0.5
        dy = r.top() + (r.height() - scaled.height()) * 0.5
        p.drawImage(QPointF(dx, dy), scaled)
        return
    p.drawImage(r, scaled)


# ---------------- Static Shell Layers & Frame Bezels ----------------


def _build_shell_clip(r: QRectF, des: UIDesignSpec, rad: float) -> tuple[QPainterPath, QPolygonF | None]:
    clip = QPainterPath()
    if des.frame_style == "nerv_chamfer":
        ch = 14.0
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
        clip.addPolygon(poly)
        return clip, poly
    if rad > 0:
        clip.addRoundedRect(r, rad, rad)
    else:
        clip.addRect(r)
    return clip, None


def _paint_shell_fill(
    p: QPainter,
    r: QRectF,
    pal: ThemePalette,
    has_bg_img: bool,
    is_solid: bool,
    shell_alpha: float,
    bg_darkness: float,
) -> None:
    bg = QColor(pal.bg_shell)
    light = is_light_palette(pal)
    if has_bg_img:
        bg.setAlphaF(max(0.76, bg_darkness) if light else bg_darkness)
    elif is_solid:
        bg.setAlphaF(1.0)
    else:
        bg.setAlphaF(min(0.96, shell_alpha + 0.14) if light else shell_alpha)
    p.fillRect(r, bg)


def _paint_dot_grid(p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette) -> None:
    if not des.use_dot_grid:
        return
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


def _paint_shell_sheen(p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette) -> None:
    if des.frame_style == "neon_glass":
        atmos = QLinearGradient(r.left(), r.top(), r.right(), r.bottom())
        c_a, c_b = QColor(pal.accent), QColor(pal.accent2)
        c_a.setAlpha(24)
        c_b.setAlpha(18)
        atmos.setColorAt(0.0, c_a)
        atmos.setColorAt(0.5, QColor(0, 0, 0, 0))
        atmos.setColorAt(1.0, c_b)
        p.fillRect(r, atmos)
        return
    sheen = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
    if des.frame_style == "dot_glass":
        sheen.setColorAt(0.0, QColor(255, 255, 255, 12))
        sheen.setColorAt(0.28, QColor(0, 0, 0, 0))
        sheen.setColorAt(1.0, QColor(0, 0, 0, 20))
    elif des.frame_style == "eink_sheet":
        sheen.setColorAt(0.0, QColor(255, 255, 255, 42))
        sheen.setColorAt(0.25, QColor(0, 0, 0, 0))
        sheen.setColorAt(1.0, QColor(0, 0, 0, 10))
    else:
        c_top = QColor(pal.accent)
        c_top.setAlpha(16)
        sheen.setColorAt(0.0, c_top)
        sheen.setColorAt(0.32, QColor(0, 0, 0, 0))
        sheen.setColorAt(1.0, QColor(0, 0, 0, 22))
    p.fillRect(r, sheen)


def _paint_shell_vignette(p: QPainter, r: QRectF, des: UIDesignSpec) -> None:
    if des.frame_style not in ("bulkhead", "pipboy_crt", "nerv_chamfer"):
        return
    vig_r = max(r.width(), r.height()) * 0.68
    vig = QRadialGradient(r.center(), vig_r)
    vig.setColorAt(0.0, QColor(0, 0, 0, 0))
    vig.setColorAt(0.64, QColor(0, 0, 0, 0))
    vig.setColorAt(1.0, QColor(0, 0, 0, 56))
    p.fillRect(r, vig)


def _paint_scanlines(p: QPainter, r: QRectF) -> None:
    stile = QPixmap(1, 3)
    stile.fill(Qt.GlobalColor.transparent)
    sp = QPainter(stile)
    sp.fillRect(0, 1, 1, 1, QColor(0, 0, 0, 24))
    sp.end()
    p.fillRect(r, QBrush(stile))


def _paint_bezel_bulkhead(
    p: QPainter, r: QRectF, _des: UIDesignSpec, pal: ThemePalette, _poly: QPolygonF | None
) -> None:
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


def _paint_bezel_nerv(
    p: QPainter, r: QRectF, _des: UIDesignSpec, pal: ThemePalette, chamfer_poly: QPolygonF | None
) -> None:
    if chamfer_poly is None:
        return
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


def _paint_bezel_pipboy(
    p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette, _poly: QPolygonF | None
) -> None:
    rad = float(des.window_radius)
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
    for bx, by in (
        (r.left() + 9, r.top() + 9),
        (r.right() - 9, r.top() + 9),
        (r.left() + 9, r.bottom() - 9),
        (r.right() - 9, r.bottom() - 9),
    ):
        p.drawEllipse(QPointF(bx, by), 2.5, 2.5)


def _paint_bezel_braun(
    p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette, _poly: QPolygonF | None
) -> None:
    p.setPen(QPen(QColor(pal.border_outer), 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r, float(des.window_radius), float(des.window_radius))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(pal.accent))
    p.drawRoundedRect(QRectF(r.left() + 14.0, r.top() + 1.0, 38.0, 2.5), 1.2, 1.2)


def _paint_bezel_lcars(
    p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette, _poly: QPolygonF | None
) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    seg_cols = (pal.accent, pal.accent2, pal.ok, pal.warn)
    seg_top, seg_bot = r.top() + 50.0, r.bottom() - 28.0
    if seg_bot > seg_top + 20.0:
        seg_h = (seg_bot - seg_top - 9.0) / 4.0
        for idx, sc in enumerate(seg_cols):
            p.setBrush(QColor(sc))
            p.drawRoundedRect(QRectF(r.left() + 1.5, seg_top + idx * (seg_h + 3.0), 5.5, max(8.0, seg_h)), 2.5, 2.5)
    p.setBrush(QColor(pal.accent))
    p.drawRoundedRect(QRectF(r.left() + 2.0, r.bottom() - 5.0, r.width() * 0.42, 4.0), 2.0, 2.0)
    p.setBrush(QColor(pal.accent2))
    p.drawRoundedRect(QRectF(r.left() + r.width() * 0.44, r.bottom() - 5.0, r.width() * 0.24, 4.0), 2.0, 2.0)
    rim_c = QColor(pal.border_outer)
    rim_c.setAlpha(190)
    p.setPen(QPen(rim_c, 1.4))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r, float(des.window_radius), float(des.window_radius))


def _paint_bezel_eink(
    p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette, _poly: QPolygonF | None
) -> None:
    p.setPen(QPen(QColor(pal.border_outer), 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r, float(des.window_radius), float(des.window_radius))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(pal.accent))
    p.drawRect(QRectF(r.left() + 10.0, r.top() + 1.0, 28.0, 3.0))
    p.setPen(QPen(QColor(pal.border_outer), 1.0))
    for cx, cy in (
        (r.left() + 6, r.top() + 6),
        (r.right() - 6, r.top() + 6),
        (r.left() + 6, r.bottom() - 6),
        (r.right() - 6, r.bottom() - 6),
    ):
        p.drawLine(QPointF(cx - 2.5, cy), QPointF(cx + 2.5, cy))
        p.drawLine(QPointF(cx, cy - 2.5), QPointF(cx, cy + 2.5))


def _paint_bezel_dot_glass(
    p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette, _poly: QPolygonF | None
) -> None:
    rim = QColor(pal.border_outer)
    rim.setAlpha(175)
    p.setPen(QPen(rim, 1.1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r, float(des.window_radius), float(des.window_radius))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(pal.accent2))
    p.drawEllipse(QPointF(r.left() + 16.0, r.top() + 1.2), 2.0, 2.0)


def _paint_bezel_default(
    p: QPainter, r: QRectF, des: UIDesignSpec, pal: ThemePalette, _poly: QPolygonF | None
) -> None:
    rim = QColor(pal.border_outer)
    rim.setAlpha(195)
    p.setPen(QPen(rim, 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r, float(des.window_radius), float(des.window_radius))


_BEZEL_PAINTERS: dict[str, Callable[[QPainter, QRectF, UIDesignSpec, ThemePalette, QPolygonF | None], None]] = {
    "bulkhead": _paint_bezel_bulkhead,
    "nerv_chamfer": _paint_bezel_nerv,
    "pipboy_crt": _paint_bezel_pipboy,
    "braun_slab": _paint_bezel_braun,
    "lcars_frame": _paint_bezel_lcars,
    "eink_sheet": _paint_bezel_eink,
    "dot_glass": _paint_bezel_dot_glass,
}


def _paint_resize_corner(p: QPainter, r: QRectF, pal: ThemePalette) -> None:
    acc = QColor(pal.accent)
    acc.setAlpha(165)
    p.setPen(QPen(acc, 1.3))
    p.drawLine(QPointF(r.right() - 10, r.bottom() - 3), QPointF(r.right() - 3, r.bottom() - 10))
    p.drawLine(QPointF(r.right() - 6, r.bottom() - 3), QPointF(r.right() - 3, r.bottom() - 6))


def build_static_shell_pixmap(
    width: int,
    height: int,
    dpr: float,
    pal: ThemePalette,
    des: UIDesignSpec,
    *,
    bg_img: QImage | None,
    bg_mode: str,
    bg_blur: bool,
    bg_darkness: float,
    bg_preset: str,
    is_solid: bool,
    shell_alpha: float,
    scanlines: bool,
) -> QPixmap:
    """Render and return the cached HiDPI static shell chassis pixmap."""
    w, h = max(2, width), max(2, height)
    eff_dpr = max(1.0, float(dpr))
    pm = QPixmap(int(round(w * eff_dpr)), int(round(h * eff_dpr)))
    pm.setDevicePixelRatio(eff_dpr)
    pm.fill(Qt.GlobalColor.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

    r = QRectF(0.0, 0.0, float(w), float(h)).adjusted(1.0, 1.0, -1.0, -1.0)
    clip, chamfer_poly = _build_shell_clip(r, des, float(des.window_radius))
    p.setClipPath(clip)

    if bg_img is not None:
        _paint_bg_image(p, r, bg_img, pal, bg_mode, bg_blur)
    _paint_shell_fill(p, r, pal, bg_img is not None, is_solid, shell_alpha, bg_darkness)
    if bg_preset != "none":
        paint_procedural_backdrop(p, r, bg_preset, pal)
    _paint_dot_grid(p, r, des, pal)
    _paint_shell_sheen(p, r, des, pal)
    _paint_shell_vignette(p, r, des)
    if scanlines:
        _paint_scanlines(p, r)

    p.setClipping(False)
    bezel_fn = _BEZEL_PAINTERS.get(des.frame_style, _paint_bezel_default)
    bezel_fn(p, r, des, pal, chamfer_poly)
    _paint_resize_corner(p, r, pal)
    p.end()
    return pm


# ---------------- Dynamic Reactive Overlays ----------------


def paint_reactive_aura(
    p: QPainter,
    r: QRectF,
    er: QRect,
    pal: ThemePalette,
    thermal_aura: float,
) -> None:
    if thermal_aura <= 0.05 or er.top() > 58:
        return
    aura_c = QColor(pal.hot if thermal_aura > 0.55 else pal.warn)
    aura_c.setAlpha(int(36 * thermal_aura))
    ag = QLinearGradient(r.left(), r.top(), r.left(), r.top() + 56.0)
    ag.setColorAt(0.0, aura_c)
    ag.setColorAt(1.0, QColor(0, 0, 0, 0))
    p.fillRect(QRectF(r.left() + 2.0, r.top() + 2.0, r.width() - 4.0, 54.0), ag)


def paint_top_comet(
    p: QPainter,
    r: QRectF,
    er: QRect,
    des: UIDesignSpec,
    pal: ThemePalette,
    beam_pos: float,
) -> None:
    if des.frame_style not in ("bulkhead", "neon_glass", "nerv_chamfer") or er.top() > 6:
        return
    pad_x = 14.0 if des.frame_style == "nerv_chamfer" else (float(des.window_radius) * 0.5)
    bx, bw = r.left() + pad_x, max(4.0, r.width() - pad_x * 2.0)
    top_grad = QLinearGradient(bx, r.top(), bx + bw, r.top())
    top_grad.setColorAt(0.0, QColor(pal.glow_left))
    top_grad.setColorAt(1.0, QColor(pal.glow_right))
    p.fillRect(QRectF(bx, r.top(), bw, 2.2), top_grad)
    cx = bx + (beam_pos - 0.2) * bw
    cw = bw * 0.24
    comet = QLinearGradient(cx - cw * 0.5, r.top(), cx + cw * 0.5, r.top())
    comet.setColorAt(0.0, QColor(255, 255, 255, 0))
    comet.setColorAt(0.5, QColor(255, 255, 255, 210))
    comet.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(bx, r.top(), bw, 2.4), comet)
