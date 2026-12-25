"""Lazy-loaded disk usage hotspot explorer and safe reclaim advisor."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..collectors import DirEntryUsage, DiskUsageScanner, ReclaimItem
from ..platform_os import IS_WINDOWS, open_path
from ..theme import DESIGNS, ThemePalette, UIDesignSpec, hex_rgba
from .async_workers import _retire_qthread
from .widgets import PhosphorBar, StatusTag, fmt_bytes, mono_font


class _ScanWorker(QThread):
    finished_entries = pyqtSignal(str, list)

    def __init__(self, mode: str, target_path: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode = mode
        self._target = target_path
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        if self._mode == "hotspots":
            entries = DiskUsageScanner.scan_hotspots(self.cancel_event)
            if not self.cancel_event.is_set():
                self.finished_entries.emit("hotspots", entries)
            return
        if self._mode == "reclaim":
            items = DiskUsageScanner.scan_reclaimable(self.cancel_event)
            if not self.cancel_event.is_set():
                self.finished_entries.emit("reclaim", items)
            return
        entries = DiskUsageScanner.scan_directory(self._target, self.cancel_event, limit=30)
        if not self.cancel_event.is_set():
            self.finished_entries.emit(self._target, entries)


def _reclaim_tag_color(category: str, palette: ThemePalette) -> str:
    colors = {
        "KERNEL": palette.warn,
        "DCC": palette.ok,
        "APT": palette.accent2,
    }
    return colors.get(category, palette.accent)


class _ReclaimRow(QFrame):
    """Read-only reclaimable space candidate row with 1-click copy-to-clipboard command."""

    command_copied = pyqtSignal(str)

    def __init__(self, item: ReclaimItem, max_bytes: int, palette: ThemePalette, bar_style: str = "blocks") -> None:
        super().__init__()
        self._item = item
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setToolTip(f"Safe cleanup command (click to copy):\n{item.command}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 3, 4, 3)
        lay.setSpacing(2)
        lay.addLayout(self._build_top_row(item, palette))

        sub = QLabel(f"$ {item.command}   ({item.detail})")
        sub.setFont(mono_font(7))
        sub.setMinimumWidth(0)
        sub.setStyleSheet(f"color: {palette.text_muted};")
        lay.addWidget(sub)

        bar = PhosphorBar(palette, height=5, segments=22, bar_style=bar_style)
        rel = (item.size_bytes / max_bytes * 100.0) if max_bytes > 0 else 0.0
        bar.set_value(rel, color_start=palette.accent, color_end=palette.warn, animate=False)
        lay.addWidget(bar)
        self.setStyleSheet(f"_ReclaimRow:hover {{ background: {hex_rgba(palette.warn, 0.12)}; }}")

    def _build_top_row(self, item: ReclaimItem, palette: ThemePalette) -> QHBoxLayout:
        top = QHBoxLayout()
        top.setSpacing(5)
        top.addWidget(StatusTag(item.category, _reclaim_tag_color(item.category, palette)))

        nm = QLabel(item.label)
        nm.setFont(mono_font(8, bold=True))
        nm.setStyleSheet(f"color: {palette.text_primary};")
        top.addWidget(nm, 1)

        sz_txt = f"≥ {fmt_bytes(item.size_bytes)}" if item.truncated else fmt_bytes(item.size_bytes)
        sz = QLabel(sz_txt)
        sz.setFont(mono_font(8, bold=True))
        sz.setStyleSheet(f"color: {palette.warn};")
        if item.truncated:
            sz.setToolTip("Lower bound: scan capped at entry limit for speed")
        top.addWidget(sz)

        btn_cp = QPushButton("COPY CMD")
        btn_cp.setFixedHeight(17)
        btn_cp.clicked.connect(self._copy_cmd)
        top.addWidget(btn_cp)
        return top

    def _copy_cmd(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self._item.command)
        self.command_copied.emit(self._item.command)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        if self.rect().contains(event.position().toPoint()):
            self._copy_cmd()
        event.accept()


class _UsageRow(QFrame):
    drill_requested = pyqtSignal(str)

    def __init__(
        self,
        entry: DirEntryUsage,
        max_bytes: int,
        total_bytes: int,
        palette: ThemePalette,
        bar_style: str = "blocks",
    ) -> None:
        super().__init__()
        self._entry = entry
        self.setCursor(Qt.CursorShape.PointingHandCursor if entry.is_dir else Qt.CursorShape.ArrowCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 3, 4, 3)
        lay.setSpacing(2)
        lay.addLayout(self._build_top_row(entry, total_bytes, palette))

        bar = PhosphorBar(palette, height=5, segments=22, bar_style=bar_style)
        rel = (entry.size_bytes / max_bytes * 100.0) if max_bytes > 0 else 0.0
        bar.set_value(rel, color_start=palette.accent, color_end=palette.accent2, animate=False)
        lay.addWidget(bar)
        self.setStyleSheet(f"_UsageRow:hover {{ background: {hex_rgba(palette.accent, 0.12)}; }}")

    def _build_top_row(self, entry: DirEntryUsage, total_bytes: int, palette: ThemePalette) -> QHBoxLayout:
        top = QHBoxLayout()
        top.setSpacing(5)
        if entry.category:
            col = palette.accent2 if entry.category == "LLM" else palette.accent
            top.addWidget(StatusTag(entry.category, col))
        else:
            ic = QLabel("▸" if entry.is_dir else "·")
            ic.setFont(mono_font(8, bold=True))
            ic.setStyleSheet(f"color: {palette.accent if entry.is_dir else palette.text_muted};")
            top.addWidget(ic)

        nm = QLabel(entry.name)
        nm.setFont(mono_font(8, bold=entry.is_dir))
        nm.setStyleSheet(f"color: {palette.text_primary};")
        nm.setToolTip(entry.path)
        top.addWidget(nm, 1)

        pct = (entry.size_bytes / total_bytes * 100.0) if total_bytes > 0 else 0.0
        sz_txt = f"≥ {fmt_bytes(entry.size_bytes)}" if entry.truncated else fmt_bytes(entry.size_bytes)
        sz = QLabel(sz_txt)
        sz.setFont(mono_font(8, bold=True))
        sz.setStyleSheet(f"color: {palette.accent};")
        if entry.truncated:
            sz.setToolTip("Lower bound: scan capped at entry limit for speed")
        pl = QLabel(f"~{pct:4.1f}%" if entry.truncated else f"{pct:4.1f}%")
        pl.setFont(mono_font(8))
        pl.setStyleSheet(f"color: {palette.text_muted};")
        top.addWidget(sz)
        top.addWidget(pl)
        return top

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            event.accept()
            return
        super().mousePressEvent(event)

    def _show_context_menu(self, global_pos) -> None:
        menu = QMenu(self)
        if self._entry.is_dir:
            menu.addAction("Inspect Inside", lambda: self.drill_requested.emit(self._entry.path))
        menu.addAction("Open in File Manager", self._open_fm)
        menu.addAction("Copy Path", self._copy_path)
        menu.exec(global_pos)
        menu.deleteLater()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        btn = event.button()
        if btn == Qt.MouseButton.LeftButton and self._entry.is_dir:
            if self.rect().contains(event.position().toPoint()):
                self.drill_requested.emit(self._entry.path)
            event.accept()
            return
        if btn == Qt.MouseButton.RightButton:
            if self.rect().contains(event.position().toPoint()):
                self._show_context_menu(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _open_fm(self) -> None:
        target = self._entry.path if self._entry.is_dir else os.path.dirname(self._entry.path)
        open_path(target)

    def _copy_path(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self._entry.path)


class DiskBreakdownModuleBody(QWidget):
    """Collapsible disk space explorer: Hotspots + clickable directory drill-down."""

    summary_changed = pyqtSignal(str)

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._bar_style = "blocks"
        self._mode = "hotspots"
        self._current_path = str(Path.home())
        self._worker: _ScanWorker | None = None
        self._last_entries: list[DirEntryUsage] = []
        self._last_reclaim: list[ReclaimItem] = []
        self._has_scanned = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addLayout(self._build_controls())

        self._path_lbl = QLabel("Expand to scan LLM caches, games, projects & directories…")
        self._path_lbl.setFont(mono_font(8))
        self._path_lbl.setMinimumWidth(0)
        lay.addWidget(self._path_lbl)
        lay.addWidget(self._build_scroll_area())
        self.apply_theme(palette)

    def _build_controls(self) -> QHBoxLayout:
        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        self._btn_hot = QPushButton("HOTSPOTS")
        self._btn_hot.setCheckable(True)
        self._btn_hot.setChecked(True)
        self._btn_hot.clicked.connect(self.show_hotspots)

        self._btn_reclaim = QPushButton("RECLAIM")
        self._btn_reclaim.setCheckable(True)
        self._btn_reclaim.setToolTip(
            "Safe reclaimable space advisor (old kernels, APT/pip caches, logs — read-only copyable commands)"
        )
        self._btn_reclaim.clicked.connect(self.show_reclaimable)

        self._btn_home = QPushButton("~ HOME")
        self._btn_home.clicked.connect(lambda: self.explore_path(str(Path.home())))

        root_dir = (os.environ.get("SystemDrive", "C:") + "\\") if IS_WINDOWS else "/"
        self._btn_root = QPushButton("C:\\ ROOT" if IS_WINDOWS else "/ ROOT")
        self._btn_root.clicked.connect(lambda: self.explore_path(root_dir))

        self._btn_up = QPushButton("↑ UP")
        self._btn_up.setVisible(False)
        self._btn_up.clicked.connect(self._go_up)

        self._btn_re = QPushButton("↻")
        self._btn_re.setFixedWidth(24)
        self._btn_re.clicked.connect(self.rescan)

        for b in (self._btn_hot, self._btn_reclaim, self._btn_home, self._btn_root, self._btn_up):
            ctrl.addWidget(b)
        ctrl.addStretch(1)
        ctrl.addWidget(self._btn_re)
        return ctrl

    def _build_scroll_area(self) -> QScrollArea:
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFixedHeight(250)
        vp = self._scroll.viewport()
        if vp is not None:
            vp.setAutoFillBackground(False)

        self._host = QWidget()
        self._host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._list_lay = QVBoxLayout(self._host)
        self._list_lay.setContentsMargins(0, 0, 2, 0)
        self._list_lay.setSpacing(2)
        self._list_lay.addStretch(1)
        self._scroll.setWidget(self._host)
        return self._scroll

    def ensure_loaded(self) -> None:
        if not self._has_scanned:
            self.show_hotspots()

    def _start(self, mode: str, path: str = "") -> None:
        if self._worker is not None:
            _retire_qthread(self._worker, wait_ms=0)
            self._worker = None
        self._has_scanned = True
        self.summary_changed.emit("SCANNING…")
        w = _ScanWorker(mode, path, self)
        w.finished_entries.connect(self._on_done)
        self._worker = w
        w.start()

    def show_hotspots(self) -> None:
        self._mode = "hotspots"
        self._btn_hot.setChecked(True)
        self._btn_reclaim.setChecked(False)
        self._btn_up.setVisible(False)
        self._path_lbl.setStyleSheet(f"color: {self._palette.text_muted};")
        self._path_lbl.setText("HOTSPOTS // LLM, GAMES, FLATPAK, PROJECTS, /VAR, /USR")
        self._start("hotspots")

    def show_reclaimable(self) -> None:
        self._mode = "reclaim"
        self._btn_hot.setChecked(False)
        self._btn_reclaim.setChecked(True)
        self._btn_up.setVisible(False)
        self._path_lbl.setStyleSheet(f"color: {self._palette.text_muted};")
        self._path_lbl.setText("RECLAIM ADVISOR // CLICK ANY ROW TO COPY SAFE CLEANUP CMD")
        self._start("reclaim")

    def explore_path(self, path: str) -> None:
        self._mode = "dir"
        self._current_path = os.path.abspath(os.path.expanduser(path))
        self._btn_hot.setChecked(False)
        self._btn_reclaim.setChecked(False)
        p = Path(self._current_path)
        self._btn_up.setVisible(p.parent != p)
        self._path_lbl.setStyleSheet(f"color: {self._palette.text_muted};")
        self._path_lbl.setText(f"DIR // {self._current_path}")
        self._start("dir", self._current_path)

    def _go_up(self) -> None:
        p = Path(self._current_path)
        self.explore_path(str(p.parent))

    def rescan(self) -> None:
        if self._mode == "hotspots":
            self.show_hotspots()
        elif self._mode == "reclaim":
            self.show_reclaimable()
        else:
            self.explore_path(self._current_path)

    def _on_done(self, label: str, entries: list) -> None:
        if label == "reclaim":
            self._last_reclaim = entries
            self._render_reclaim()
            return
        self._last_entries = entries
        self._render()

    def _on_reclaim_copied(self, cmd: str) -> None:
        self._path_lbl.setText(f"COPIED TO CLIPBOARD: {cmd}")
        self._path_lbl.setStyleSheet(f"color: {self._palette.ok};")

    def _clear_list_layout(self) -> None:
        while self._list_lay.count():
            it = self._list_lay.takeAt(0)
            if it is None:
                continue
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _render_reclaim(self) -> None:
        self._clear_list_layout()
        items = self._last_reclaim
        tot = sum(x.size_bytes for x in items)
        any_trunc = any(x.truncated for x in items)
        mx = max((x.size_bytes for x in items), default=1)
        prefix = "≥ " if any_trunc else ""
        self.summary_changed.emit(f"RECLAIM {prefix}{fmt_bytes(tot)} ({len(items)})")

        if not items:
            lbl = QLabel("System is clean — no major reclaimable caches or old kernels found.")
            lbl.setFont(mono_font(8))
            lbl.setStyleSheet(f"color: {self._palette.ok}; padding: 10px;")
            self._list_lay.addWidget(lbl)
        else:
            for item in items:
                row = _ReclaimRow(item, mx, self._palette, bar_style=self._bar_style)
                row.command_copied.connect(self._on_reclaim_copied)
                self._list_lay.addWidget(row)
        self._list_lay.addStretch(1)

    def _render(self) -> None:
        self._clear_list_layout()
        entries = self._last_entries
        tot = sum(e.size_bytes for e in entries)
        any_trunc = any(e.truncated for e in entries)
        mx = max((e.size_bytes for e in entries), default=1)
        prefix = "≥ " if any_trunc else ""
        self.summary_changed.emit(f"{len(entries)} ITEMS · {prefix}{fmt_bytes(tot)}")

        if not entries:
            lbl = QLabel("No readable entries here.")
            lbl.setFont(mono_font(8))
            lbl.setStyleSheet(f"color: {self._palette.text_muted}; padding: 10px;")
            self._list_lay.addWidget(lbl)
        else:
            for e in entries:
                row = _UsageRow(e, mx, tot, self._palette, bar_style=self._bar_style)
                row.drill_requested.connect(self.explore_path)
                self._list_lay.addWidget(row)
        self._list_lay.addStretch(1)

    def shutdown(self) -> None:
        if self._worker is not None:
            _retire_qthread(self._worker, wait_ms=800)
            self._worker = None

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        self._bar_style = design.bar_style
        self._path_lbl.setStyleSheet(f"color: {palette.text_muted};")
        if self._mode == "reclaim" and self._last_reclaim:
            self._render_reclaim()
        elif self._last_entries:
            self._render()

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)
