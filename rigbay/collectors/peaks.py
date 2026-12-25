"""Session benchmark peak-hold tracker with 1-click Markdown rig report export."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .gpu import GpuMetrics
from .llm import LlmMetrics
from .storage import StorageSnapshot
from .system import SystemSnapshot


@dataclass
class SessionPeaks:
    started_ts: float = field(default_factory=time.monotonic)
    samples: int = 0
    max_gpu_temp_c: dict[int, float] = field(default_factory=dict)
    max_gpu_util_pct: dict[int, float] = field(default_factory=dict)
    max_gpu_vram_gib: dict[int, float] = field(default_factory=dict)
    max_cpu_temp_c: float | None = None
    max_cpu_util_pct: float = 0.0
    max_rig_power_w: float = 0.0
    max_tok_per_s: float = 0.0
    max_io_mb_s: float = 0.0
    min_ram_avail_gib: float | None = None
    max_swap_used_gib: float = 0.0


class SessionPeakTracker:
    """Tracks run-long highs/lows across GPU/CPU/RAM/IOPS/Power/LLM for benchmarking & diagnostics."""

    def __init__(self) -> None:
        self._peaks = SessionPeaks()

    @property
    def peaks(self) -> SessionPeaks:
        return self._peaks

    def reset(self) -> None:
        self._peaks = SessionPeaks()

    def update(
        self,
        gpus: list[GpuMetrics],
        sys_snap: SystemSnapshot,
        sto_snap: StorageSnapshot,
        llm: LlmMetrics | None = None,
    ) -> SessionPeaks:
        pk = self._peaks
        pk.samples += 1

        tot_pwr = 0.0
        for g in gpus:
            if g.temp_c is not None:
                pk.max_gpu_temp_c[g.index] = max(pk.max_gpu_temp_c.get(g.index, 0.0), g.temp_c)
            pk.max_gpu_util_pct[g.index] = max(pk.max_gpu_util_pct.get(g.index, 0.0), g.util_gpu_pct)
            pk.max_gpu_vram_gib[g.index] = max(pk.max_gpu_vram_gib.get(g.index, 0.0), g.vram_used_mib / 1024.0)
            tot_pwr += g.power_w or 0.0
        pk.max_rig_power_w = max(pk.max_rig_power_w, tot_pwr)

        if sys_snap.cpu.temp_c is not None:
            pk.max_cpu_temp_c = (
                sys_snap.cpu.temp_c if pk.max_cpu_temp_c is None else max(pk.max_cpu_temp_c, sys_snap.cpu.temp_c)
            )
        pk.max_cpu_util_pct = max(pk.max_cpu_util_pct, sys_snap.cpu.util_total_pct)

        av = sys_snap.memory.available_gib
        pk.min_ram_avail_gib = av if pk.min_ram_avail_gib is None else min(pk.min_ram_avail_gib, av)
        pk.max_swap_used_gib = max(pk.max_swap_used_gib, sys_snap.memory.swap_used_gib)

        io_mb = sto_snap.total_read_mb_s + sto_snap.total_write_mb_s
        pk.max_io_mb_s = max(pk.max_io_mb_s, io_mb)

        if llm is not None and llm.active:
            pk.max_tok_per_s = max(pk.max_tok_per_s, llm.tok_per_s, llm.session_peak_tok_s)

        return pk

    def summary_line(self) -> str:
        pk = self._peaks
        parts: list[str] = []
        g_bits = [f"G{idx} {pk.max_gpu_temp_c[idx]:.0f}°" for idx in sorted(pk.max_gpu_temp_c.keys())]
        if g_bits:
            parts.append(" ".join(g_bits))
        if pk.max_cpu_temp_c is not None:
            parts.append(f"C {pk.max_cpu_temp_c:.0f}°")
        if pk.max_rig_power_w > 0:
            parts.append(f"{pk.max_rig_power_w:.0f}W")
        if pk.max_tok_per_s >= 0.5:
            parts.append(f"{pk.max_tok_per_s:.0f}t/s")
        if pk.min_ram_avail_gib is not None:
            parts.append(f"RAM≥{pk.min_ram_avail_gib:.1f}G")
        return " · ".join(parts) or "COLLECTING…"

    def to_markdown_report(self, hostname: str, rig_tag: str) -> str:
        pk = self._peaks
        dur_m = max(0, int((time.monotonic() - pk.started_ts) // 60))
        lines = [
            f"### Rigbay Session Peak Report — `{hostname}` ({rig_tag})",
            f"- **Duration**: {dur_m}m ({pk.samples} samples)",
        ]
        for idx in sorted(pk.max_gpu_util_pct.keys()):
            t = f"{pk.max_gpu_temp_c[idx]:.0f}°C" if idx in pk.max_gpu_temp_c else "—"
            u = pk.max_gpu_util_pct.get(idx, 0.0)
            v = pk.max_gpu_vram_gib.get(idx, 0.0)
            lines.append(f"- **GPU {idx} Peak**: `{t}` · `{u:.0f}%` util · `{v:.1f} GiB` VRAM")
        cpu_t = f"{pk.max_cpu_temp_c:.0f}°C" if pk.max_cpu_temp_c is not None else "—"
        lines.append(f"- **CPU Peak**: `{cpu_t}` · `{pk.max_cpu_util_pct:.0f}%` util")
        if pk.max_rig_power_w > 0:
            lines.append(f"- **Peak GPU Rig Power**: `{pk.max_rig_power_w:.0f} W`")
        if pk.min_ram_avail_gib is not None:
            lines.append(f"- **RAM Min Available**: `{pk.min_ram_avail_gib:.1f} GiB` (Max Swap `{pk.max_swap_used_gib:.1f} GiB`)")
        if pk.max_io_mb_s >= 1.0:
            lines.append(f"- **Peak Storage Throughput**: `{pk.max_io_mb_s:.1f} MB/s`")
        if pk.max_tok_per_s >= 0.5:
            lines.append(f"- **Peak Local-LLM Decode**: `{pk.max_tok_per_s:.1f} tok/s`")
        return "\n".join(lines)
