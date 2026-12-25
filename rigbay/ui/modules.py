"""Hardware-driven collapsible module bodies for Rigbay's Alien/Fallout terminal HUD."""

from __future__ import annotations

import glob
import logging
import os
from pathlib import Path
import signal
import threading

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyledItemDelegate,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from ..collectors import (
    DirEntryUsage,
    DiskUsageScanner,
    GpuMetrics,
    LlmMetrics,
    MountMetrics,
    NetworkSnapshot,
    PackageCollector,
    PackageEntry,
    PackageInventory,
    ProcessDccSnapshot,
    ReclaimItem,
    StorageSnapshot,
    SystemSnapshot,
    TopProcessEntry,
)
from ..platform_os import IS_WINDOWS, open_path, open_url
from ..theme import DESIGNS, ThemePalette, UIDesignSpec, hex_rgba, load_color, mono_css_stack, thermal_color
from .widgets import (
    HtopCoreMatrix,
    PhosphorBar,
    PhosphorScope,
    SegmentedMemBar,
    SpectrumEqualizer,
    StatusTag,
    fmt_bytes,
    fmt_kb,
    mono_font,
    set_style_cached,
)


_LOG = logging.getLogger(__name__)


def _read_float_sysfs(path: Path) -> float | None:
    try:
        return float(path.read_text(encoding="utf-8", errors="ignore").strip())
    except (OSError, ValueError):
        return None


# ==============================================================================
# 1. GPU BAY MODULE (auto-generated 1 per detected GPU)
# ==============================================================================


class GpuModuleBody(QWidget):
    """Per-GPU telemetry bay: CORE/VRAM/PWR bars + CRT scope + DCC/Game tag + deep LLM cockpit."""

    llm_api_key_requested = pyqtSignal()
    processes_requested = pyqtSignal()

    def __init__(self, palette: ThemePalette, history_points: int = 48, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._last_llm_endpoint = ""
        self._last_llm_engine = ""
        self._last_gpu: GpuMetrics | None = None
        self._last_llm: LlmMetrics | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        # Optional active LLM / DCC / Game / Process alert strip (click to view all GPU processes)
        self._banner = QLabel("")
        self._banner.setFont(mono_font(8, bold=True))
        self._banner.setMinimumWidth(0)
        self._banner.setCursor(Qt.CursorShape.PointingHandCursor)
        self._banner.setToolTip("Click to open Top Processes & DCC sorted by VRAM")
        self._banner.mouseReleaseEvent = lambda ev: (self.processes_requested.emit(), ev.accept()) if ev.button() == Qt.MouseButton.LeftButton else None  # type: ignore[method-assign]
        self._banner.setVisible(False)
        lay.addWidget(self._banner)

        # Optional live local-LLM inference telemetry strip (decode + prefill tok/s, peak, KV cache, RMB actions)
        self._llm_wrap = QFrame()
        self._llm_wrap.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._llm_wrap.setCursor(Qt.CursorShape.PointingHandCursor)
        self._llm_wrap.setToolTip("Right-click for llama-swap Web UI, Copy Endpoint, or Set API Key")
        self._llm_wrap.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._llm_wrap.customContextMenuRequested.connect(self._on_llm_context_menu)
        llm_l = QHBoxLayout(self._llm_wrap)
        llm_l.setContentsMargins(6, 3, 4, 3)
        llm_l.setSpacing(6)
        self._llm_lbl = QLabel("")
        self._llm_lbl.setFont(mono_font(8, bold=True))
        self._llm_lbl.setMinimumWidth(0)
        self._llm_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._llm_scope = PhosphorScope(
            palette, max_points=history_points, height=18, max_val=None,
            color1=palette.accent2, color2=palette.accent, unit="t/s",
        )
        self._llm_scope.setFixedWidth(68)
        llm_l.addWidget(self._llm_lbl, 1)
        llm_l.addWidget(self._llm_scope, 0, Qt.AlignmentFlag.AlignVCenter)
        self._llm_wrap.setVisible(False)
        lay.addWidget(self._llm_wrap)

        mid = QHBoxLayout()
        mid.setSpacing(8)

        # Left aligned 3-bar technical matrix
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)

        self._l_core = QLabel("CORE")
        self._b_core = PhosphorBar(palette, height=7, segments=16)
        self._v_core = QLabel("  0%")
        self._v_core.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._v_core.setMinimumWidth(68)

        self._l_vram = QLabel("VRAM")
        self._b_vram = PhosphorBar(palette, height=7, segments=16)
        self._v_vram = QLabel("0/0G")
        self._v_vram.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._v_vram.setMinimumWidth(68)

        self._l_pwr = QLabel("PWR")
        self._b_pwr = PhosphorBar(palette, height=7, segments=16)
        self._v_pwr = QLabel("—W")
        self._v_pwr.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._v_pwr.setMinimumWidth(68)

        for r, (lbl, bar, val) in enumerate(
            (
                (self._l_core, self._b_core, self._v_core),
                (self._l_vram, self._b_vram, self._v_vram),
                (self._l_pwr, self._b_pwr, self._v_pwr),
            )
        ):
            lbl.setFont(mono_font(8, bold=True))
            val.setFont(mono_font(8, bold=True))
            grid.addWidget(lbl, r, 0)
            grid.addWidget(bar, r, 1)
            grid.addWidget(val, r, 2)
        grid.setColumnStretch(1, 1)
        mid.addLayout(grid, 3)

        self._scope = PhosphorScope(
            palette, max_points=history_points, height=44, max_val=100.0,
            color1=palette.accent, color2=palette.accent2,
        )
        self._scope.setFixedWidth(78)
        mid.addWidget(self._scope, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(mid)

        # Single crisp telemetry footer line
        self._foot = QLabel("")
        self._foot.setFont(mono_font(8))
        self._foot.setMinimumWidth(0)
        lay.addWidget(self._foot)

        self.apply_theme(palette)

    def _on_llm_context_menu(self, pos) -> None:
        menu = QMenu(self)
        ep = self._last_llm_endpoint or "127.0.0.1:8080"
        eng = (self._last_llm_engine or "").lower()
        url = (f"http://{ep}" if not ep.startswith(("http://", "https://")) else ep).rstrip("/")
        if "llama-swap" in eng:
            ui_label, ui_url = f"Open llama-swap Web UI ({ep}/ui)", f"{url}/ui"
        elif "ollama" in eng:
            ui_label, ui_url = f"Open Ollama API ({ep}/api/tags)", f"{url}/api/tags"
        elif "vllm" in eng:
            ui_label, ui_url = f"Open vLLM Models ({ep}/v1/models)", f"{url}/v1/models"
        else:
            ui_label, ui_url = f"Open LLM Web UI ({ep})", url
        menu.addAction(ui_label, lambda u=ui_url: self._open_url(u))
        menu.addAction(f"Copy Endpoint ({ep})", lambda: self._copy_text(url))
        menu.addSeparator()
        menu.addAction("Set Local LLM API Key…", self.llm_api_key_requested.emit)
        menu.exec(self._llm_wrap.mapToGlobal(pos))
        menu.deleteLater()

    @staticmethod
    def _open_url(url: str) -> None:
        open_url(url.strip())

    @staticmethod
    def _copy_text(txt: str) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(txt)

    def set_sample_interval(self, seconds: float) -> None:
        self._scope.set_sample_interval(seconds)
        self._llm_scope.set_sample_interval(seconds)

    def update_gpu(self, g: GpuMetrics, llm: LlmMetrics | None = None, animate: bool = True) -> tuple[str, str | None]:
        """Update widgets and return (collapsed_header_summary, optional_alert_color)."""
        self._last_gpu = g
        self._last_llm = llm
        self._scope.push(g.util_gpu_pct, g.vram_pct)
        if llm is not None and llm.active:
            self._llm_scope.push(llm.tok_per_s, llm.prompt_tok_per_s)
        return self._render_gpu(g, llm, animate=animate)

    def _render_gpu(self, g: GpuMetrics, llm: LlmMetrics | None = None, animate: bool = True) -> tuple[str, str | None]:
        pal = self._palette

        # Core
        c_col = load_color(g.util_gpu_pct, pal)
        self._b_core.set_value(g.util_gpu_pct, color_start=pal.accent, color_end=c_col, animate=animate)
        self._v_core.setText(f"{g.util_gpu_pct:3.0f}%")
        set_style_cached(self._v_core, f"color: {c_col};")

        # VRAM — monochrome bright phosphor (warns only when near-full!)
        used_g = g.vram_used_mib / 1024.0
        tot_g = g.vram_total_mib / 1024.0
        free_g = g.vram_free_mib / 1024.0
        vpct = g.vram_pct
        v_norm = pal.text_primary if pal.id == "nothing-mono" else pal.accent2
        v_col = pal.hot if vpct >= 92 else (pal.warn if vpct >= 84 else v_norm)
        self._b_vram.set_value(vpct, color_start=pal.accent, color_end=v_col, animate=animate)
        self._v_vram.setText(f"{used_g:.1f}/{tot_g:.0f}G")
        set_style_cached(self._v_vram, f"color: {v_col};")

        # Power
        pwr_pct = 0.0
        if g.power_w is not None and g.power_limit_w and g.power_limit_w > 0:
            pwr_pct = min(100.0, (g.power_w / g.power_limit_w) * 100.0)
            self._v_pwr.setText(f"{g.power_w:.0f}/{g.power_limit_w:.0f}W")
        elif g.power_w is not None:
            self._v_pwr.setText(f"{g.power_w:.0f}W")
        else:
            self._v_pwr.setText("—")
        p_col = pal.hot if pwr_pct >= 94 else (pal.warn if pwr_pct >= 82 else pal.text_secondary)
        self._b_pwr.set_value(pwr_pct, color_start=pal.text_secondary, color_end=p_col, animate=animate)
        set_style_cached(self._v_pwr, f"color: {p_col};")

        # Active LLM / Game / Process banner — monochrome phosphor frame
        banner_txt = ""
        banner_col = pal.accent
        if g.processes:
            top = g.processes[0]
            extra = f" +{len(g.processes) - 1}" if len(g.processes) > 1 else ""
            tag = f"{top.tag} // " if top.tag else "PROC // "
            banner_txt = f"▶ {tag}{top.name.upper()} · {top.vram_mib / 1024.0:.1f} GiB{extra}"
            if top.tag == "LLM":
                banner_col = pal.accent2
            elif top.tag == "DCC":
                banner_col = pal.ok
            elif top.tag == "GAME":
                banner_col = pal.warn
            else:
                banner_col = pal.accent
        elif used_g >= 20.0:
            state = "INFERENCING" if g.util_gpu_pct >= 15.0 else "VRAM RESIDENT"
            banner_txt = f"▶ LLM // {state} · {used_g:.1f} GiB ({vpct:.0f}%)"
            banner_col = pal.accent2

        if banner_txt:
            self._banner.setText(banner_txt)
            set_style_cached(
                self._banner,
                f"color: {banner_col}; background: {hex_rgba(banner_col, 0.13)};"
                f"border-left: 3px solid {banner_col}; padding: 2px 6px;",
            )
            self._banner.setVisible(True)
        else:
            self._banner.setVisible(False)

        # Live Local-LLM Telemetry Sub-Strip (decode + prefill tok/s, peak, tokens, KV cache)
        if llm is not None and llm.active:
            self._last_llm_endpoint = llm.endpoint
            self._last_llm_engine = llm.engine
            if llm.status == "AUTH":
                ltxt = f"⚡ {llm.engine} · RMB → SET API KEY FOR TOK/S"
                lcol = pal.warn
            else:
                parts = [f"⚡ {llm.model or llm.engine}"]
                if llm.tok_per_s >= 0.1 or llm.requests_running > 0:
                    parts.append(f"{llm.tok_per_s:.1f} t/s")
                else:
                    parts.append(llm.status)
                if llm.kv_cache_pct is not None:
                    parts.append(f"KV {llm.kv_cache_pct:.0f}%")
                if llm.session_peak_tok_s >= 1.0:
                    parts.append(f"PK {llm.session_peak_tok_s:.0f}")
                elif llm.requests_running > 0 or llm.requests_waiting > 0:
                    q_s = f"+{llm.requests_waiting}Q" if llm.requests_waiting > 0 else ""
                    parts.append(f"{llm.requests_running}REQ{q_s}")
                ltxt = " · ".join(parts)
                lcol = pal.accent2 if llm.status == "INFERENCING" else pal.accent
            tok_tip = (
                f"Engine: {llm.engine} ({llm.endpoint})\n"
                f"Decode: {llm.tok_per_s:.1f} tok/s · Prefill: {llm.prompt_tok_per_s:.1f} tok/s\n"
                f"Session Peak: {llm.session_peak_tok_s:.1f} tok/s · Total: {llm.session_total_tokens:,} tok\n"
                "Right-click to open Web UI, copy endpoint, or set API key"
            )
            self._llm_wrap.setToolTip(tok_tip)
            self._llm_lbl.setText(ltxt)
            set_style_cached(self._llm_lbl, f"color: {lcol}; background: transparent;")
            set_style_cached(
                self._llm_wrap,
                f"QFrame {{ background: {hex_rgba(lcol, 0.11)}; border: 1px solid {hex_rgba(lcol, 0.45)}; }}",
            )
            self._llm_wrap.setVisible(True)
        else:
            self._llm_wrap.setVisible(False)

        bits = [f"FREE {free_g:.1f}G"]
        if g.clock_graphics_mhz:
            bits.append(f"CLK {g.clock_graphics_mhz}MHz")
        if g.fan_pct is not None:
            bits.append(f"FAN {g.fan_pct}%")
        bits.append(f"BUS {g.util_mem_pct:.0f}%")
        self._foot.setText(" · ".join(bits))

        t_str = f"{g.temp_c:.0f}°C" if g.temp_c is not None else "—"
        ps = f"{g.pstate} · " if g.pstate else ""
        summary = f"{ps}{t_str} · {g.util_gpu_pct:.0f}% · {used_g:.1f}/{tot_g:.0f}G"
        alert = pal.hot if (g.temp_c is not None and g.temp_c >= 80.0) else None
        return summary, alert

    def step_animation(self, dt: float, elapsed: float) -> bool:
        d = self._b_core.step_animation(dt, elapsed)
        d |= self._b_vram.step_animation(dt, elapsed)
        d |= self._b_pwr.step_animation(dt, elapsed)
        d |= self._scope.step_animation(dt, elapsed)
        if self._llm_wrap.isVisible():
            d |= self._llm_scope.step_animation(dt, elapsed)
        return d

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        bs = design.bar_style
        srad = min(6.0, float(design.card_radius) * 0.7)
        for lbl in (self._l_core, self._l_vram, self._l_pwr):
            lbl.setStyleSheet(f"color: {palette.text_muted};")
        self._foot.setStyleSheet(f"color: {palette.text_muted};")
        self._b_core.apply_theme(palette, bs)
        self._b_vram.apply_theme(palette, bs)
        self._b_pwr.apply_theme(palette, bs)
        self._scope.apply_theme(palette, srad)
        self._scope.set_colors(palette.accent, palette.accent2)
        self._llm_scope.apply_theme(palette, min(4.0, srad))
        self._llm_scope.set_colors(palette.accent2, palette.accent)
        if self._last_gpu is not None:
            self._render_gpu(self._last_gpu, self._last_llm, animate=False)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 2. CPU MODULE
# ==============================================================================


class CpuModuleBody(QWidget):
    """CPU CRT Load Scope + htop multi-column per-core bars / high-core heatmap / spectrum EQ."""

    view_mode_changed = pyqtSignal(str)

    def __init__(
        self,
        palette: ThemePalette,
        history_points: int = 48,
        view_mode: str = "htop",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._view_mode = view_mode if view_mode in ("htop", "heat", "eq") else "htop"
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        # Compact mode switcher (HTOP | HEAT | EQ) + live USR/SYS/IOW breakdown
        bar = QHBoxLayout()
        bar.setSpacing(3)
        self._mode_btns: dict[str, QPushButton] = {}
        for key, lbl, tip in (
            ("htop", "HTOP", "Multi-column htop per-core bars (USR / SYS / IOWait)"),
            ("heat", "HEAT", "High-density 2D core heatmap (scales up to 256+ threads)"),
            ("eq", "EQ", "Compact scope + spectrum equalizer"),
        ):
            b = QPushButton(lbl)
            b.setCheckable(True)
            b.setChecked(key == self._view_mode)
            b.setFixedHeight(18)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c, k=key: self.set_view_mode(k, emit_signal=True))
            self._mode_btns[key] = b
            bar.addWidget(b)
        bar.addStretch(1)
        self._split_lbl = QLabel("")
        self._split_lbl.setFont(mono_font(7, bold=True))
        self._split_lbl.setMinimumWidth(0)
        self._split_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bar.addWidget(self._split_lbl)
        lay.addLayout(bar)

        # Scope + EQ horizontal container (EQ mode uses both; HTOP/HEAT hides EQ and slims Scope)
        viz = QHBoxLayout()
        viz.setSpacing(6)
        self._scope = PhosphorScope(palette, max_points=history_points, height=26, max_val=100.0)
        self._eq = SpectrumEqualizer(palette, height=40)
        viz.addWidget(self._scope, 3)
        viz.addWidget(self._eq, 2)
        lay.addLayout(viz)

        # Adaptive htop multi-column bars / high-core heatmap (4T -> 256T+)
        self._matrix = HtopCoreMatrix(palette, mode="heat" if self._view_mode == "heat" else "htop", parent=self)
        lay.addWidget(self._matrix)

        self._meta = QLabel("")
        self._meta.setFont(mono_font(8))
        self._meta.setMinimumWidth(0)
        lay.addWidget(self._meta)

        self._sync_mode_visibility()
        self.apply_theme(palette)

    @property
    def view_mode(self) -> str:
        return self._view_mode

    def _sync_mode_visibility(self) -> None:
        is_eq = self._view_mode == "eq"
        self._eq.setVisible(is_eq)
        self._scope.setFixedHeight(40 if is_eq else 24)
        self._matrix.setVisible(not is_eq)
        if not is_eq:
            self._matrix.set_mode(self._view_mode)
        for k, b in self._mode_btns.items():
            b.setChecked(k == self._view_mode)
        self.updateGeometry()

    def set_view_mode(self, mode: str, emit_signal: bool = False) -> None:
        if mode not in ("htop", "heat", "eq"):
            return
        if mode == self._view_mode:
            for k, b in self._mode_btns.items():
                b.setChecked(k == mode)
            return
        self._view_mode = mode
        self._sync_mode_visibility()
        if emit_signal:
            self.view_mode_changed.emit(mode)

    def update_cpu(self, sys_snap: SystemSnapshot, animate: bool = True) -> tuple[str, str | None]:
        cpu = sys_snap.cpu
        pal = self._palette
        self._scope.push(cpu.util_total_pct)
        self._eq.set_cores(cpu.per_core_pct, animate=animate)

        splits = cpu.per_core_split if len(cpu.per_core_split) == len(cpu.per_core_pct) else [(v, 0.0, 0.0) for v in cpu.per_core_pct]
        self._matrix.set_cores(splits, animate=animate)

        busy_n = sum(1 for v in cpu.per_core_pct if v >= 35.0)
        n_tot = len(cpu.per_core_pct) or cpu.cores_logical
        iow_s = f" W{cpu.util_iowait_pct:.0f}%" if cpu.util_iowait_pct >= 0.5 else ""
        self._split_lbl.setText(f"U{cpu.util_user_pct:.0f}% S{cpu.util_sys_pct:.0f}%{iow_s} · {busy_n}/{n_tot} BUSY")

        bits = [f"LOAD {cpu.load_1m:.2f} {cpu.load_5m:.2f} {cpu.load_15m:.2f}"]
        if cpu.temp_c is not None:
            bits.append(f"TCTL {cpu.temp_c:.0f}°C")
        if cpu.ccd_temp_c is not None:
            bits.append(f"CCD {cpu.ccd_temp_c:.0f}°C")
        bits.append(f"{n_tot}T @ {cpu.freq_ghz:.2f}GHz")
        self._meta.setText(" · ".join(bits))

        t_str = f"{cpu.temp_c:.0f}°C · " if cpu.temp_c is not None else ""
        summary = f"{t_str}{cpu.util_total_pct:.0f}% · {cpu.freq_ghz:.2f} GHz"
        alert = pal.hot if (cpu.temp_c is not None and cpu.temp_c >= 85.0) else None
        return summary, alert

    def step_animation(self, dt: float, elapsed: float) -> bool:
        d = self._scope.step_animation(dt, elapsed)
        if self._eq.isVisible():
            d |= self._eq.step_animation(dt, elapsed)
        if self._matrix.isVisible():
            d |= self._matrix.step_animation(dt, elapsed)
        return d

    def set_sample_interval(self, seconds: float) -> None:
        self._scope.set_sample_interval(seconds)

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        srad = min(6.0, float(design.card_radius) * 0.7)
        self._meta.setStyleSheet(f"color: {palette.text_muted};")
        self._split_lbl.setStyleSheet(f"color: {palette.text_secondary}; background: transparent;")
        self._scope.apply_theme(palette, srad)
        self._scope.set_colors(palette.accent, palette.accent2)
        self._eq.apply_theme(
            palette,
            srad,
            smooth_bars=(design.id == "cyberdeck"),
            dot_mode=(design.id == "dotmatrix"),
        )
        self._matrix.apply_design_and_theme(design, palette)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 3. THERMALS & FANS MODULE (auto-generated from real hwmon channels)
# ==============================================================================


class ThermalsModuleBody(QWidget):
    """Dynamic grid of all real hwmon temperature channels & active fan RPMs."""

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._last_avail_gib: float | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(3)
        self._row_sig: tuple = ()
        self._cells: list[tuple[QLabel, QLabel]] = []
        self._last_sys_snap: SystemSnapshot | None = None

    def update_thermals(self, sys_snap: SystemSnapshot) -> tuple[str, str | None]:
        self._last_sys_snap = sys_snap
        pal = self._palette
        rows: list[tuple[str, str, str]] = []

        # Key curated sensors (CPU, NVMe, NIC, Board peak, Fans)
        for t in sys_snap.temps:
            if t.category == "cpu":
                rows.append((f"CPU {t.label.upper()}", f"{t.temp_c:.0f}°C", thermal_color(t.temp_c, pal, 72, 85)))
            elif t.category == "nvme":
                rows.append((t.label.upper(), f"{t.temp_c:.0f}°C", thermal_color(t.temp_c, pal, 58, 70)))
            elif t.category == "nic":
                rows.append(("NIC", f"{t.temp_c:.0f}°C", thermal_color(t.temp_c, pal, 65, 80)))

        board_t = [t.temp_c for t in sys_snap.temps if t.category == "board"]
        if board_t:
            mx = max(board_t)
            rows.append(("BOARD MAX", f"{mx:.0f}°C", thermal_color(mx, pal, 68, 82)))

        for f in sys_snap.fans:
            rows.append((f.label.upper(), f"{f.rpm} RPM", pal.accent))

        sig = tuple(r[0] for r in rows)
        if sig != self._row_sig:
            self._row_sig = sig
            while self._grid.count():
                it = self._grid.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
            self._cells.clear()
            for idx, (k, _v, _c) in enumerate(rows):
                r = idx // 2
                c_off = (idx % 2) * 2
                lk = QLabel(k)
                lk.setFont(mono_font(8))
                lv = QLabel("")
                lv.setFont(mono_font(8, bold=True))
                lv.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self._grid.addWidget(lk, r, c_off)
                self._grid.addWidget(lv, r, c_off + 1)
                self._grid.setColumnStretch(c_off, 1)
                self._cells.append((lk, lv))

        for (lk, lv), (_k, val, col) in zip(self._cells, rows):
            set_style_cached(lk, f"color: {pal.text_muted};")
            lv.setText(val)
            set_style_cached(lv, f"color: {col};")

        bits: list[str] = []
        if sys_snap.cpu.temp_c is not None:
            bits.append(f"CPU {sys_snap.cpu.temp_c:.0f}°")
        if board_t:
            bits.append(f"BRD {max(board_t):.0f}°")
        if sys_snap.fans:
            bits.append(f"{len(sys_snap.fans)} FAN" + ("S" if len(sys_snap.fans) != 1 else ""))
        return " · ".join(bits) or "NOMINAL", None

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        if self._last_sys_snap is not None:
            self.update_thermals(self._last_sys_snap)
        else:
            for lk, _lv in self._cells:
                set_style_cached(lk, f"color: {palette.text_muted};")

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 4. MEMORY & SWAP MODULE
# ==============================================================================


class MemoryModuleBody(QWidget):
    """Phosphor segmented memory array + strict Free/Available/Cache/Swap telemetry."""

    def __init__(self, palette: ThemePalette, has_swap: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._last_avail_gib: float | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        top = QHBoxLayout()
        self._used = QLabel("0.0 / 0.0 GiB")
        self._used.setFont(mono_font(9, bold=True))
        self._avail = QLabel("AVAIL —")
        self._avail.setFont(mono_font(9, bold=True))
        top.addWidget(self._used)
        top.addStretch(1)
        top.addWidget(self._avail)
        lay.addLayout(top)

        self._bar = SegmentedMemBar(palette, height=9)
        lay.addWidget(self._bar)

        self._breakdown = QLabel("")
        self._breakdown.setFont(mono_font(8))
        lay.addWidget(self._breakdown)

        self._swap_wrap = QWidget()
        sw_lay = QHBoxLayout(self._swap_wrap)
        sw_lay.setContentsMargins(0, 1, 0, 0)
        sw_lay.setSpacing(6)
        self._sw_lbl = QLabel("SWAP")
        self._sw_lbl.setFont(mono_font(8, bold=True))
        self._sw_bar = PhosphorBar(palette, height=6, segments=20)
        self._sw_val = QLabel("0/0G")
        self._sw_val.setFont(mono_font(8))
        sw_lay.addWidget(self._sw_lbl)
        sw_lay.addWidget(self._sw_bar, 1)
        sw_lay.addWidget(self._sw_val)
        self._swap_wrap.setVisible(has_swap)
        lay.addWidget(self._swap_wrap)

        self.apply_theme(palette)

    def update_memory(self, sys_snap: SystemSnapshot, animate: bool = True) -> tuple[str, str | None]:
        mem = sys_snap.memory
        pal = self._palette

        self._used.setText(f"USED {mem.used_app_gib:.1f} / {mem.total_gib:.1f} GiB ({mem.used_pct:.0f}%)")
        self._last_avail_gib = mem.available_gib
        av_col = pal.hot if mem.available_gib < 4.0 else (pal.warn if mem.available_gib < 10.0 else pal.ok)
        self._avail.setText(f"AVAIL {mem.available_gib:.1f} GiB")
        set_style_cached(self._avail, f"color: {av_col};")

        self._bar.set_values(mem.used_pct, mem.cache_pct, animate=animate)
        self._breakdown.setText(
            f"CACHE {mem.cached_gib:.1f}G · FREE {mem.free_strict_gib:.1f}G · SHM {mem.shared_gib:.1f}G"
        )

        if mem.swap_total_gib > 0.05:
            self._swap_wrap.setVisible(True)
            s_col = pal.hot if mem.swap_pct >= 75 else (pal.warn if mem.swap_pct >= 40 else pal.accent2)
            self._sw_bar.set_value(mem.swap_pct, color_start=pal.accent2, color_end=s_col, animate=animate)
            self._sw_val.setText(f"{mem.swap_used_gib:.1f}/{mem.swap_total_gib:.0f}G")
        else:
            self._swap_wrap.setVisible(False)

        summary = f"{mem.used_app_gib:.1f}/{mem.total_gib:.0f}G · {mem.available_gib:.1f}G AVAIL"
        alert = pal.hot if mem.available_gib < 4.0 else None
        return summary, alert

    def step_animation(self, dt: float, elapsed: float) -> bool:
        d = self._bar.step_animation(dt, elapsed)
        if self._swap_wrap.isVisible():
            d |= self._sw_bar.step_animation(dt, elapsed)
        return d

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        bs = design.bar_style
        self._used.setStyleSheet(f"color: {palette.text_primary};")
        self._breakdown.setStyleSheet(f"color: {palette.text_muted};")
        self._sw_lbl.setStyleSheet(f"color: {palette.text_muted};")
        self._sw_val.setStyleSheet(f"color: {palette.text_secondary};")
        self._bar.apply_theme(palette, bs)
        self._sw_bar.apply_theme(palette, bs)
        if self._last_avail_gib is not None:
            av_col = palette.hot if self._last_avail_gib < 4.0 else (palette.warn if self._last_avail_gib < 10.0 else palette.ok)
            set_style_cached(self._avail, f"color: {av_col};")

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 5. BATTERY MODULE (auto-generated only on laptops)
# ==============================================================================


class BatteryModuleBody(QWidget):
    """Auto-detected laptop battery telemetry from /sys/class/power_supply/BAT*."""

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._last_avail_gib: float | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self._bar = PhosphorBar(palette, height=8, segments=22)
        self._info = QLabel("")
        self._info.setFont(mono_font(8))
        lay.addWidget(self._bar)
        lay.addWidget(self._info)
        self.apply_theme(palette)

    def update_battery(self, animate: bool = True) -> tuple[str, str | None]:
        pal = self._palette
        bats = sorted(glob.glob("/sys/class/power_supply/BAT*"))
        if bats:
            caps: list[float] = []
            statuses: list[str] = []
            names: list[str] = []
            weighted_now = 0.0
            weighted_full = 0.0
            can_weight = True
            for bpath in bats:
                bdir = Path(bpath)
                cap_v = _read_float_sysfs(bdir / "capacity")
                if cap_v is None:
                    continue
                cap_v = max(0.0, min(100.0, cap_v))
                caps.append(cap_v)
                names.append(bdir.name)
                try:
                    st = (bdir / "status").read_text(encoding="utf-8", errors="ignore").strip().upper()
                except OSError:
                    st = "UNKNOWN"
                if st:
                    statuses.append(st)
                e_now = _read_float_sysfs(bdir / "energy_now")
                e_full = _read_float_sysfs(bdir / "energy_full")
                if e_now is None or e_full is None:
                    e_now = _read_float_sysfs(bdir / "charge_now")
                    e_full = _read_float_sysfs(bdir / "charge_full")
                if e_now is not None and e_full is not None and e_full > 0.0:
                    weighted_now += max(0.0, e_now)
                    weighted_full += e_full
                else:
                    can_weight = False
            if caps:
                cap = (
                    max(0.0, min(100.0, (weighted_now / weighted_full) * 100.0))
                    if (can_weight and weighted_full > 0.0)
                    else (sum(caps) / len(caps))
                )
                if "CHARGING" in statuses:
                    status = "CHARGING"
                elif "DISCHARGING" in statuses:
                    status = "DISCHARGING"
                elif statuses and all(s == "FULL" for s in statuses):
                    status = "FULL"
                else:
                    status = next((s for s in statuses if s != "UNKNOWN"), "UNKNOWN")
                col = pal.hot if cap <= 15 else (pal.warn if cap <= 30 else pal.ok)
                self._bar.set_value(cap, color_start=pal.accent, color_end=col, animate=animate)
                label_name = names[0] if len(names) == 1 else f"{len(names)} BATS"
                self._info.setText(f"{label_name} · {status} · {cap:.0f}%")
                return f"{cap:.0f}% · {status}", (pal.hot if cap <= 15 else None)

        try:
            import psutil

            bat = psutil.sensors_battery()
            if bat is not None:
                cap = max(0.0, min(100.0, float(bat.percent)))
                status = "CHARGING" if bat.power_plugged else "DISCHARGING"
                col = pal.hot if cap <= 15 else (pal.warn if cap <= 30 else pal.ok)
                self._bar.set_value(cap, color_start=pal.accent, color_end=col, animate=animate)
                self._info.setText(f"BATTERY · {status} · {cap:.0f}%")
                return f"{cap:.0f}% · {status}", (pal.hot if cap <= 15 else None)
        except Exception as exc:
            _LOG.debug("psutil.sensors_battery failed: %s", exc)
        return "NO BATTERY", None

    def step_animation(self, dt: float, elapsed: float) -> bool:
        return self._bar.step_animation(dt, elapsed)

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        self._bar.apply_theme(palette, design.bar_style)
        self._info.setStyleSheet(f"color: {palette.text_secondary};")

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 6. STORAGE & LIVE IOPS MODULE
# ==============================================================================


class _MountRow(QFrame):
    clicked = pyqtSignal(str)

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._mp = "/"
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 1)
        lay.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(6)
        self._lbl_mp = QLabel("/")
        self._lbl_mp.setFont(mono_font(8, bold=True))
        self._lbl_fs = QLabel("")
        self._lbl_fs.setFont(mono_font(8))
        self._lbl_u = QLabel("")
        self._lbl_u.setFont(mono_font(8))
        self._lbl_f = QLabel("")
        self._lbl_f.setFont(mono_font(8, bold=True))
        top.addWidget(self._lbl_mp)
        top.addWidget(self._lbl_fs)
        top.addStretch(1)
        top.addWidget(self._lbl_u)
        top.addWidget(self._lbl_f)
        lay.addLayout(top)

        self._bar = PhosphorBar(palette, height=6, segments=24)
        lay.addWidget(self._bar)
        self.apply_theme(palette)

    def update_mount(self, m: MountMetrics, animate: bool = True) -> None:
        self._mp = m.mountpoint
        self._lbl_mp.setText(m.mountpoint)
        self._lbl_fs.setText(f"[{m.fstype}]")
        self._lbl_u.setText(f"{m.used_gib:.0f}/{m.total_gib:.0f}G")
        self._lbl_f.setText(f"{m.free_gib:.0f}G FREE")
        col = self._palette.hot if m.used_pct >= 90 else (self._palette.warn if m.used_pct >= 78 else self._palette.accent)
        set_style_cached(self._lbl_f, f"color: {self._palette.ok if m.used_pct < 78 else col};")
        self._bar.set_value(m.used_pct, color_start=self._palette.accent, color_end=col, animate=animate)
        self.setToolTip(f"{m.device} -> {m.mountpoint} (click to inspect folders)")

    def step_animation(self, dt: float, elapsed: float) -> bool:
        return self._bar.step_animation(dt, elapsed)

    def apply_theme(self, palette: ThemePalette, bar_style: str | None = None) -> None:
        self._palette = palette
        self._lbl_mp.setStyleSheet(f"color: {palette.text_primary};")
        self._lbl_fs.setStyleSheet(f"color: {palette.text_muted};")
        self._lbl_u.setStyleSheet(f"color: {palette.text_secondary};")
        self._bar.apply_theme(palette, bar_style)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit(self._mp)
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class StorageIoModuleBody(QWidget):
    """Live physical disk IOPS CRT scope + NVMe temps + clickable mounted volume bars."""

    mount_clicked = pyqtSignal(str)

    def __init__(self, palette: ThemePalette, history_points: int = 48, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._bar_style = "blocks"
        self._last_sto: StorageSnapshot | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._disk_rows: list[tuple[QLabel, QLabel, QLabel]] = []
        self._mount_rows: list[_MountRow] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)
        self._r_iops = QLabel("R 0 IOPS")
        self._r_iops.setFont(mono_font(8, bold=True))
        self._w_iops = QLabel("W 0 IOPS")
        self._w_iops.setFont(mono_font(8, bold=True))
        self._tput = QLabel("0.0 MB/s")
        self._tput.setFont(mono_font(8))
        top.addWidget(self._r_iops)
        top.addWidget(self._w_iops)
        top.addStretch(1)
        top.addWidget(self._tput)
        lay.addLayout(top)

        self._scope = PhosphorScope(
            palette, max_points=history_points, height=28, max_val=None,
            color1=palette.accent, color2=palette.accent2, unit=" IOPS",
        )
        lay.addWidget(self._scope)

        self._dgrid = QGridLayout()
        self._dgrid.setContentsMargins(0, 1, 0, 1)
        self._dgrid.setHorizontalSpacing(6)
        self._dgrid.setVerticalSpacing(2)
        lay.addLayout(self._dgrid)

        self._mwrap = QVBoxLayout()
        self._mwrap.setSpacing(3)
        lay.addLayout(self._mwrap)
        self.apply_theme(palette)

    def update_storage(self, sto: StorageSnapshot, animate: bool = True) -> tuple[str, str | None]:
        self._last_sto = sto
        self._scope.push(sto.total_read_iops, sto.total_write_iops)
        return self._render_storage(sto, animate=animate)

    def _render_storage(self, sto: StorageSnapshot, animate: bool = True) -> tuple[str, str | None]:
        pal = self._palette
        tot_iops = sto.total_read_iops + sto.total_write_iops
        self._r_iops.setText(f"R {sto.total_read_iops:5.0f} IOPS")
        self._w_iops.setText(f"W {sto.total_write_iops:5.0f} IOPS")
        self._tput.setText(f"R {sto.total_read_mb_s:.1f} · W {sto.total_write_mb_s:.1f} MB/s")

        # Physical disks
        if len(self._disk_rows) != len(sto.disks):
            while self._dgrid.count():
                it = self._dgrid.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
            self._disk_rows.clear()
            for r in range(len(sto.disks)):
                l1 = QLabel("")
                l1.setFont(mono_font(8, bold=True))
                l2 = QLabel("")
                l2.setFont(mono_font(8))
                l2.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                l3 = QLabel("")
                l3.setFont(mono_font(8, bold=True))
                l3.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self._dgrid.addWidget(l1, r, 0)
                self._dgrid.addWidget(l2, r, 1)
                self._dgrid.addWidget(l3, r, 2)
                self._dgrid.setColumnStretch(0, 2)
                self._dgrid.setColumnStretch(1, 2)
                self._disk_rows.append((l1, l2, l3))

        for (l1, l2, l3), d in zip(self._disk_rows, sto.disks):
            m = "990 PRO" if "990 PRO" in d.model else d.model.replace("Samsung SSD ", "")[:16]
            l1.setText(f"{d.device} · {m}")
            set_style_cached(l1, f"color: {pal.text_secondary};")
            l2.setText(f"{d.total_iops:5.0f} IOPS · {d.total_mb_s:4.1f}M/s")
            set_style_cached(l2, f"color: {pal.accent if d.total_iops >= 120 else pal.text_muted};")
            if d.temp_c is not None:
                l3.setText(f"{d.temp_c:.0f}°C")
                set_style_cached(l3, f"color: {thermal_color(d.temp_c, pal, 58, 70)};")
            else:
                l3.setText("")

        # Mounts
        mounts = sto.mounts[:4]
        while len(self._mount_rows) < len(mounts):
            row = _MountRow(pal)
            row.apply_theme(pal, self._bar_style)
            row.clicked.connect(self.mount_clicked.emit)
            self._mount_rows.append(row)
            self._mwrap.addWidget(row)
        while len(self._mount_rows) > len(mounts):
            row = self._mount_rows.pop()
            self._mwrap.removeWidget(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()
        for row, m in zip(self._mount_rows, mounts):
            row.update_mount(m, animate=animate)

        tot_free = sum(m.free_gib for m in sto.mounts)
        drv = f"{len(sto.disks)} DRV" if sto.disks else "VOLS"
        summary = f"{drv} · {tot_iops:.0f} IOPS · {tot_free:.0f}G FREE"
        return summary, None

    def step_animation(self, dt: float, elapsed: float) -> bool:
        d = self._scope.step_animation(dt, elapsed)
        for r in self._mount_rows:
            d |= r.step_animation(dt, elapsed)
        return d

    def set_sample_interval(self, seconds: float) -> None:
        self._scope.set_sample_interval(seconds)

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        self._bar_style = design.bar_style
        srad = min(6.0, float(design.card_radius) * 0.7)
        self._r_iops.setStyleSheet(f"color: {palette.accent};")
        self._w_iops.setStyleSheet(f"color: {palette.accent2};")
        self._tput.setStyleSheet(f"color: {palette.text_muted};")
        self._scope.apply_theme(palette, srad)
        self._scope.set_colors(palette.accent, palette.accent2)
        for r in self._mount_rows:
            r.apply_theme(palette, design.bar_style)
        if self._last_sto is not None:
            self._render_storage(self._last_sto, animate=False)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 6B. NETWORK RX/TX & LOCAL SERVICES MODULE (auto-generated)
# ==============================================================================


class NetworkModuleBody(QWidget):
    """Live NIC RX/TX Mbps CRT oscilloscope + local listening service badges."""

    def __init__(self, palette: ThemePalette, history_points: int = 48, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._svc_sig: tuple = ()
        self._svc_tags: list[tuple[StatusTag, str]] = []
        self._empty_svc_lbl: QLabel | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)
        self._rx_lbl = QLabel("↓ 0.0 Mb/s")
        self._rx_lbl.setFont(mono_font(8, bold=True))
        self._tx_lbl = QLabel("↑ 0.0 Mb/s")
        self._tx_lbl.setFont(mono_font(8, bold=True))
        self._nic_lbl = QLabel("")
        self._nic_lbl.setFont(mono_font(8))
        top.addWidget(self._rx_lbl)
        top.addWidget(self._tx_lbl)
        top.addStretch(1)
        top.addWidget(self._nic_lbl)
        lay.addLayout(top)

        self._scope = PhosphorScope(
            palette, max_points=history_points, height=28, max_val=None,
            color1=palette.accent, color2=palette.accent2, unit="Mb/s",
        )
        lay.addWidget(self._scope)

        self._svc_wrap = QWidget()
        self._svc_wrap.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._svc_wrap.setMinimumHeight(20)
        self._svc_lay = QHBoxLayout(self._svc_wrap)
        self._svc_lay.setContentsMargins(0, 1, 0, 0)
        self._svc_lay.setSpacing(4)
        self._svc_lay.addStretch(1)
        lay.addWidget(self._svc_wrap)

        self.apply_theme(palette)

    def set_sample_interval(self, seconds: float) -> None:
        self._scope.set_sample_interval(seconds)

    def update_network(self, net: NetworkSnapshot, animate: bool = True) -> tuple[str, str | None]:
        pal = self._palette
        self._rx_lbl.setText(f"↓ {net.total_rx_mbps:5.1f} Mb/s")
        self._tx_lbl.setText(f"↑ {net.total_tx_mbps:5.1f} Mb/s")
        self._scope.push(net.total_rx_mbps, net.total_tx_mbps)

        primary = net.interfaces[0] if net.interfaces else None
        if primary is not None:
            spd = ""
            if primary.link_mbps:
                spd = f" · {primary.link_mbps / 1000.0:.1f}G" if primary.link_mbps >= 1000 else f" · {primary.link_mbps}M"
            self._nic_lbl.setText(f"{primary.name}{spd}")
        else:
            self._nic_lbl.setText("NO NIC")

        # Update local listening service badges only when list changes
        sig = tuple((s.port, s.label, s.category) for s in net.services)
        if sig != self._svc_sig:
            self._svc_sig = sig
            self._svc_tags.clear()
            self._empty_svc_lbl = None
            while self._svc_lay.count():
                it = self._svc_lay.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
            if not net.services:
                empty = QLabel("NO KNOWN LOCAL SERVICES LISTENING")
                empty.setFont(mono_font(7))
                set_style_cached(empty, f"color: {pal.text_muted}; background: transparent;")
                self._empty_svc_lbl = empty
                self._svc_lay.addWidget(empty)
            else:
                for svc in net.services[:5]:
                    col = pal.accent2 if svc.category == "LLM" else (pal.accent if svc.category in ("DEV", "WEB") else pal.text_secondary)
                    tag = StatusTag(f":{svc.port} {svc.label}", col)
                    tag.setToolTip(f"Listening on {svc.addr}:{svc.port} [{svc.category}]")
                    self._svc_tags.append((tag, svc.category))
                    self._svc_lay.addWidget(tag)
                if len(net.services) > 5:
                    more = StatusTag(f"+{len(net.services) - 5}", pal.text_muted)
                    more.setToolTip("\n".join(f"{s.addr}:{s.port} {s.label}" for s in net.services[5:]))
                    self._svc_tags.append((more, "MORE"))
                    self._svc_lay.addWidget(more)
            self._svc_lay.addStretch(1)

        if_tag = primary.name if primary else "NET"
        svc_tag = f" · {len(net.services)} SVC" if net.services else ""
        summary = f"{if_tag} · ↓{net.total_rx_mbps:.1f} ↑{net.total_tx_mbps:.1f}M{svc_tag}"
        return summary, None

    def step_animation(self, dt: float, elapsed: float) -> bool:
        return self._scope.step_animation(dt, elapsed)

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        srad = min(6.0, float(design.card_radius) * 0.7)
        self._rx_lbl.setStyleSheet(f"color: {palette.accent};")
        self._tx_lbl.setStyleSheet(f"color: {palette.accent2};")
        self._nic_lbl.setStyleSheet(f"color: {palette.text_muted};")
        self._scope.apply_theme(palette, srad)
        self._scope.set_colors(palette.accent, palette.accent2)
        if self._empty_svc_lbl is not None:
            set_style_cached(self._empty_svc_lbl, f"color: {palette.text_muted}; background: transparent;")
        for tag, cat in self._svc_tags:
            if cat == "LLM":
                col = palette.accent2
            elif cat in ("DEV", "WEB"):
                col = palette.accent
            elif cat == "MORE":
                col = palette.text_muted
            else:
                col = palette.text_secondary
            tag.set_tag_color(col)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 6C. TOP PROCESSES & VFX/3D DCC PIPELINE MODULE (Nuke, Houdini, Unreal, etc.)
# ==============================================================================


class _ProcRow(QFrame):
    """Single live process row with proportional bar & safe right-click PID / SIGTERM actions."""

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._entry: TopProcessEntry | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 1, 2, 1)
        lay.setSpacing(5)

        self._tag = StatusTag("", palette.accent)
        self._tag.setVisible(False)
        self._name = QLabel("")
        self._name.setFont(mono_font(8, bold=True))
        self._name.setFixedWidth(108)
        self._bar = PhosphorBar(palette, height=6, segments=14)
        self._val = QLabel("")
        self._val.setFont(mono_font(8, bold=True))
        self._val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._val.setFixedWidth(56)

        lay.addWidget(self._tag)
        lay.addWidget(self._name)
        lay.addWidget(self._bar, 1)
        lay.addWidget(self._val)
        self.apply_theme(palette)

    def update_row(self, entry: TopProcessEntry, mode: str, max_val: float, animate: bool = True) -> None:
        self._entry = entry
        pal = self._palette

        if entry.tag:
            tcol = pal.ok if entry.tag == "DCC" else (pal.accent2 if entry.tag == "LLM" else pal.warn)
            self._tag.setText(entry.tag)
            self._tag.set_tag_color(tcol)
            self._tag.setVisible(True)
        else:
            self._tag.setVisible(False)

        self._name.setText(entry.name[:16])
        if mode == "ram":
            v = entry.ram_gib
            txt = f"{v:.1f}G" if v >= 1.0 else f"{v * 1024:.0f}M"
            pct = (v / max(0.1, max_val)) * 100.0
            col = pal.hot if v >= 16.0 else (pal.warn if v >= 8.0 else pal.accent)
        elif mode == "cpu":
            v = entry.cpu_pct
            txt = f"{v:4.1f}%"
            pct = min(100.0, v)
            col = load_color(v, pal)
        else:  # vram
            v = entry.vram_mib / 1024.0
            txt = f"{v:.1f}G" if v >= 1.0 else f"{entry.vram_mib:.0f}M"
            pct = (entry.vram_mib / max(1.0, max_val)) * 100.0
            col = pal.accent2

        self._val.setText(txt)
        set_style_cached(self._val, f"color: {col};")
        self._bar.set_value(pct, color_start=pal.accent, color_end=col, animate=animate)
        self.setToolTip(
            f"{entry.name} (PID {entry.pid})\n"
            f"RAM: {entry.ram_gib:.2f} GiB · CPU: {entry.cpu_pct:.1f}% · VRAM: {entry.vram_mib / 1024.0:.2f} GiB\n"
            f"{entry.cmd_short}\nRight-click for PID / Copy / Terminate"
        )

    def step_animation(self, dt: float, elapsed: float) -> bool:
        return self._bar.step_animation(dt, elapsed)

    def apply_theme(self, palette: ThemePalette, bar_style: str | None = None) -> None:
        self._palette = palette
        self._name.setStyleSheet(f"color: {palette.text_primary};")
        self._bar.apply_theme(palette, bar_style)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton and self._entry is not None:
            if self.rect().contains(event.position().toPoint()):
                e = self._entry
                menu = QMenu(self)
                menu.addAction(f"Copy PID ({e.pid})", lambda: self._copy(str(e.pid)))
                menu.addAction("Copy Command", lambda: self._copy(e.cmd_short))
                menu.addSeparator()
                menu.addAction(f"Terminate {e.name} (SIGTERM)…", lambda: self._confirm_kill(e))
                menu.exec(event.globalPosition().toPoint())
                menu.deleteLater()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    @staticmethod
    def _copy(text: str) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(text)

    def _confirm_kill(self, entry: TopProcessEntry) -> None:
        if entry.pid <= 1 or entry.pid == os.getpid():
            QMessageBox.warning(self, "Protected Process", f"Refusing to terminate protected PID {entry.pid}.")
            return
        ans = QMessageBox.question(
            self,
            "Terminate Process",
            f"Send SIGTERM to {entry.name} (PID {entry.pid})?\n\n{entry.cmd_short}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if ans == QMessageBox.StandardButton.Yes:
            # Guard against PID reuse while the confirmation dialog was open; fail CLOSED on inspection errors.
            try:
                import psutil

                proc = psutil.Process(entry.pid)
                exp_ct = float(getattr(entry, "create_time", 0.0) or 0.0)
                if exp_ct > 0.0:
                    live_ct = float(proc.create_time())
                    if abs(live_ct - exp_ct) >= 1.0:
                        QMessageBox.warning(
                            self,
                            "Process Changed",
                            f"PID {entry.pid} start time changed (PID reused); aborting SIGTERM.",
                        )
                        return
                live_name = (proc.name() or "").strip().lower()
                try:
                    live_argv = [str(a) for a in (proc.cmdline() or []) if a]
                except psutil.AccessDenied:
                    live_argv = []
            except (psutil.Error, OSError) as exc:
                QMessageBox.warning(self, "Terminate Failed", f"Could not verify PID {entry.pid}: {exc}")
                return

            live_exe = os.path.basename(live_argv[0]).lower() if live_argv else ""
            live_cmd = " ".join(live_argv).lower() if live_argv else live_name
            exp_name = entry.name.strip().lower()
            exp_cmd = entry.cmd_short.strip().lower()
            exp_parts = exp_cmd.split() if exp_cmd else []
            exp_exe = os.path.basename(exp_parts[0]).lower() if exp_parts else ""

            def _strip_exe(s: str) -> str:
                return s[:-4] if s.endswith(".exe") else s

            exp_base = _strip_exe(exp_exe)
            live_base = _strip_exe(live_exe)
            live_name_base = _strip_exe(live_name)
            interp_names = {"python", "python3", "bash", "sh", "zsh", "dash", "env", "node", "ruby", "perl", "wine", "wine64"}
            is_interp = exp_base in interp_names or exp_base.startswith("python3.")

            if is_interp and exp_cmd:
                matches = bool(
                    live_cmd == exp_cmd
                    or live_cmd.startswith(exp_cmd + " ")
                    or (len(exp_cmd) >= 40 and live_cmd.startswith(exp_cmd))
                )
            else:
                matches = bool(
                    (live_name and live_name == exp_name)
                    or (exp_base and (exp_base == live_name_base or exp_base == live_base))
                    or (exp_cmd and (live_cmd == exp_cmd or live_cmd.startswith(exp_cmd + " ")))
                )
            if not matches:
                QMessageBox.warning(
                    self,
                    "Process Changed",
                    f"PID {entry.pid} is now '{live_name}' instead of '{entry.name}'; aborting SIGTERM.",
                )
                return
            try:
                if IS_WINDOWS:
                    proc.terminate()
                else:
                    os.kill(entry.pid, signal.SIGTERM)
            except (psutil.Error, OSError) as exc:
                QMessageBox.warning(self, "Terminate Failed", f"Could not signal PID {entry.pid}: {exc}")


class TopProcessesDccModuleBody(QWidget):
    """Collapsible Top Processes (RAM/CPU/VRAM) + Active VFX/3D DCC Pipeline & Scratch Cache monitor."""

    reclaim_requested = pyqtSignal()

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._bar_style = "blocks"
        self._mode = "ram"  # "ram" | "cpu" | "vram"
        self._last_snap: ProcessDccSnapshot | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        self._dcc_bar = QLabel("")
        self._dcc_bar.setFont(mono_font(8, bold=True))
        self._dcc_bar.setMinimumWidth(0)
        self._dcc_bar.setFixedHeight(20)
        self._dcc_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._dcc_bar.setVisible(False)
        lay.addWidget(self._dcc_bar)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        self._btns: dict[str, QPushButton] = {}
        for key, lbl in (("ram", "RAM"), ("cpu", "CPU"), ("vram", "VRAM")):
            b = QPushButton(lbl)
            b.setCheckable(True)
            b.setChecked(key == self._mode)
            b.setFixedHeight(19)
            b.clicked.connect(lambda _c, k=key: self.set_sort_mode(k))
            self._btns[key] = b
            ctrl.addWidget(b)
        ctrl.addStretch(1)
        self._shader_tag = StatusTag("", palette.warn)
        self._shader_tag.setVisible(False)
        ctrl.addWidget(self._shader_tag)
        lay.addLayout(ctrl)

        self._rows: list[_ProcRow] = []
        for _ in range(6):
            row = _ProcRow(palette, self)
            row.setVisible(False)
            self._rows.append(row)
            lay.addWidget(row)

        self._empty_lbl = QLabel("No active processes in this category.")
        self._empty_lbl.setFont(mono_font(8))
        self._empty_lbl.setVisible(False)
        lay.addWidget(self._empty_lbl)

        self._cache_btn = QPushButton("")
        self._cache_btn.setFixedHeight(20)
        self._cache_btn.setMinimumWidth(0)
        self._cache_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._cache_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cache_btn.setToolTip("Click to open Disk Breakdown → RECLAIM Advisor for DCC caches")
        self._cache_btn.clicked.connect(self.reclaim_requested.emit)
        self._cache_btn.setVisible(False)
        lay.addWidget(self._cache_btn)

        self.apply_theme(palette)

    def set_sort_mode(self, mode: str) -> None:
        if mode not in ("ram", "cpu", "vram"):
            return
        self._mode = mode
        for k, b in self._btns.items():
            b.setChecked(k == mode)
        if self._last_snap is not None:
            self._render_rows(self._last_snap, animate=False)

    def _render_rows(self, snap: ProcessDccSnapshot, animate: bool = True) -> None:
        src = snap.top_ram if self._mode == "ram" else (snap.top_cpu if self._mode == "cpu" else snap.top_vram)
        items = src[: len(self._rows)]
        max_v = 1.0
        if items:
            if self._mode == "ram":
                max_v = max(e.ram_gib for e in items) or 1.0
            elif self._mode == "cpu":
                max_v = 100.0
            else:
                max_v = max(e.vram_mib for e in items) or 1.0

        for idx, row in enumerate(self._rows):
            if idx < len(items):
                row.update_row(items[idx], self._mode, max_v, animate=animate)
                row.setVisible(True)
            else:
                row.setVisible(False)
        self._empty_lbl.setVisible(len(items) == 0)

    def update_processes(self, snap: ProcessDccSnapshot, animate: bool = True) -> tuple[str, str | None]:
        self._last_snap = snap
        pal = self._palette

        if snap.active_dccs:
            parts = []
            for d in snap.active_dccs[:3]:
                inst = f"×{d.instances}" if d.instances > 1 else ""
                mem_s = f"{d.ram_gib:.1f}G" if d.ram_gib >= 0.5 else f"{d.vram_mib / 1024.0:.1f}G V"
                parts.append(f"{d.app.upper()}{inst} [{d.role} · {mem_s}]")
            self._dcc_bar.setText("✦ DCC // " + " · ".join(parts))
            set_style_cached(
                self._dcc_bar,
                f"color: {pal.ok}; background: {hex_rgba(pal.ok, 0.13)};"
                f"border-left: 3px solid {pal.ok}; padding: 2px 6px;",
            )
            self._dcc_bar.setVisible(True)
        else:
            self._dcc_bar.setVisible(False)

        if snap.shader_workers > 0:
            self._shader_tag.setText(f"SHADERS ×{snap.shader_workers}")
            self._shader_tag.set_tag_color(pal.warn)
            self._shader_tag.setVisible(True)
        else:
            self._shader_tag.setVisible(False)

        self._render_rows(snap, animate=animate)

        if snap.dcc_caches:
            cbits = [f"{c.app} {'≥ ' if c.truncated else ''}{fmt_bytes(c.size_bytes)}" for c in snap.dcc_caches[:3]]
            self._cache_btn.setText("DCC CACHE: " + " · ".join(cbits) + "  [RECLAIM →]")
            self._cache_btn.setVisible(True)
        else:
            self._cache_btn.setVisible(False)

        if snap.active_dccs:
            top_d = snap.active_dccs[0]
            s_sh = f" · SHADERS×{snap.shader_workers}" if snap.shader_workers > 0 else ""
            summary = f"DCC: {top_d.app.upper()} {top_d.ram_gib:.1f}G{s_sh}"
            return summary, None
        if snap.top_ram:
            top_p = snap.top_ram[0]
            summary = f"TOP: {top_p.name.upper()[:11]} {top_p.ram_gib:.1f}G"
            return summary, None
        return "IDLE", None

    def step_animation(self, dt: float, elapsed: float) -> bool:
        d = False
        for r in self._rows:
            if r.isVisible():
                d |= r.step_animation(dt, elapsed)
        return d

    def apply_design_and_theme(self, design: UIDesignSpec, palette: ThemePalette) -> None:
        self._palette = palette
        self._bar_style = design.bar_style
        self._empty_lbl.setStyleSheet(f"color: {palette.text_muted};")
        for r in self._rows:
            r.apply_theme(palette, design.bar_style)
        if self._last_snap is not None:
            if self._last_snap.active_dccs:
                set_style_cached(
                    self._dcc_bar,
                    f"color: {palette.ok}; background: {hex_rgba(palette.ok, 0.13)};"
                    f"border-left: 3px solid {palette.ok}; padding: 2px 6px;",
                )
            if self._last_snap.shader_workers > 0:
                self._shader_tag.set_tag_color(palette.warn)
            self._render_rows(self._last_snap, animate=False)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 7. DISK SPACE BREAKDOWN MODULE (Lazy-loaded on expand!)
# ==============================================================================


_DETACHED_WORKERS: list[QThread] = []


def _retire_qthread(worker: QThread | None, wait_ms: int = 800) -> None:
    """Cancel and wait on a QThread; if still running, detach from parent so Qt never aborts on widget destroy."""
    if worker is None:
        return
    for sig_name in ("finished_entries", "loaded"):
        sig = getattr(worker, sig_name, None)
        if sig is not None:
            try:
                sig.disconnect()
            except (TypeError, RuntimeError):
                pass
    cancel_fn = getattr(worker, "cancel", None)
    if callable(cancel_fn):
        cancel_fn()
    if worker.isRunning():
        worker.wait(wait_ms)
    if worker.isRunning():
        worker.setParent(None)
        if worker not in _DETACHED_WORKERS:
            _DETACHED_WORKERS.append(worker)

        cleaned = False

        def _cleanup(w: QThread = worker) -> None:
            nonlocal cleaned
            if cleaned:
                return
            cleaned = True
            if w in _DETACHED_WORKERS:
                _DETACHED_WORKERS.remove(w)
            w.deleteLater()

        worker.finished.connect(_cleanup)
        if not worker.isRunning():
            _cleanup()
    else:
        worker.deleteLater()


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
        elif self._mode == "reclaim":
            items = DiskUsageScanner.scan_reclaimable(self.cancel_event)
            if not self.cancel_event.is_set():
                self.finished_entries.emit("reclaim", items)
        else:
            entries = DiskUsageScanner.scan_directory(self._target, self.cancel_event, limit=30)
            if not self.cancel_event.is_set():
                self.finished_entries.emit(self._target, entries)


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

        top = QHBoxLayout()
        top.setSpacing(5)
        tag_col = (
            palette.warn
            if item.category == "KERNEL"
            else (palette.ok if item.category == "DCC" else (palette.accent2 if item.category == "APT" else palette.accent))
        )
        top.addWidget(StatusTag(item.category, tag_col))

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
        lay.addLayout(top)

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

    def _copy_cmd(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self._item.command)
        self.command_copied.emit(self._item.command)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.rect().contains(event.position().toPoint()):
                self._copy_cmd()
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class _UsageRow(QFrame):
    drill_requested = pyqtSignal(str)

    def __init__(self, entry: DirEntryUsage, max_bytes: int, total_bytes: int, palette: ThemePalette, bar_style: str = "blocks") -> None:
        super().__init__()
        self._entry = entry
        self.setCursor(Qt.CursorShape.PointingHandCursor if entry.is_dir else Qt.CursorShape.ArrowCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 3, 4, 3)
        lay.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(5)
        if entry.category:
            top.addWidget(StatusTag(entry.category, palette.accent2 if entry.category == "LLM" else palette.accent))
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
        lay.addLayout(top)

        bar = PhosphorBar(palette, height=5, segments=22, bar_style=bar_style)
        rel = (entry.size_bytes / max_bytes * 100.0) if max_bytes > 0 else 0.0
        bar.set_value(rel, color_start=palette.accent, color_end=palette.accent2, animate=False)
        lay.addWidget(bar)

        self.setStyleSheet(f"_UsageRow:hover {{ background: {hex_rgba(palette.accent, 0.12)}; }}")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._entry.is_dir:
            if self.rect().contains(event.position().toPoint()):
                self.drill_requested.emit(self._entry.path)
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            if self.rect().contains(event.position().toPoint()):
                menu = QMenu(self)
                if self._entry.is_dir:
                    menu.addAction("Inspect Inside", lambda: self.drill_requested.emit(self._entry.path))
                menu.addAction("Open in File Manager", self._open_fm)
                menu.addAction("Copy Path", self._copy_path)
                menu.exec(event.globalPosition().toPoint())
                menu.deleteLater()
            event.accept()
        else:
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

        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        self._btn_hot = QPushButton("HOTSPOTS")
        self._btn_hot.setCheckable(True)
        self._btn_hot.setChecked(True)
        self._btn_hot.clicked.connect(self.show_hotspots)

        self._btn_reclaim = QPushButton("RECLAIM")
        self._btn_reclaim.setCheckable(True)
        self._btn_reclaim.setToolTip("Safe reclaimable space advisor (old kernels, APT/pip caches, logs — read-only copyable commands)")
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
        lay.addLayout(ctrl)

        self._path_lbl = QLabel("Expand to scan LLM caches, games, repos & directories…")
        self._path_lbl.setFont(mono_font(8))
        self._path_lbl.setMinimumWidth(0)
        lay.addWidget(self._path_lbl)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFixedHeight(250)
        self._scroll.viewport().setAutoFillBackground(False)

        self._host = QWidget()
        self._host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._list_lay = QVBoxLayout(self._host)
        self._list_lay.setContentsMargins(0, 0, 2, 0)
        self._list_lay.setSpacing(2)
        self._list_lay.addStretch(1)
        self._scroll.setWidget(self._host)
        lay.addWidget(self._scroll)

        self.apply_theme(palette)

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
        self._path_lbl.setText("HOTSPOTS // LLM, GAMES, FLATPAK, REPOS, /VAR, /USR")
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
        else:
            self._last_entries = entries
            self._render()

    def _on_reclaim_copied(self, cmd: str) -> None:
        self._path_lbl.setText(f"COPIED TO CLIPBOARD: {cmd}")
        self._path_lbl.setStyleSheet(f"color: {self._palette.ok};")

    def _render_reclaim(self) -> None:
        while self._list_lay.count():
            it = self._list_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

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
        while self._list_lay.count():
            it = self._list_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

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


# ==============================================================================
# 8. INSTALLED PACKAGES MODULE (Lazy-loaded, auto-adapted to detected managers!)
# ==============================================================================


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

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 3

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.COLUMNS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        e = self._rows[index.row()]
        c = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return e.name if c == 0 else (e.version[:18] if c == 1 else fmt_kb(e.size_kb))
        if role == Qt.ItemDataRole.ToolTipRole:
            lines = [f"{e.name} {e.version} [{e.source}]"]
            if e.size_kb:
                lines.append(f"Size: {fmt_kb(e.size_kb)}")
            if e.summary:
                lines.append(e.summary)
            return "\n".join(lines)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(
                (Qt.AlignmentFlag.AlignRight if c == 2 else Qt.AlignmentFlag.AlignLeft)
                | Qt.AlignmentFlag.AlignVCenter
            )
        if role == Qt.ItemDataRole.ForegroundRole:
            if c == 0:
                return QColor(self._palette.text_primary)
            if c == 1:
                return QColor(self._palette.text_muted)
            return QColor(self._palette.accent if e.size_kb >= 50 * 1024 else self._palette.text_secondary)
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

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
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

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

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
        lay.addLayout(pills)

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)
        self._filter_timer.timeout.connect(self._filter)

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
        lay.addLayout(srow)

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
        self._view.viewport().setAutoFillBackground(False)

        hdr = self._view.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self._view.setColumnWidth(1, 90)
        self._view.setColumnWidth(2, 72)
        lay.addWidget(self._view)

        self.apply_theme(palette)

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
        rows = []
        for e in self._inv.entries:
            if src == "apt-manual" and e.source != "apt-manual":
                continue
            elif src == "apt-all" and e.source not in ("apt-manual", "apt"):
                continue
            elif src not in ("apt-manual", "apt-all") and e.source != src:
                continue
            if q and q not in e.name.lower() and q not in e.section.lower() and q not in e.summary.lower():
                continue
            rows.append(e)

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
