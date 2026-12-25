"""Lazy-loaded installed package inspector across OS/ecosystem managers."""

from __future__ import annotations

import threading

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QStyledItemDelegate,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from ..collectors import PackageCollector, PackageEntry, PackageInventory
from ..theme import ThemePalette, hex_rgba, mono_css_stack
from .async_workers import _retire_qthread
from .widgets import fmt_kb, mono_font, set_style_cached


class _PkgWorker(QThread):
    loaded = pyqtSignal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        inv = PackageCollector.collect_all(cancel=self.cancel_event)
        if not self.cancel_event.is_set():
            self.loaded.emit(inv)


def _pkg_tooltip(entry: PackageEntry) -> str:
    lines = [f"{entry.name} {entry.version} [{entry.source}]"]
    if entry.size_kb:
        lines.append(f"Size: {fmt_kb(entry.size_kb)}")
    if entry.summary:
        lines.append(entry.summary)
    return "\n".join(lines)


_EMPTY_MODEL_INDEX = QModelIndex()


class _PkgModel(QAbstractTableModel):
    COLUMNS = ("PACKAGE", "VERSION", "SIZE")

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._rows: list[PackageEntry] = []
        self._max_kb = 1

    def set_rows(self, rows: list[PackageEntry]) -> None:
        self.beginResetModel()
        self._rows = rows
        self._max_kb = max((r.size_kb for r in rows), default=1) or 1
        self.endResetModel()

    def set_palette(self, palette: ThemePalette) -> None:
        self._palette = palette
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 2))

    def rowCount(self, parent: QModelIndex = _EMPTY_MODEL_INDEX) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = _EMPTY_MODEL_INDEX) -> int:  # noqa: N802
        return 3

    def headerData(  # noqa: N802
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.COLUMNS[section]
        return None

    def _foreground_for(self, entry: PackageEntry, col: int) -> QColor:
        if col == 0:
            return QColor(self._palette.text_primary)
        if col == 1:
            return QColor(self._palette.text_muted)
        color = self._palette.accent if entry.size_kb >= 50 * 1024 else self._palette.text_secondary
        return QColor(color)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        e = self._rows[index.row()]
        c = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return e.name if c == 0 else (e.version[:18] if c == 1 else fmt_kb(e.size_kb))
        if role == Qt.ItemDataRole.ToolTipRole:
            return _pkg_tooltip(e)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            align = Qt.AlignmentFlag.AlignRight if c == 2 else Qt.AlignmentFlag.AlignLeft
            return int(align | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            return self._foreground_for(e, c)
        if role == Qt.ItemDataRole.FontRole:
            return mono_font(8, bold=(c == 0))
        if role == Qt.ItemDataRole.UserRole:
            return (e.size_kb / self._max_kb) if self._max_kb > 0 else 0.0
        return None


class _PkgBarDelegate(QStyledItemDelegate):
    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette

    def set_palette(self, palette: ThemePalette) -> None:
        self._palette = palette

    def paint(self, painter: QPainter | None, option, index: QModelIndex) -> None:
        if painter is None:
            return
        if index.column() == 2:
            frac = float(index.data(Qt.ItemDataRole.UserRole) or 0.0)
            if frac > 0.01:
                painter.save()
                r = option.rect.adjusted(2, option.rect.height() - 3, -3, -1)
                w = max(3, int(r.width() * min(1.0, frac)))
                c = QColor(self._palette.accent2 if frac > 0.45 else self._palette.accent)
                c.setAlpha(165)
                painter.fillRect(r.right() - w, r.top(), w, 2, c)
                painter.restore()
        super().paint(painter, option, index)


def _matches_source(entry: PackageEntry, src: str) -> bool:
    if src == "apt-manual":
        return entry.source == "apt-manual"
    if src == "apt-all":
        return entry.source in ("apt-manual", "apt")
    return entry.source == src


class PackagesModuleBody(QWidget):
    """Collapsible installed-package inspector auto-configured to detected package ecosystems."""

    summary_changed = pyqtSignal(str)

    LABELS = {
        "apt-manual": "Manual",
        "apt-all": "All",
        "snap": "Snap",
        "flatpak": "Flatpak",
        "rpm": "RPM",
        "pacman": "Pacman",
        "win": "Apps",
        "scoop": "Scoop",
        "brew": "Brew",
        "app": "Apps",
        "pip": "Pip",
        "cargo": "Cargo",
    }

    def __init__(self, palette: ThemePalette, sources: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._sources = sources or ["apt-manual", "apt-all", "pip"]
        self._active = self._sources[0]
        self._inv: PackageInventory | None = None
        self._sort_size = True
        self._worker: _PkgWorker | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)
        self._filter_timer.timeout.connect(self._filter)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addLayout(self._build_source_pills())
        lay.addLayout(self._build_search_row())
        lay.addWidget(self._build_tree_view(palette))
        self.apply_theme(palette)

    def _build_source_pills(self) -> QHBoxLayout:
        pills = QHBoxLayout()
        pills.setSpacing(4)
        self._btns: dict[str, QPushButton] = {}
        for k in self._sources:
            b = QPushButton(self.LABELS.get(k, k))
            b.setCheckable(True)
            b.setChecked(k == self._active)
            b.clicked.connect(lambda _c, key=k: self._select(key))
            self._btns[k] = b
            pills.addWidget(b)
        return pills

    def _build_search_row(self) -> QHBoxLayout:
        srow = QHBoxLayout()
        srow.setSpacing(4)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Filter package, section, summary…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda _t: self._filter_timer.start())
        self._btn_sort = QPushButton("SIZE ↓")
        self._btn_sort.setFixedWidth(52)
        self._btn_sort.clicked.connect(self._toggle_sort)
        self._btn_re = QPushButton("↻")
        self._btn_re.setFixedWidth(24)
        self._btn_re.clicked.connect(self.reload_packages)
        srow.addWidget(self._search, 1)
        srow.addWidget(self._btn_sort)
        srow.addWidget(self._btn_re)
        return srow

    def _build_tree_view(self, palette: ThemePalette) -> QTreeView:
        self._model = _PkgModel(palette, self)
        self._delegate = _PkgBarDelegate(palette, self)
        self._view = QTreeView()
        self._view.setModel(self._model)
        self._view.setItemDelegate(self._delegate)
        self._view.setRootIsDecorated(False)
        self._view.setItemsExpandable(False)
        self._view.setUniformRowHeights(True)
        self._view.setFrameShape(QFrame.Shape.NoFrame)
        self._view.setFixedHeight(270)
        vp = self._view.viewport()
        if vp is not None:
            vp.setAutoFillBackground(False)

        hdr = self._view.header()
        if hdr is not None:
            hdr.setStretchLastSection(False)
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self._view.setColumnWidth(1, 90)
        self._view.setColumnWidth(2, 72)
        return self._view

    def ensure_loaded(self) -> None:
        if self._inv is None and (self._worker is None or not self._worker.isRunning()):
            self.reload_packages()

    def reload_packages(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self.summary_changed.emit("INDEXING…")
        w = _PkgWorker(self)
        w.loaded.connect(self._on_loaded)
        self._worker = w
        w.start()

    def _on_loaded(self, inv: PackageInventory) -> None:
        self._inv = inv
        for k, b in self._btns.items():
            b.setText(f"{self.LABELS.get(k, k)} {inv.counts.get(k, 0)}")
        self._filter_timer.stop()
        self._filter()

    def _select(self, key: str) -> None:
        self._active = key
        for k, b in self._btns.items():
            b.setChecked(k == key)
        self._filter_timer.stop()
        self._filter()

    def _toggle_sort(self) -> None:
        self._sort_size = not self._sort_size
        self._btn_sort.setText("SIZE ↓" if self._sort_size else "A–Z ↑")
        self._filter_timer.stop()
        self._filter()

    def _filter(self) -> None:
        if self._inv is None:
            return
        q = self._search.text().strip().lower()
        src = self._active
        rows = [
            e
            for e in self._inv.entries
            if _matches_source(e, src)
            and (not q or q in e.name.lower() or q in e.section.lower() or q in e.summary.lower())
        ]
        if self._sort_size:
            rows.sort(key=lambda e: (-e.size_kb, e.name.lower()))
        else:
            rows.sort(key=lambda e: e.name.lower())

        tot_kb = sum(r.size_kb for r in rows)
        self.summary_changed.emit(f"{len(rows)} PKGS · {fmt_kb(tot_kb)}")
        self._model.set_rows(rows)

    def shutdown(self) -> None:
        self._filter_timer.stop()
        if self._worker is not None:
            _retire_qthread(self._worker, wait_ms=800)
            self._worker = None

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._model.set_palette(palette)
        self._delegate.set_palette(palette)
        set_style_cached(
            self._view,
            f"""
            QTreeView {{
                background: transparent;
                border: none;
                outline: none;
            }}
            QTreeView::item {{
                padding: 2px 2px;
                border-bottom: 1px solid {hex_rgba(palette.border_subtle, 0.35)};
            }}
            QTreeView::item:hover {{
                background: {hex_rgba(palette.accent, 0.12)};
            }}
            QTreeView::item:selected {{
                background: {hex_rgba(palette.accent, 0.24)};
            }}
            QHeaderView {{
                background: transparent;
                border: none;
            }}
            QHeaderView::section {{
                background: {hex_rgba(palette.bg_track, 0.58)};
                color: {palette.text_muted};
                border: none;
                border-bottom: 1px solid {hex_rgba(palette.border_subtle, 0.85)};
                padding: 3px 4px;
                font-family: {mono_css_stack()};
                font-size: 8px;
                font-weight: bold;
            }}
            """,
        )
