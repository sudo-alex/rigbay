"""Hardware-driven collapsible module bodies for Rigbay's multi-design terminal HUD."""

from __future__ import annotations

import glob
import logging
import os
import re
import signal
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..collectors import (
    GpuMetrics,
    LlmMetrics,
    MountMetrics,
    NetworkSnapshot,
    ProcessDccSnapshot,
    StorageSnapshot,
    SystemSnapshot,
    TopProcessEntry,
)
from ..config import AlertThresholds
from ..platform_os import IS_WINDOWS, open_url
from ..theme import DESIGNS, ThemePalette, UIDesignSpec, hex_rgba, load_color, thermal_color
from .async_workers import _DETACHED_WORKERS, _retire_qthread
from .disk_inspector import DiskBreakdownModuleBody, _ReclaimRow, _ScanWorker, _UsageRow
from .package_inspector import PackagesModuleBody, _PkgBarDelegate, _PkgModel, _PkgWorker
from .widgets import (
    HtopCoreMatrix,
    PhosphorBar,
    PhosphorScope,
    SegmentedMemBar,
    SpectrumEqualizer,
    StatusTag,
    fmt_bytes,
    mono_font,
    set_style_cached,
)

__all__ = [
    "BatteryModuleBody",
    "CpuModuleBody",
    "DiskBreakdownModuleBody",
    "GpuModuleBody",
    "MemoryModuleBody",
    "NetworkModuleBody",
    "PackagesModuleBody",
    "StorageIoModuleBody",
    "ThermalsModuleBody",
    "TopProcessesDccModuleBody",
    "_DETACHED_WORKERS",
    "_MountRow",
    "_PkgBarDelegate",
    "_PkgModel",
    "_PkgWorker",
    "_ProcRow",
    "_ReclaimRow",
    "_ScanWorker",
    "_UsageRow",
    "_retire_qthread",
]

_LOG = logging.getLogger(__name__)
_DISK_VENDOR_RE = re.compile(
    r"^(?:Samsung\s+SSD|WD_BLACK|Crucial|Kingston|SanDisk|Sabrent|Corsair|Seagate|SK\s+hynix)\s+",
    re.I,
)
_INTERP_NAMES = frozenset(
    {"python", "python3", "bash", "sh", "zsh", "dash", "env", "node", "ruby", "perl", "wine", "wine64"}
)


def _shorten_disk_model(model: str) -> str:
    cleaned = _DISK_VENDOR_RE.sub("", (model or "").strip())
    return (cleaned or (model or "").strip())[:18]


def _read_float_sysfs(path: Path) -> float | None:
    try:
        return float(path.read_text(encoding="utf-8", errors="ignore").strip())
    except (OSError, ValueError):
        return None


def _clear_layout_widgets(layout) -> None:
    while layout.count():
        it = layout.takeAt(0)
        if it is None:
            continue
        w = it.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()


class _ClickableBanner(QLabel):
    """Clickable QLabel that only emits on left-button release inside its bounds."""

    clicked = pyqtSignal()

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._pressed = False

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or not self._pressed:
            super().mouseReleaseEvent(event)
            return
        self._pressed = False
        if self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        event.accept()


# ==============================================================================
# 1. GPU BAY MODULE (auto-generated 1 per detected GPU)
# ==============================================================================


class GpuModuleBody(QWidget):
    """Per-GPU telemetry bay: CORE/VRAM/PWR bars + CRT scope + DCC/Game tag + deep LLM cockpit."""

    llm_api_key_requested = pyqtSignal()
    processes_requested = pyqtSignal()

    def __init__(
        self,
        palette: ThemePalette,
        history_points: int = 48,
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._thresholds = thresholds or AlertThresholds()
        self._last_llm_endpoint = ""
        self._last_llm_engine = ""
        self._last_gpu: GpuMetrics | None = None
        self._last_llm: LlmMetrics | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addWidget(self._build_banner())
        lay.addWidget(self._build_llm_strip(palette, history_points))
        lay.addLayout(self._build_metrics_row(palette, history_points))

        self._foot = QLabel("")
        self._foot.setFont(mono_font(8))
        self._foot.setMinimumWidth(0)
        lay.addWidget(self._foot)
        self.apply_theme(palette)

    def _build_banner(self) -> QLabel:
        self._banner = _ClickableBanner("")
        self._banner.setFont(mono_font(8, bold=True))
        self._banner.setMinimumWidth(0)
        self._banner.setCursor(Qt.CursorShape.PointingHandCursor)
        self._banner.setToolTip("Click to open Top Processes & DCC sorted by VRAM")
        self._banner.clicked.connect(self.processes_requested.emit)
        self._banner.setVisible(False)
        return self._banner

    def _build_llm_strip(self, palette: ThemePalette, history_points: int) -> QFrame:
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
        return self._llm_wrap

    def _build_metrics_row(self, palette: ThemePalette, history_points: int) -> QHBoxLayout:
        mid = QHBoxLayout()
        mid.setSpacing(8)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)

        self._l_core, self._b_core, self._v_core = self._make_bar_row("CORE", "  0%", palette)
        self._l_vram, self._b_vram, self._v_vram = self._make_bar_row(
            "VRAM", "0/0G", palette, thresholds=self._thresholds
        )
        self._l_pwr, self._b_pwr, self._v_pwr = self._make_bar_row("PWR", "—W", palette)
        for r, (lbl, bar, val) in enumerate(
            (
                (self._l_core, self._b_core, self._v_core),
                (self._l_vram, self._b_vram, self._v_vram),
                (self._l_pwr, self._b_pwr, self._v_pwr),
            )
        ):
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
        return mid

    @staticmethod
    def _make_bar_row(
        title: str,
        init_val: str,
        palette: ThemePalette,
        thresholds: AlertThresholds | None = None,
    ) -> tuple[QLabel, PhosphorBar, QLabel]:
        lbl = QLabel(title)
        lbl.setFont(mono_font(8, bold=True))
        bar = PhosphorBar(palette, height=7, segments=16, thresholds=thresholds)
        val = QLabel(init_val)
        val.setFont(mono_font(8, bold=True))
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val.setMinimumWidth(68)
        return lbl, bar, val

    def set_thresholds(self, thresholds: AlertThresholds) -> None:
        self._thresholds = thresholds
        self._b_vram.set_thresholds(thresholds)
        if self._last_gpu is not None:
            self._render_gpu(self._last_gpu, self._last_llm, animate=False)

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

    def _render_gpu_bars(self, g: GpuMetrics, animate: bool) -> None:
        pal = self._palette
        c_col = load_color(g.util_gpu_pct, pal)
        self._b_core.set_value(g.util_gpu_pct, color_start=pal.accent, color_end=c_col, animate=animate)
        self._v_core.setText(f"{g.util_gpu_pct:3.0f}%")
        set_style_cached(self._v_core, f"color: {c_col};")

        used_g = g.vram_used_mib / 1024.0
        tot_g = g.vram_total_mib / 1024.0
        vpct = g.vram_pct
        v_norm = pal.text_primary if pal.id == "nothing-mono" else pal.accent2
        v_hot = self._thresholds.vram_pct
        v_warn = max(70.0, v_hot - 10.0)
        v_col = pal.hot if vpct >= v_hot else (pal.warn if vpct >= v_warn else v_norm)
        self._b_vram.set_value(vpct, color_start=pal.accent, color_end=v_col, animate=animate)
        self._v_vram.setText(f"{used_g:.1f}/{tot_g:.0f}G")
        set_style_cached(self._v_vram, f"color: {v_col};")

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

    def _render_gpu_banner(self, g: GpuMetrics) -> None:
        pal = self._palette
        banner_txt = ""
        banner_col = pal.accent
        if g.processes:
            top = g.processes[0]
            extra = f" +{len(g.processes) - 1}" if len(g.processes) > 1 else ""
            tag = f"{top.tag} // " if top.tag else "PROC // "
            banner_txt = f"▶ {tag}{top.name.upper()} · {top.vram_mib / 1024.0:.1f} GiB{extra}"
            tag_colors = {"LLM": pal.accent2, "DCC": pal.ok, "GAME": pal.warn}
            banner_col = tag_colors.get(top.tag, pal.accent)
        elif g.vram_used_mib / 1024.0 >= 20.0:
            state = "INFERENCING" if g.util_gpu_pct >= 15.0 else "VRAM RESIDENT"
            banner_txt = f"▶ LLM // {state} · {g.vram_used_mib / 1024.0:.1f} GiB ({g.vram_pct:.0f}%)"
            banner_col = pal.accent2

        if not banner_txt:
            self._banner.setVisible(False)
            return
        self._banner.setText(banner_txt)
        set_style_cached(
            self._banner,
            f"color: {banner_col}; background: {hex_rgba(banner_col, 0.13)};"
            f"border-left: 3px solid {banner_col}; padding: 2px 6px;",
        )
        self._banner.setVisible(True)

    def _render_llm_strip(self, llm: LlmMetrics | None) -> None:
        if llm is None or not llm.active:
            self._llm_wrap.setVisible(False)
            return
        pal = self._palette
        self._last_llm_endpoint = llm.endpoint
        self._last_llm_engine = llm.engine
        if llm.status == "AUTH":
            ltxt, lcol = f"⚡ {llm.engine} · RMB → SET API KEY FOR TOK/S", pal.warn
        else:
            parts = [f"⚡ {llm.model or llm.engine}"]
            rate_str = f"{llm.tok_per_s:.1f} t/s" if (llm.tok_per_s >= 0.1 or llm.requests_running > 0) else llm.status
            parts.append(rate_str)
            if llm.kv_cache_pct is not None:
                parts.append(f"KV {llm.kv_cache_pct:.0f}%")
            if llm.session_peak_tok_s >= 1.0:
                parts.append(f"PK {llm.session_peak_tok_s:.0f}")
            elif llm.requests_running > 0 or llm.requests_waiting > 0:
                q_s = f"+{llm.requests_waiting}Q" if llm.requests_waiting > 0 else ""
                parts.append(f"{llm.requests_running}REQ{q_s}")
            ltxt = " · ".join(parts)
            lcol = pal.accent2 if llm.status == "INFERENCING" else pal.accent
        self._llm_wrap.setToolTip(
            f"Engine: {llm.engine} ({llm.endpoint})\n"
            f"Decode: {llm.tok_per_s:.1f} tok/s · Prefill: {llm.prompt_tok_per_s:.1f} tok/s\n"
            f"Session Peak: {llm.session_peak_tok_s:.1f} tok/s · Total: {llm.session_total_tokens:,} tok\n"
            "Right-click to open Web UI, copy endpoint, or set API key"
        )
        self._llm_lbl.setText(ltxt)
        set_style_cached(self._llm_lbl, f"color: {lcol}; background: transparent;")
        set_style_cached(
            self._llm_wrap,
            f"QFrame {{ background: {hex_rgba(lcol, 0.11)}; border: 1px solid {hex_rgba(lcol, 0.45)}; }}",
        )
        self._llm_wrap.setVisible(True)

    def _render_gpu(self, g: GpuMetrics, llm: LlmMetrics | None = None, animate: bool = True) -> tuple[str, str | None]:
        self._render_gpu_bars(g, animate)
        self._render_gpu_banner(g)
        self._render_llm_strip(llm)

        used_g = g.vram_used_mib / 1024.0
        tot_g = g.vram_total_mib / 1024.0
        free_g = g.vram_free_mib / 1024.0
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
        alert = self._palette.hot if (g.temp_c is not None and g.temp_c >= self._thresholds.gpu_temp_c) else None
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
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._thresholds = thresholds or AlertThresholds()
        self._view_mode = view_mode if view_mode in ("htop", "heat", "eq") else "htop"
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addLayout(self._build_mode_bar())

        viz = QHBoxLayout()
        viz.setSpacing(6)
        self._scope = PhosphorScope(palette, max_points=history_points, height=26, max_val=100.0)
        self._eq = SpectrumEqualizer(palette, height=40)
        viz.addWidget(self._scope, 3)
        viz.addWidget(self._eq, 2)
        lay.addLayout(viz)

        self._matrix = HtopCoreMatrix(palette, mode="heat" if self._view_mode == "heat" else "htop", parent=self)
        lay.addWidget(self._matrix)

        self._meta = QLabel("")
        self._meta.setFont(mono_font(8))
        self._meta.setMinimumWidth(0)
        lay.addWidget(self._meta)

        self._sync_mode_visibility()
        self.apply_theme(palette)

    def _build_mode_bar(self) -> QHBoxLayout:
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
        return bar

    def set_thresholds(self, thresholds: AlertThresholds) -> None:
        self._thresholds = thresholds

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

        splits = (
            cpu.per_core_split
            if len(cpu.per_core_split) == len(cpu.per_core_pct)
            else [(v, 0.0, 0.0) for v in cpu.per_core_pct]
        )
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
        alert = pal.hot if (cpu.temp_c is not None and cpu.temp_c >= self._thresholds.cpu_temp_c) else None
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

    def __init__(
        self,
        palette: ThemePalette,
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._thresholds = thresholds or AlertThresholds()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(3)
        self._row_sig: tuple = ()
        self._cells: list[tuple[QLabel, QLabel]] = []
        self._last_sys_snap: SystemSnapshot | None = None

    def set_thresholds(self, thresholds: AlertThresholds) -> None:
        self._thresholds = thresholds
        if self._last_sys_snap is not None:
            self.update_thermals(self._last_sys_snap)

    def _collect_rows(self, sys_snap: SystemSnapshot) -> tuple[list[tuple[str, str, str]], list[float]]:
        pal = self._palette
        cpu_hot = self._thresholds.cpu_temp_c
        cpu_warn = max(50.0, cpu_hot - 14.0)
        nvme_hot = self._thresholds.nvme_temp_c
        nvme_warn = max(45.0, nvme_hot - 10.0)
        rows: list[tuple[str, str, str]] = []

        for t in sys_snap.temps:
            if t.category == "cpu":
                col = thermal_color(t.temp_c, pal, cpu_warn, cpu_hot)
                rows.append((f"CPU {t.label.upper()}", f"{t.temp_c:.0f}°C", col))
            elif t.category == "nvme":
                rows.append((t.label.upper(), f"{t.temp_c:.0f}°C", thermal_color(t.temp_c, pal, nvme_warn, nvme_hot)))
            elif t.category == "nic":
                rows.append(("NIC", f"{t.temp_c:.0f}°C", thermal_color(t.temp_c, pal, 65, 80)))

        board_t = [t.temp_c for t in sys_snap.temps if t.category == "board"]
        if board_t:
            mx = max(board_t)
            rows.append(("BOARD MAX", f"{mx:.0f}°C", thermal_color(mx, pal, 68, 82)))

        for f in sys_snap.fans:
            rows.append((f.label.upper(), f"{f.rpm} RPM", pal.accent))
        return rows, board_t

    def _rebuild_grid(self, rows: list[tuple[str, str, str]]) -> None:
        _clear_layout_widgets(self._grid)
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

    def update_thermals(self, sys_snap: SystemSnapshot) -> tuple[str, str | None]:
        self._last_sys_snap = sys_snap
        pal = self._palette
        rows, board_t = self._collect_rows(sys_snap)
        sig = tuple(r[0] for r in rows)
        if sig != self._row_sig:
            self._row_sig = sig
            self._rebuild_grid(rows)

        for (lk, lv), (_k, val, col) in zip(self._cells, rows, strict=True):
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
            return
        for lk, _lv in self._cells:
            set_style_cached(lk, f"color: {palette.text_muted};")

    def apply_theme(self, palette: ThemePalette) -> None:
        self.apply_design_and_theme(DESIGNS["romulus"], palette)


# ==============================================================================
# 4. MEMORY & SWAP MODULE
# ==============================================================================


class MemoryModuleBody(QWidget):
    """Phosphor segmented memory array + strict Free/Available/Cache/Swap telemetry."""

    def __init__(
        self,
        palette: ThemePalette,
        has_swap: bool = True,
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._thresholds = thresholds or AlertThresholds()
        self._last_avail_gib: float | None = None
        self._last_total_gib: float = 0.0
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

        self._bar = SegmentedMemBar(palette, height=9, thresholds=self._thresholds)
        lay.addWidget(self._bar)

        self._breakdown = QLabel("")
        self._breakdown.setFont(mono_font(8))
        lay.addWidget(self._breakdown)

        lay.addWidget(self._build_swap_row(palette, has_swap))
        self.apply_theme(palette)

    def _build_swap_row(self, palette: ThemePalette, has_swap: bool) -> QWidget:
        self._swap_wrap = QWidget()
        sw_lay = QHBoxLayout(self._swap_wrap)
        sw_lay.setContentsMargins(0, 1, 0, 0)
        sw_lay.setSpacing(6)
        self._sw_lbl = QLabel("SWAP")
        self._sw_lbl.setFont(mono_font(8, bold=True))
        self._sw_bar = PhosphorBar(palette, height=6, segments=20, thresholds=self._thresholds)
        self._sw_val = QLabel("0/0G")
        self._sw_val.setFont(mono_font(8))
        sw_lay.addWidget(self._sw_lbl)
        sw_lay.addWidget(self._sw_bar, 1)
        sw_lay.addWidget(self._sw_val)
        self._swap_wrap.setVisible(has_swap)
        return self._swap_wrap

    def _effective_ram_hot_gib(self, total_gib: float) -> float:
        base = self._thresholds.ram_avail_gib
        if total_gib > 0:
            return min(base, max(1.0, total_gib * 0.15))
        return base

    def _avail_color(self, avail_gib: float, total_gib: float, palette: ThemePalette) -> str:
        hot_gib = self._effective_ram_hot_gib(total_gib)
        warn_gib = max(hot_gib + 4.0, hot_gib * 2.0)
        if avail_gib < hot_gib:
            return palette.hot
        if avail_gib < warn_gib:
            return palette.warn
        return palette.ok

    def set_thresholds(self, thresholds: AlertThresholds) -> None:
        self._thresholds = thresholds
        self._bar.set_thresholds(thresholds)
        self._sw_bar.set_thresholds(thresholds)
        if self._last_avail_gib is not None:
            col = self._avail_color(self._last_avail_gib, self._last_total_gib, self._palette)
            set_style_cached(self._avail, f"color: {col};")

    def update_memory(self, sys_snap: SystemSnapshot, animate: bool = True) -> tuple[str, str | None]:
        mem = sys_snap.memory
        pal = self._palette

        self._used.setText(f"USED {mem.used_app_gib:.1f} / {mem.total_gib:.1f} GiB ({mem.used_pct:.0f}%)")
        self._last_avail_gib = mem.available_gib
        self._last_total_gib = mem.total_gib
        av_col = self._avail_color(mem.available_gib, mem.total_gib, pal)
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
        alert = pal.hot if mem.available_gib < self._effective_ram_hot_gib(mem.total_gib) else None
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
            av_col = self._avail_color(self._last_avail_gib, self._last_total_gib, palette)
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

    @staticmethod
    def _read_single_sysfs_bat(bdir: Path) -> tuple[float, str, str, float | None, float | None] | None:
        cap_v = _read_float_sysfs(bdir / "capacity")
        if cap_v is None:
            return None
        cap_clamped = max(0.0, min(100.0, cap_v))
        try:
            status = (bdir / "status").read_text(encoding="utf-8", errors="ignore").strip().upper() or "UNKNOWN"
        except OSError:
            status = "UNKNOWN"
        e_now = _read_float_sysfs(bdir / "energy_now")
        e_full = _read_float_sysfs(bdir / "energy_full")
        if e_now is None or e_full is None:
            e_now = _read_float_sysfs(bdir / "charge_now")
            e_full = _read_float_sysfs(bdir / "charge_full")
        return cap_clamped, bdir.name, status, e_now, e_full

    @staticmethod
    def _combined_status(statuses: list[str]) -> str:
        if "CHARGING" in statuses:
            return "CHARGING"
        if "DISCHARGING" in statuses:
            return "DISCHARGING"
        if statuses and all(s == "FULL" for s in statuses):
            return "FULL"
        return next((s for s in statuses if s != "UNKNOWN"), "UNKNOWN")

    def _read_sysfs_battery(self) -> tuple[float, str, str] | None:
        bats = sorted(glob.glob("/sys/class/power_supply/BAT*"))
        if not bats:
            return None
        caps: list[float] = []
        statuses: list[str] = []
        names: list[str] = []
        weighted_now, weighted_full, can_weight = 0.0, 0.0, True
        for bpath in bats:
            parsed = self._read_single_sysfs_bat(Path(bpath))
            if parsed is None:
                continue
            cap_v, name, st, e_now, e_full = parsed
            caps.append(cap_v)
            names.append(name)
            statuses.append(st)
            if e_now is not None and e_full is not None and e_full > 0.0:
                weighted_now += max(0.0, e_now)
                weighted_full += e_full
            else:
                can_weight = False
        if not caps:
            return None
        cap = (
            max(0.0, min(100.0, (weighted_now / weighted_full) * 100.0))
            if (can_weight and weighted_full > 0.0)
            else (sum(caps) / len(caps))
        )
        label_name = names[0] if len(names) == 1 else f"{len(names)} BATS"
        return cap, label_name, self._combined_status(statuses)

    @staticmethod
    def _read_psutil_battery() -> tuple[float, str, str] | None:
        try:
            import psutil

            bat = psutil.sensors_battery()
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            _LOG.debug("psutil.sensors_battery failed: %s", exc)
            return None
        if bat is None:
            return None
        cap = max(0.0, min(100.0, float(bat.percent)))
        status = "CHARGING" if bat.power_plugged else "DISCHARGING"
        return cap, "BATTERY", status

    def update_battery(self, animate: bool = True) -> tuple[str, str | None]:
        pal = self._palette
        reading = self._read_sysfs_battery() or self._read_psutil_battery()
        if reading is None:
            return "NO BATTERY", None
        cap, label_name, status = reading
        col = pal.hot if cap <= 15 else (pal.warn if cap <= 30 else pal.ok)
        self._bar.set_value(cap, color_start=pal.accent, color_end=col, animate=animate)
        self._info.setText(f"{label_name} · {status} · {cap:.0f}%")
        return f"{cap:.0f}% · {status}", (pal.hot if cap <= 15 else None)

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
        pal = self._palette
        col = pal.hot if m.used_pct >= 90 else (pal.warn if m.used_pct >= 78 else pal.accent)
        set_style_cached(self._lbl_f, f"color: {pal.ok if m.used_pct < 78 else col};")
        self._bar.set_value(m.used_pct, color_start=pal.accent, color_end=col, animate=animate)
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
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        if self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self._mp)
        event.accept()


class StorageIoModuleBody(QWidget):
    """Live physical disk IOPS CRT scope + NVMe temps + clickable mounted volume bars."""

    mount_clicked = pyqtSignal(str)

    def __init__(
        self,
        palette: ThemePalette,
        history_points: int = 48,
        parent: QWidget | None = None,
        thresholds: AlertThresholds | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._thresholds = thresholds or AlertThresholds()
        self._bar_style = "blocks"
        self._last_sto: StorageSnapshot | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._disk_rows: list[tuple[QLabel, QLabel, QLabel]] = []
        self._mount_rows: list[_MountRow] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        lay.addLayout(self._build_header_row())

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

    def _build_header_row(self) -> QHBoxLayout:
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
        return top

    def set_thresholds(self, thresholds: AlertThresholds) -> None:
        self._thresholds = thresholds
        if self._last_sto is not None:
            self._render_storage(self._last_sto, animate=False)

    def update_storage(self, sto: StorageSnapshot, animate: bool = True) -> tuple[str, str | None]:
        self._last_sto = sto
        self._scope.push(sto.total_read_iops, sto.total_write_iops)
        return self._render_storage(sto, animate=animate)

    def _sync_disk_rows(self, count: int) -> None:
        if len(self._disk_rows) == count:
            return
        _clear_layout_widgets(self._dgrid)
        self._disk_rows.clear()
        for r in range(count):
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

    def _update_disk_rows(self, sto: StorageSnapshot) -> str | None:
        pal = self._palette
        nvme_hot = self._thresholds.nvme_temp_c
        nvme_warn = max(45.0, nvme_hot - 10.0)
        alert: str | None = None
        for (l1, l2, l3), d in zip(self._disk_rows, sto.disks, strict=False):
            l1.setText(f"{d.device} · {_shorten_disk_model(d.model)}")
            set_style_cached(l1, f"color: {pal.text_secondary};")
            l2.setText(f"{d.total_iops:5.0f} IOPS · {d.total_mb_s:4.1f}M/s")
            set_style_cached(l2, f"color: {pal.accent if d.total_iops >= 120 else pal.text_muted};")
            if d.temp_c is None:
                l3.setText("")
                continue
            l3.setText(f"{d.temp_c:.0f}°C")
            set_style_cached(l3, f"color: {thermal_color(d.temp_c, pal, nvme_warn, nvme_hot)};")
            if d.temp_c >= nvme_hot:
                alert = pal.hot
        return alert

    def _sync_mount_rows(self, mounts: list[MountMetrics], animate: bool) -> None:
        pal = self._palette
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
        for row, m in zip(self._mount_rows, mounts, strict=True):
            row.update_mount(m, animate=animate)

    def _render_storage(self, sto: StorageSnapshot, animate: bool = True) -> tuple[str, str | None]:
        tot_iops = sto.total_read_iops + sto.total_write_iops
        self._r_iops.setText(f"R {sto.total_read_iops:5.0f} IOPS")
        self._w_iops.setText(f"W {sto.total_write_iops:5.0f} IOPS")
        self._tput.setText(f"R {sto.total_read_mb_s:.1f} · W {sto.total_write_mb_s:.1f} MB/s")

        self._sync_disk_rows(len(sto.disks))
        alert = self._update_disk_rows(sto)
        self._sync_mount_rows(sto.mounts[:4], animate)

        tot_free = sum(m.free_gib for m in sto.mounts)
        drv = f"{len(sto.disks)} DRV" if sto.disks else "VOLS"
        summary = f"{drv} · {tot_iops:.0f} IOPS · {tot_free:.0f}G FREE"
        return summary, alert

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
        lay.addLayout(self._build_top_row())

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

    def _build_top_row(self) -> QHBoxLayout:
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
        return top

    def set_sample_interval(self, seconds: float) -> None:
        self._scope.set_sample_interval(seconds)

    def _svc_color(self, category: str, palette: ThemePalette) -> str:
        if category == "LLM":
            return palette.accent2
        if category in ("DEV", "WEB"):
            return palette.accent
        if category == "MORE":
            return palette.text_muted
        return palette.text_secondary

    def _rebuild_service_tags(self, net: NetworkSnapshot) -> None:
        pal = self._palette
        self._svc_tags.clear()
        self._empty_svc_lbl = None
        _clear_layout_widgets(self._svc_lay)
        if not net.services:
            empty = QLabel("NO KNOWN LOCAL SERVICES LISTENING")
            empty.setFont(mono_font(7))
            set_style_cached(empty, f"color: {pal.text_muted}; background: transparent;")
            self._empty_svc_lbl = empty
            self._svc_lay.addWidget(empty)
            self._svc_lay.addStretch(1)
            return

        for svc in net.services[:5]:
            tag = StatusTag(f":{svc.port} {svc.label}", self._svc_color(svc.category, pal))
            tag.setToolTip(f"Listening on {svc.addr}:{svc.port} [{svc.category}]")
            self._svc_tags.append((tag, svc.category))
            self._svc_lay.addWidget(tag)
        if len(net.services) > 5:
            more = StatusTag(f"+{len(net.services) - 5}", pal.text_muted)
            more.setToolTip("\n".join(f"{s.addr}:{s.port} {s.label}" for s in net.services[5:]))
            self._svc_tags.append((more, "MORE"))
            self._svc_lay.addWidget(more)
        self._svc_lay.addStretch(1)

    def update_network(self, net: NetworkSnapshot, animate: bool = True) -> tuple[str, str | None]:
        self._rx_lbl.setText(f"↓ {net.total_rx_mbps:5.1f} Mb/s")
        self._tx_lbl.setText(f"↑ {net.total_tx_mbps:5.1f} Mb/s")
        self._scope.push(net.total_rx_mbps, net.total_tx_mbps)

        primary = net.interfaces[0] if net.interfaces else None
        if primary is not None:
            spd = ""
            if primary.link_mbps:
                spd = (
                    f" · {primary.link_mbps / 1000.0:.1f}G"
                    if primary.link_mbps >= 1000
                    else f" · {primary.link_mbps}M"
                )
            self._nic_lbl.setText(f"{primary.name}{spd}")
        else:
            self._nic_lbl.setText("NO NIC")

        sig = tuple((s.port, s.label, s.category) for s in net.services)
        if sig != self._svc_sig:
            self._svc_sig = sig
            self._rebuild_service_tags(net)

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
            tag.set_tag_color(self._svc_color(cat, palette))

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
        txt, pct, col = self._format_metric(entry, mode, max_val, pal)
        self._val.setText(txt)
        set_style_cached(self._val, f"color: {col};")
        self._bar.set_value(pct, color_start=pal.accent, color_end=col, animate=animate)
        self.setToolTip(
            f"{entry.name} (PID {entry.pid})\n"
            f"RAM: {entry.ram_gib:.2f} GiB · CPU: {entry.cpu_pct:.1f}% · VRAM: {entry.vram_mib / 1024.0:.2f} GiB\n"
            f"{entry.cmd_short}\nRight-click for PID / Copy / Terminate"
        )

    @staticmethod
    def _format_metric(entry: TopProcessEntry, mode: str, max_val: float, pal: ThemePalette) -> tuple[str, float, str]:
        if mode == "ram":
            v = entry.ram_gib
            txt = f"{v:.1f}G" if v >= 1.0 else f"{v * 1024:.0f}M"
            col = pal.hot if v >= 16.0 else (pal.warn if v >= 8.0 else pal.accent)
            return txt, (v / max(0.1, max_val)) * 100.0, col
        if mode == "cpu":
            v = entry.cpu_pct
            return f"{v:4.1f}%", min(100.0, v), load_color(v, pal)
        v = entry.vram_mib / 1024.0
        txt = f"{v:.1f}G" if v >= 1.0 else f"{entry.vram_mib:.0f}M"
        return txt, (entry.vram_mib / max(1.0, max_val)) * 100.0, pal.accent2

    def step_animation(self, dt: float, elapsed: float) -> bool:
        return self._bar.step_animation(dt, elapsed)

    def apply_theme(self, palette: ThemePalette, bar_style: str | None = None) -> None:
        self._palette = palette
        self._name.setStyleSheet(f"color: {palette.text_primary};")
        self._bar.apply_theme(palette, bar_style)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.RightButton or self._entry is None:
            super().mouseReleaseEvent(event)
            return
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

    @staticmethod
    def _copy(text: str) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(text)

    @staticmethod
    def _strip_exe(name: str) -> str:
        return name[:-4] if name.endswith(".exe") else name

    @staticmethod
    def _cmd_prefix_matches(live_cmd: str, exp_cmd: str, allow_truncated: bool = False) -> bool:
        if not exp_cmd:
            return False
        if live_cmd == exp_cmd or live_cmd.startswith(exp_cmd + " "):
            return True
        return allow_truncated and len(exp_cmd) >= 40 and live_cmd.startswith(exp_cmd)

    @classmethod
    def _matches_expected_process(
        cls, entry: TopProcessEntry, live_name: str, live_argv: list[str]
    ) -> bool:
        live_cmd = " ".join(live_argv).lower() if live_argv else live_name
        exp_cmd = entry.cmd_short.strip().lower()
        exp_exe = os.path.basename(exp_cmd.split()[0]).lower() if exp_cmd else ""
        exp_base = cls._strip_exe(exp_exe)
        if exp_cmd and (exp_base in _INTERP_NAMES or exp_base.startswith("python3.")):
            return cls._cmd_prefix_matches(live_cmd, exp_cmd, allow_truncated=True)

        if live_name and live_name == entry.name.strip().lower():
            return True
        live_exe = os.path.basename(live_argv[0]).lower() if live_argv else ""
        if exp_base and exp_base in (cls._strip_exe(live_name), cls._strip_exe(live_exe)):
            return True
        return cls._cmd_prefix_matches(live_cmd, exp_cmd)

    def _verify_live_process(self, entry: TopProcessEntry):
        import psutil

        try:
            proc = psutil.Process(entry.pid)
            exp_ct = float(getattr(entry, "create_time", 0.0) or 0.0)
            if exp_ct > 0.0 and abs(float(proc.create_time()) - exp_ct) >= 1.0:
                QMessageBox.warning(
                    self,
                    "Process Changed",
                    f"PID {entry.pid} start time changed (PID reused); aborting SIGTERM.",
                )
                return None
            live_name = (proc.name() or "").strip().lower()
            try:
                live_argv = [str(a) for a in (proc.cmdline() or []) if a]
            except psutil.AccessDenied:
                live_argv = []
        except (psutil.Error, OSError) as exc:
            QMessageBox.warning(self, "Terminate Failed", f"Could not verify PID {entry.pid}: {exc}")
            return None

        if not self._matches_expected_process(entry, live_name, live_argv):
            QMessageBox.warning(
                self,
                "Process Changed",
                f"PID {entry.pid} is now '{live_name}' instead of '{entry.name}'; aborting SIGTERM.",
            )
            return None
        return proc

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
        if ans != QMessageBox.StandardButton.Yes:
            return
        proc = self._verify_live_process(entry)
        if proc is None:
            return
        import psutil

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
        self._mode = "ram"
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
        lay.addLayout(self._build_controls(palette))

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

    def _build_controls(self, palette: ThemePalette) -> QHBoxLayout:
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
        return ctrl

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

    def _update_dcc_banner(self, snap: ProcessDccSnapshot) -> None:
        pal = self._palette
        if not snap.active_dccs:
            self._dcc_bar.setVisible(False)
            return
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

    def update_processes(self, snap: ProcessDccSnapshot, animate: bool = True) -> tuple[str, str | None]:
        self._last_snap = snap
        pal = self._palette
        self._update_dcc_banner(snap)

        self._shader_tag.setVisible(snap.shader_workers > 0)
        if snap.shader_workers > 0:
            self._shader_tag.setText(f"SHADERS ×{snap.shader_workers}")
            self._shader_tag.set_tag_color(pal.warn)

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
            return f"DCC: {top_d.app.upper()} {top_d.ram_gib:.1f}G{s_sh}", None
        if snap.top_ram:
            top_p = snap.top_ram[0]
            return f"TOP: {top_p.name.upper()[:11]} {top_p.ram_gib:.1f}G", None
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
        if self._last_snap is None:
            return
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
