"""Telemetry evaluation, caution rules, tray tooltip formatting, and UI body dispatch."""

from __future__ import annotations

from typing import Any

from ..collectors import (
    GpuMetrics,
    LlmMetrics,
    NetworkSnapshot,
    ProcessDccSnapshot,
    StorageSnapshot,
    SystemSnapshot,
)
from ..config import AlertThresholds


def format_uptime(seconds: float) -> str:
    """Format uptime seconds into a compact HUD header label."""
    mins = int(seconds // 60)
    days, rem = divmod(mins, 1440)
    hours, mins = divmod(rem, 60)
    if days > 0:
        return f"UP {days}d{hours:02d}h"
    return f"UP {hours}h{mins:02d}m"


def pick_llm_gpu_index(gpus: list[GpuMetrics], llm_snap: LlmMetrics | None) -> int:
    """Pick the GPU index hosting the active LLM workload (or -1 if inactive)."""
    if not gpus or llm_snap is None or not llm_snap.active:
        return -1
    for g in gpus:
        if any(p.tag == "LLM" for p in g.processes):
            return g.index
    return max(gpus, key=lambda x: x.vram_used_mib).index


def evaluate_gpu_cautions(
    gpus: list[GpuMetrics], thr: AlertThresholds, alerts: list[str], keys: list[str]
) -> str:
    """Evaluate per-GPU thermal and VRAM caution alerts."""
    target = ""
    for g in gpus:
        if g.temp_c is not None and g.temp_c >= thr.gpu_temp_c:
            alerts.append(f"GPU{g.index} {g.temp_c:.0f}°C")
            keys.append(f"gpu_temp:{g.index}")
            target = target or f"gpu:{g.index}"
        if g.vram_pct >= thr.vram_pct:
            alerts.append(f"GPU{g.index} VRAM {g.vram_pct:.0f}%")
            keys.append(f"gpu_vram:{g.index}")
            target = target or f"gpu:{g.index}"
    return target


def evaluate_cautions(
    gpus: list[GpuMetrics],
    sys_snap: SystemSnapshot,
    sto_snap: StorageSnapshot,
    thr: AlertThresholds,
    proc_snap: ProcessDccSnapshot | None = None,
) -> tuple[list[str], str, list[str]]:
    """Evaluate all threshold-based thermal, VRAM, RAM, and NVMe caution alerts."""
    alerts: list[str] = []
    keys: list[str] = []
    target = evaluate_gpu_cautions(gpus, thr, alerts, keys)
    if sys_snap.cpu.temp_c is not None and sys_snap.cpu.temp_c >= thr.cpu_temp_c:
        alerts.append(f"CPU {sys_snap.cpu.temp_c:.0f}°C")
        keys.append("cpu_temp")
        target = target or "cpu"
    eff_ram = min(
        thr.ram_avail_gib,
        max(1.0, sys_snap.memory.total_gib * 0.15) if sys_snap.memory.total_gib > 0 else thr.ram_avail_gib,
    )
    if sys_snap.memory.available_gib < eff_ram:
        dcc_tag = f"{proc_snap.active_dccs[0].app.upper()} OOM: " if (proc_snap and proc_snap.active_dccs) else ""
        alerts.append(f"{dcc_tag}RAM {sys_snap.memory.available_gib:.1f}G AVAIL")
        keys.append("ram_low")
        target = target or "memory"
    for d in sto_snap.disks:
        if d.temp_c is not None and d.temp_c >= thr.nvme_temp_c:
            alerts.append(f"{d.device.upper()} {d.temp_c:.0f}°C")
            keys.append(f"nvme_temp:{d.device}")
            target = target or "storage"
    return alerts, target, keys


def format_tray_tooltip(
    gpus: list[GpuMetrics],
    sys_snap: SystemSnapshot,
    llm_snap: LlmMetrics | None = None,
    caution_alerts: list[str] | None = None,
) -> str:
    """Format a compact multi-line tooltip for the system tray icon."""
    parts: list[str] = []
    for g in gpus[:2]:
        g_t = f"{g.temp_c:.0f}°C " if g.temp_c is not None else ""
        parts.append(f"G{g.index} {g_t}{g.util_gpu_pct:.0f}%")
    cpu = sys_snap.cpu
    cpu_t = f"{cpu.temp_c:.0f}°C " if cpu.temp_c is not None else ""
    parts.append(f"CPU {cpu_t}{cpu.util_total_pct:.0f}%")
    mem = sys_snap.memory
    parts.append(f"RAM {mem.used_app_gib:.0f}/{mem.total_gib:.0f}G")
    if llm_snap is not None and llm_snap.active and llm_snap.tok_per_s >= 0.5:
        parts.append(f"{llm_snap.tok_per_s:.1f} tok/s")
    prefix = "⚠ Rigbay" if caution_alerts else "Rigbay"
    tip = f"{prefix} · " + " · ".join(parts)
    if caution_alerts:
        tip += "\n" + " · ".join(caution_alerts[:2])
    tip += "\nLeft-click: Show/Hide · Middle-click: Edge Bar"
    return tip


def _set_sec_summary(win: Any, sec_id: str, summary_alert: tuple[str, str | None]) -> None:
    sec = win._sections.get(sec_id)
    if sec is not None:
        sec.set_summary(*summary_alert)


def _update_core_bodies(win: Any, sys_snap: SystemSnapshot, animate: bool) -> None:
    if win._cpu_body is not None:
        _set_sec_summary(win, "cpu", win._cpu_body.update_cpu(sys_snap, animate=animate))
    if win._thermals_body is not None:
        _set_sec_summary(win, "thermals", win._thermals_body.update_thermals(sys_snap))
    if win._memory_body is not None:
        _set_sec_summary(win, "memory", win._memory_body.update_memory(sys_snap, animate=animate))
    if win._battery_body is not None:
        _set_sec_summary(win, "battery", win._battery_body.update_battery(animate=animate))


def _update_io_proc_bodies(
    win: Any,
    sto_snap: StorageSnapshot,
    net_snap: NetworkSnapshot | None,
    proc_snap: ProcessDccSnapshot | None,
    animate: bool,
) -> None:
    if win._storage_body is not None:
        _set_sec_summary(win, "storage", win._storage_body.update_storage(sto_snap, animate=animate))
    if win._network_body is not None and net_snap is not None:
        _set_sec_summary(win, "network", win._network_body.update_network(net_snap, animate=animate))
    if win._processes_body is not None and proc_snap is not None:
        _set_sec_summary(win, "processes", win._processes_body.update_processes(proc_snap, animate=animate))


def _update_module_bodies(
    win: Any,
    gpus: list[GpuMetrics],
    sys_snap: SystemSnapshot,
    sto_snap: StorageSnapshot,
    net_snap: NetworkSnapshot | None,
    llm_snap: LlmMetrics | None,
    proc_snap: ProcessDccSnapshot | None,
    llm_gpu_idx: int,
    animate: bool,
) -> None:
    for g in gpus:
        body = win._gpu_bodies.get(g.index)
        if body is not None:
            g_llm = llm_snap if g.index == llm_gpu_idx else None
            _set_sec_summary(win, f"gpu:{g.index}", body.update_gpu(g, llm=g_llm, animate=animate))
    _update_core_bodies(win, sys_snap, animate)
    _update_io_proc_bodies(win, sto_snap, net_snap, proc_snap, animate)


def apply_telemetry_sample(
    win: Any,
    gpus: list[GpuMetrics],
    sys_snap: SystemSnapshot,
    sto_snap: StorageSnapshot,
    net_snap: NetworkSnapshot | None = None,
    llm_snap: LlmMetrics | None = None,
    proc_snap: ProcessDccSnapshot | None = None,
    animate: bool = True,
) -> None:
    """Push a sampled telemetry snapshot to the hero, module bays, cautions, dock bar, and tray."""
    llm_gpu_idx = pick_llm_gpu_index(gpus, llm_snap)
    update_main = (not win._was_ever_shown) or win.isVisible()
    if update_main:
        win._host_meta.setText(
            f"HOST: {sys_snap.hostname.upper()} · AUTO[{win._profile.summary_tag}] · {format_uptime(sys_snap.uptime_s)}"
        )
        win._update_reactive_aura(gpus, sys_snap, llm_snap)
        tot_pwr = sum(g.power_w or 0.0 for g in gpus)
        tot_lim = sum(g.power_limit_w or 0.0 for g in gpus)
        tot_vram_u = sum(g.vram_used_mib for g in gpus) / 1024.0
        tot_vram_t = sum(g.vram_total_mib for g in gpus) / 1024.0
        win._hero.update_summary(
            tot_pwr, tot_lim, tot_vram_u, tot_vram_t,
            sys_snap.cpu.util_total_pct, sys_snap.cpu.temp_c, animate=animate,
            ram_used_gib=sys_snap.memory.used_app_gib, ram_tot_gib=sys_snap.memory.total_gib,
        )
        _update_module_bodies(win, gpus, sys_snap, sto_snap, net_snap, llm_snap, proc_snap, llm_gpu_idx, animate)
        win._peak_strip.set_summary(win._peak_tracker.summary_line())

    caution_alerts, caution_target, caution_keys = win._evaluate_cautions(gpus, sys_snap, sto_snap, proc_snap)
    if update_main and win._caution.set_alerts(caution_alerts, caution_target, alert_keys=caution_keys) and win._cfg.auto_fit:
        win.fit_height_to_content()
    if proc_snap is not None:
        win._handle_auto_profile(proc_snap.workload_mode)
    if win._dock_bar.isVisible() or win._cfg.dock_mode:
        win._dock_bar.update_telemetry(gpus, sys_snap, sto_snap, net_snap, llm_snap, llm_gpu_idx, caution_alerts)
    if win._tray is not None:
        win._tray.setToolTip(format_tray_tooltip(gpus, sys_snap, llm_snap, caution_alerts))
