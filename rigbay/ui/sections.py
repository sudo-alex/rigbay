"""Design-aware collapsible section containers and header bars with dispatch-table rendering."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..theme import DESIGNS, ThemePalette, UIDesignSpec, hex_rgba, is_light_palette
from .widget_utils import _damp, mono_font, set_style_cached


def _style_header_inverted(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    bar._chev.setText("[-]" if bar._expanded else "[+]")
    if bar._expanded:
        ink = pal.bg_ink
        set_style_cached(bar._chev, f"color: {ink}; background: transparent;")
        set_style_cached(bar._code, f"color: {ink}; background: transparent;")
        set_style_cached(bar._title, f"color: {ink}; letter-spacing: 0.7px; background: transparent;")
        set_style_cached(bar._summary, f"color: {ink}; background: transparent;")
        return
    set_style_cached(bar._chev, f"color: {pal.accent}; background: transparent;")
    set_style_cached(bar._code, f"color: {pal.text_muted}; background: transparent;")
    set_style_cached(bar._title, f"color: {pal.text_primary}; letter-spacing: 0.7px; background: transparent;")
    set_style_cached(bar._summary, f"color: {bar._alert_color or pal.text_secondary}; background: transparent;")


def _style_header_pipboy(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    bar._chev.setText("[-]" if bar._expanded else "[+]")
    set_style_cached(bar._chev, f"color: {pal.accent}; background: transparent;")
    set_style_cached(bar._code, f"color: {pal.accent}; background: transparent;")
    set_style_cached(bar._title, f"color: {pal.accent if bar._expanded else pal.text_secondary}; letter-spacing: 0.8px; background: transparent;")
    set_style_cached(bar._summary, f"color: {bar._alert_color or pal.text_primary}; background: transparent;")


def _style_header_nerv(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    bar._chev.setText("▼" if bar._expanded else "▶")
    set_style_cached(bar._chev, f"color: {bar._alert_color or pal.hot if bar._expanded else pal.accent}; background: transparent;")
    if bar._expanded:
        set_style_cached(bar._code, f"color: {pal.bg_ink}; background: {pal.accent}; padding: 0px 4px;")
    else:
        set_style_cached(bar._code, f"color: {pal.accent}; background: {hex_rgba(pal.accent, 0.16)}; padding: 0px 4px;")
    set_style_cached(bar._title, f"color: {pal.text_primary}; letter-spacing: 1.0px; background: transparent;")
    set_style_cached(bar._summary, f"color: {bar._alert_color or pal.accent2}; background: transparent;")


def _style_header_dot(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    bar._chev.setText("●" if bar._expanded else "○")
    dot_col = bar._alert_color or (pal.accent2 if bar._expanded else pal.text_muted)
    set_style_cached(bar._chev, f"color: {dot_col}; background: transparent;")
    set_style_cached(bar._code, f"color: {pal.text_muted}; background: transparent;")
    set_style_cached(bar._title, f"color: {pal.text_primary}; letter-spacing: 1.1px; background: transparent;")
    set_style_cached(bar._summary, f"color: {bar._alert_color or pal.text_secondary}; background: transparent;")


def _style_header_lcars(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    ink = pal.bg_ink
    bar._chev.setText("●" if bar._expanded else "○")
    set_style_cached(bar._chev, f"color: {ink}; background: transparent;")
    set_style_cached(bar._code, f"color: {ink}; background: transparent;")
    set_style_cached(bar._title, f"color: {ink if bar._expanded else pal.accent}; letter-spacing: 1.0px; background: transparent;")
    set_style_cached(bar._summary, f"color: {ink if bar._expanded else (bar._alert_color or pal.accent2)}; background: transparent;")


def _style_header_eink(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    bar._chev.setText("■" if bar._expanded else "□")
    set_style_cached(bar._chev, f"color: {bar._alert_color or pal.accent}; background: transparent;")
    set_style_cached(bar._code, f"color: {pal.bg_shell}; background: {pal.text_primary}; padding: 0px 4px;")
    set_style_cached(bar._title, f"color: {pal.text_primary}; letter-spacing: 0.9px; background: transparent;")
    set_style_cached(bar._summary, f"color: {bar._alert_color or pal.text_secondary}; background: transparent;")


def _style_header_studio(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    bar._chev.setText("▾" if bar._expanded else "▸")
    set_style_cached(bar._chev, f"color: {pal.text_secondary}; background: transparent;")
    if bar._expanded:
        set_style_cached(bar._code, f"color: {pal.bg_ink}; background: {pal.accent}; border-radius: 3px; padding: 0px 4px;")
    else:
        set_style_cached(bar._code, f"color: {pal.accent}; background: {hex_rgba(pal.accent, 0.16)}; border-radius: 3px; padding: 0px 4px;")
    set_style_cached(bar._title, f"color: {pal.text_primary}; letter-spacing: 0.5px; background: transparent;")
    set_style_cached(bar._summary, f"color: {bar._alert_color or pal.text_secondary}; background: transparent;")


def _style_header_glass(bar: "_SectionHeaderBar") -> None:
    pal = bar._palette
    bar._chev.setText("●" if bar._expanded else "○")
    set_style_cached(bar._chev, f"color: {bar._alert_color or pal.accent}; background: transparent;")
    set_style_cached(bar._code, f"color: {pal.accent}; background: transparent;")
    set_style_cached(bar._title, f"color: {pal.text_primary}; letter-spacing: 0.9px; background: transparent;")
    set_style_cached(bar._summary, f"color: {bar._alert_color or pal.text_secondary}; background: transparent;")


_HEADER_STYLE_DISPATCH: dict[str, Callable[["_SectionHeaderBar"], None]] = {
    "inverted": _style_header_inverted,
    "pipboy_notch": _style_header_pipboy,
    "nerv_chevron": _style_header_nerv,
    "dot_pill": _style_header_dot,
    "lcars_bar": _style_header_lcars,
    "eink_rule": _style_header_eink,
    "studio_pill": _style_header_studio,
    "glass_glow": _style_header_glass,
}


def _paint_header_inverted(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    if bar._expanded:
        fill = QColor(bar._alert_color or pal.accent)
        fill.setAlpha(240 if bar._hovered else 218)
        p.fillRect(r, fill)
        return
    bg = QColor(pal.bg_card_alt)
    bg.setAlpha(110 if bar._hovered else 50)
    p.fillRect(r, bg)
    pip = QColor(bar._alert_color or pal.accent)
    pip.setAlpha(235 if bar._hovered else 165)
    p.fillRect(QRectF(r.left(), r.top(), 3.0, r.height()), pip)
    p.setPen(QPen(QColor(pal.accent if bar._hovered else pal.border_subtle), 1.0))
    p.drawRect(r)


def _paint_header_pipboy(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    bg = QColor(pal.bg_card_alt)
    bg.setAlpha(95 if bar._hovered else (55 if bar._expanded else 35))
    p.fillRect(r, bg)
    col = QColor(bar._alert_color or pal.accent)
    col.setAlpha(240 if (bar._expanded or bar._hovered) else 145)
    p.setPen(QPen(col, 1.5))
    p.drawLine(r.topLeft(), r.topRight())
    p.drawLine(r.topLeft(), QPointF(r.left(), r.bottom()))
    p.drawLine(r.topRight(), QPointF(r.right(), r.bottom()))
    if not bar._expanded:
        dim = QColor(col)
        dim.setAlpha(90)
        p.setPen(QPen(dim, 1.0, Qt.PenStyle.DashLine))
        p.drawLine(r.bottomLeft(), r.bottomRight())


def _paint_header_nerv(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    ch = 8.0
    poly = QPolygonF([
        r.topLeft(),
        QPointF(r.right() - ch, r.top()),
        QPointF(r.right(), r.top() + ch),
        r.bottomRight(),
        r.bottomLeft(),
    ])
    bg = QColor(pal.bg_card_alt)
    bg.setAlpha(155 if bar._hovered else (128 if bar._expanded else 68))
    rim = QColor(bar._alert_color or pal.accent)
    rim.setAlpha(245 if (bar._expanded or bar._hovered) else 155)
    p.setPen(QPen(rim, 1.3 if bar._expanded else 1.0))
    p.setBrush(bg)
    p.drawPolygon(poly)
    p.fillRect(QRectF(r.left() + 0.5, r.top() + 0.5, 3.5, r.height() - 1.0), QColor(bar._alert_color or (pal.hot if bar._expanded else pal.accent)))
    if bar._expanded:
        em = QColor(pal.accent2)
        em.setAlpha(150)
        p.setPen(QPen(em, 1.0))
        p.drawLine(QPointF(r.left() + 4.0, r.bottom()), QPointF(r.right() - 2.0, r.bottom()))


def _paint_header_dot(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    bg = QColor(pal.bg_card)
    bg.setAlpha(122 if bar._hovered else (92 if bar._expanded else 56))
    rim = QColor(pal.text_secondary if bar._hovered else pal.border_subtle)
    rim.setAlpha(195 if bar._hovered else (140 if bar._expanded else 95))
    p.setPen(QPen(rim, 1.0))
    p.setBrush(bg)
    p.drawRoundedRect(r, float(bar._design.card_radius), float(bar._design.card_radius))


def _paint_header_lcars(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    cap_w = max(40.0, float(bar._code.geometry().right()) + 6.0) if bar._code.width() > 0 else 44.0
    bar_col = QColor(bar._alert_color or (pal.accent if bar._expanded else pal.accent2))
    cap_col = QColor(pal.accent2 if bar._expanded else pal.accent)
    hr = r.height() * 0.5
    if bar._expanded:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bar_col)
        p.drawRoundedRect(r, hr, hr)
    else:
        bg = QColor(pal.bg_card_alt)
        bg.setAlpha(135 if bar._hovered else 78)
        p.setPen(QPen(bar_col, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(r, hr, hr)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(cap_col)
    p.drawRoundedRect(QRectF(r.left(), r.top(), cap_w, r.height()), hr, hr)
    p.fillRect(QRectF(r.left() + hr, r.top(), cap_w - hr, r.height()), cap_col)
    p.fillRect(QRectF(r.left() + cap_w, r.top(), 3.5 if bar._expanded else 3.0, r.height()), QColor(pal.bg_ink))


def _paint_header_eink(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    bg = QColor(pal.bg_card_alt)
    bg.setAlpha(190 if bar._hovered else (155 if bar._expanded else 105))
    p.fillRect(r, bg)
    p.setPen(QPen(QColor(pal.border_outer), 1.3 if bar._expanded else 0.9))
    p.drawLine(r.topLeft(), r.topRight())
    p.setPen(QPen(QColor(pal.border_subtle), 0.9))
    p.drawLine(r.bottomLeft(), r.bottomRight())
    if bar._expanded:
        p.fillRect(QRectF(r.left(), r.top(), 3.0, r.height()), QColor(bar._alert_color or pal.accent))


def _paint_header_studio(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    bg = QColor(pal.bg_card_alt)
    bg.setAlpha(135 if bar._hovered else (95 if bar._expanded else 65))
    rim = QColor(pal.accent if bar._hovered else pal.border_subtle)
    rim.setAlpha(190 if bar._hovered else 145)
    p.setPen(QPen(rim, 1.0))
    p.setBrush(bg)
    p.drawRoundedRect(r, float(bar._design.card_radius), float(bar._design.card_radius))


def _paint_header_glass(bar: "_SectionHeaderBar", p: QPainter, r: QRectF) -> None:
    pal = bar._palette
    bg = QColor(pal.bg_card)
    bg.setAlpha(115 if bar._hovered else (80 if bar._expanded else 54))
    rim = QColor(pal.accent if (bar._hovered or bar._expanded) else pal.border_subtle)
    rim.setAlpha(175 if bar._hovered else (120 if bar._expanded else 90))
    p.setPen(QPen(rim, 1.0))
    p.setBrush(bg)
    p.drawRoundedRect(r, float(bar._design.card_radius), float(bar._design.card_radius))
    if bar._expanded:
        pip = QColor(bar._alert_color or pal.accent)
        pip.setAlpha(210)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pip)
        p.drawRoundedRect(QRectF(r.left() + 1.5, r.top() + 5.0, 2.5, r.height() - 10.0), 1.2, 1.2)


_HEADER_PAINT_DISPATCH: dict[str, Callable[["_SectionHeaderBar", QPainter, QRectF], None]] = {
    "inverted": _paint_header_inverted,
    "pipboy_notch": _paint_header_pipboy,
    "nerv_chevron": _paint_header_nerv,
    "dot_pill": _paint_header_dot,
    "lcars_bar": _paint_header_lcars,
    "eink_rule": _paint_header_eink,
    "studio_pill": _paint_header_studio,
    "glass_glow": _paint_header_glass,
}


class _SectionHeaderBar(QFrame):
    """Design-aware clickable section header bar."""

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
        self._code = QLabel(code)
        self._code.setFont(mono_font(8, bold=True))
        self._title = QLabel(title)
        self._title.setFont(mono_font(9, bold=True))
        self._title.setMinimumWidth(0)
        self._title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._summary = QLabel("")
        self._summary.setFont(mono_font(8, bold=True))
        self._summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._summary.setMinimumWidth(0)

        for w in (self._chev, self._code, self._title, self._summary):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._chev)
        lay.addWidget(self._code)
        lay.addWidget(self._title, 1)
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
        hs = self._design.header_style
        lay = self.layout()
        if lay is not None:
            if hs == "lcars_bar":
                lay.setContentsMargins(9, 0, 10, 0)
                lay.setSpacing(10)
            else:
                lay.setContentsMargins(7, 0, 8, 0)
                lay.setSpacing(6)
        _HEADER_STYLE_DISPATCH.get(hs, _style_header_glass)(self)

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
        _HEADER_PAINT_DISPATCH.get(self._design.header_style, _paint_header_glass)(self, p, r)


def _paint_section_rounded(sec: "TerminalSection", p: QPainter, r: QRectF, bg: QColor) -> None:
    rad = float(sec._design.card_radius)
    r_box = r.adjusted(0.0, 2.0, 0.0, 0.0)
    p.setPen(QPen(QColor(sec._palette.border_subtle), 0.9))
    p.setBrush(bg)
    p.drawRoundedRect(r_box, rad, rad)


def _paint_section_lcars(sec: "TerminalSection", p: QPainter, r: QRectF, bg: QColor) -> None:
    pal = sec._palette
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


def _paint_section_eink(sec: "TerminalSection", p: QPainter, r: QRectF, bg: QColor) -> None:
    p.fillRect(r, bg)
    p.setPen(QPen(QColor(sec._palette.border_subtle), 0.9))
    p.drawLine(r.topLeft(), r.bottomLeft())
    p.drawLine(r.bottomLeft(), r.bottomRight())
    p.drawLine(r.bottomRight(), r.topRight())


def _paint_section_nerv(sec: "TerminalSection", p: QPainter, r: QRectF, bg: QColor) -> None:
    ch = 7.0
    poly = QPolygonF([
        r.topLeft(),
        r.topRight(),
        QPointF(r.right(), r.bottom() - ch),
        QPointF(r.right() - ch, r.bottom()),
        r.bottomLeft(),
    ])
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawPolygon(poly)
    rim = QColor(sec._palette.accent)
    rim.setAlpha(170)
    p.setPen(QPen(rim, 1.1))
    p.drawPolyline(QPolygonF([
        r.topLeft(),
        r.bottomLeft(),
        QPointF(r.right() - ch, r.bottom()),
        QPointF(r.right(), r.bottom() - ch),
        r.topRight(),
    ]))


def _paint_section_bracket(sec: "TerminalSection", p: QPainter, r: QRectF, bg: QColor) -> None:
    pal = sec._palette
    hs = sec._design.header_style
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


_SECTION_PAINT_DISPATCH: dict[str, Callable[["TerminalSection", QPainter, QRectF, QColor], None]] = {
    "studio_pill": _paint_section_rounded,
    "glass_glow": _paint_section_rounded,
    "dot_pill": _paint_section_rounded,
    "lcars_bar": _paint_section_lcars,
    "eink_rule": _paint_section_eink,
    "nerv_chevron": _paint_section_nerv,
    "inverted": _paint_section_bracket,
    "pipboy_notch": _paint_section_bracket,
}


class TerminalSection(QFrame):
    """Collapsible / expandable hardware module container adapting cleanly to all 8 UI Designs."""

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
        self._pending_theme: tuple[UIDesignSpec, ThemePalette] | None = None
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
        self._body_wrap.setMaximumHeight(16777215 if expanded else 0)
        self._body_wrap.setVisible(expanded)

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def set_summary(self, text: str, alert_color: str | None = None) -> None:
        self._header.set_summary(text, alert_color)

    def _can_animate(self) -> bool:
        win = self.window()
        timer = getattr(win, "_anim_timer", None) if win is not None else None
        return bool(timer.isActive()) if timer is not None else True

    def toggle(self) -> None:
        self.set_expanded(not self._expanded, animate=self._can_animate())

    def _flush_pending_theme(self) -> None:
        pending = self._pending_theme
        if pending is None:
            return
        self._pending_theme = None
        des, pal = pending
        if hasattr(self.body, "apply_design_and_theme"):
            self.body.apply_design_and_theme(des, pal)
        elif hasattr(self.body, "apply_theme"):
            self.body.apply_theme(pal)

    def _snap_expanded_state(self, expanded: bool, emit_signal: bool) -> None:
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

    def set_expanded(self, expanded: bool, animate: bool = True, emit_signal: bool = True) -> None:
        if animate and not self._can_animate():
            animate = False
        if expanded and self._pending_theme is not None:
            self._flush_pending_theme()
        if expanded == self._expanded and not self._animating:
            return
        self._expanded = expanded
        self._header.set_expanded(expanded)

        if not animate:
            self._snap_expanded_state(expanded, emit_signal)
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
                self._snap_expanded_state(False, emit_signal)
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
                self._snap_expanded_state(self._expanded, emit_signal=False)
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
        if not self._expanded and not self._animating:
            self._pending_theme = (design, palette)
        else:
            self._pending_theme = None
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
        bw = self._body_wrap.geometry()
        if bw.height() <= 1:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(bw).adjusted(0.5, 0.0, -0.5, -0.5)
        bg = QColor(self._palette.bg_card)
        bg.setAlpha(140 if is_light_palette(self._palette) else 46)
        _SECTION_PAINT_DISPATCH.get(self._design.header_style, _paint_section_bracket)(self, p, r, bg)
