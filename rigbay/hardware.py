"""Hardware auto-discovery engine — dynamically generates Rigbay modules from detected hardware."""

from __future__ import annotations

from dataclasses import dataclass, field
import glob
import logging
from pathlib import Path
import re
import shutil
import sys

import psutil

from .collectors import GpuCollector, NetworkCollector, StorageCollector, SystemCollector
from .collectors.system import wait_initial_hwmon
from .platform_os import IS_LINUX, IS_MACOS, IS_WINDOWS

logger = logging.getLogger(__name__)
_GPU_SUFFIX_RE = re.compile(r"\s+(?:Max-Q|Workstation\s+Edition|Laptop\s+GPU)\b", re.IGNORECASE)


@dataclass(frozen=True)
class ModuleSpec:
    """Declarative specification for one auto-generated collapsible HUD module."""

    id: str           # stable key, e.g. "gpu:0", "gpu:1", "cpu", "thermals", "memory", "storage", "diskmap", "packages"
    code: str         # display index, e.g. "01", "02"
    kind: str         # "gpu" | "cpu" | "thermals" | "memory" | "storage" | "battery" | "diskmap" | "packages"
    title: str        # e.g. "GPU 0 // RTX 4090"
    gpu_index: int = -1
    default_expanded: bool = True


@dataclass
class HardwareProfile:
    hostname: str
    cpu_model: str
    cpu_cores: int
    ram_gib: float
    has_swap: bool
    gpu_count: int
    gpu_names: list[str]
    total_vram_gib: float
    disk_count: int
    nvme_count: int
    has_thermals_or_fans: bool
    has_battery: bool
    has_network: bool
    pkg_sources: list[str]
    modules: list[ModuleSpec] = field(default_factory=list)
    preset_views: dict[str, dict[str, bool]] = field(default_factory=dict)

    @property
    def summary_tag(self) -> str:
        parts: list[str] = []
        if self.gpu_count > 0:
            parts.append(f"{self.gpu_count}xGPU")
        parts.append(f"{self.cpu_cores}C")
        parts.append(f"{self.ram_gib:.0f}G")
        if self.nvme_count > 0:
            parts.append(f"{self.nvme_count}xNVMe")
        elif self.disk_count > 0:
            parts.append(f"{self.disk_count}xDSK")
        if self.has_battery:
            parts.append("BAT")
        return " · ".join(parts)


def _read_sys_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError as exc:
        logger.debug("Failed reading %s: %s", path, exc)
        return None


def _combine_battery_statuses(statuses: list[str]) -> str:
    if "CHARGING" in statuses:
        return "CHARGING"
    if "DISCHARGING" in statuses:
        return "DISCHARGING"
    if statuses and all(s == "FULL" for s in statuses):
        return "FULL"
    if "NOT CHARGING" in statuses:
        return "NOT CHARGING"
    for st in statuses:
        if st and st != "UNKNOWN":
            return st
    return "UNKNOWN"


def _read_single_battery(bdir: Path) -> tuple[str, float, float | None, str] | None:
    if _read_sys_text(bdir / "present") == "0":
        return None
    cap_s = _read_sys_text(bdir / "capacity")
    if cap_s is None:
        return None
    try:
        cap = max(0.0, min(100.0, float(cap_s)))
    except ValueError as exc:
        logger.debug("Invalid battery capacity %r in %s: %s", cap_s, bdir, exc)
        return None

    weight: float | None = None
    for wfile in ("energy_full", "charge_full"):
        w_s = _read_sys_text(bdir / wfile)
        if w_s is None:
            continue
        try:
            w_val = float(w_s)
            if w_val > 0.0:
                weight = w_val
                break
        except ValueError:
            pass
    status_s = (_read_sys_text(bdir / "status") or "UNKNOWN").upper()
    return bdir.name, cap, weight, status_s


def read_linux_battery_summary(base_glob: str = "/sys/class/power_supply/BAT*") -> tuple[str, float, str] | None:
    """Aggregate capacity and status across all present Linux BAT* power_supply entries."""
    entries: list[tuple[str, float, float | None, str]] = []
    for raw_path in sorted(glob.glob(base_glob)):
        item = _read_single_battery(Path(raw_path))
        if item is not None:
            entries.append(item)

    if not entries:
        return None

    names = [e[0] for e in entries]
    label = names[0] if len(names) == 1 else ("+".join(names) if len(names) <= 2 else f"BATx{len(names)}")
    if all(e[2] is not None and e[2] > 0.0 for e in entries):
        total_w = sum(float(e[2] or 0.0) for e in entries)
        avg_cap = sum(e[1] * float(e[2] or 0.0) for e in entries) / total_w
    else:
        avg_cap = sum(e[1] for e in entries) / len(entries)
    return label, avg_cap, _combine_battery_statuses([e[3] for e in entries])


def _detect_battery() -> bool:
    if IS_LINUX and read_linux_battery_summary() is not None:
        return True
    try:
        return psutil.sensors_battery() is not None
    except (OSError, RuntimeError, NotImplementedError) as exc:
        logger.debug("psutil.sensors_battery() failed: %s", exc)
    return False


def _has_cargo() -> bool:
    return (Path.home() / ".cargo").exists() or bool(shutil.which("cargo"))


def _detect_linux_pkg_sources() -> list[str]:
    sources: list[str] = []
    if shutil.which("dpkg-query"):
        sources.extend(["apt-manual", "apt-all"])
    elif shutil.which("rpm"):
        sources.append("rpm")
    elif shutil.which("pacman"):
        sources.append("pacman")
    for mgr in ("snap", "flatpak"):
        if shutil.which(mgr):
            sources.append(mgr)
    if shutil.which("python3") or sys.executable:
        sources.append("pip")
    if _has_cargo():
        sources.append("cargo")
    return sources


def _detect_pkg_sources() -> list[str]:
    if IS_WINDOWS:
        sources = ["win"]
        if (Path.home() / "scoop" / "apps").is_dir():
            sources.append("scoop")
        sources.append("pip")
        if _has_cargo():
            sources.append("cargo")
        return sources
    if IS_MACOS:
        sources = []
        if shutil.which("brew"):
            sources.append("brew")
        if Path("/Applications").is_dir():
            sources.append("app")
        sources.append("pip")
        if _has_cargo():
            sources.append("cargo")
        return sources
    return _detect_linux_pkg_sources()


def _concise_gpu_title(short_name: str) -> str:
    stripped = _GPU_SUFFIX_RE.sub("", short_name).strip()
    return (stripped or short_name).upper()


def _build_module_specs(
    gpus: list,
    sys_snap,
    sto_snap,
    has_battery: bool,
    has_network: bool,
    has_thermals: bool,
    pkg_sources: list[str],
) -> list[ModuleSpec]:
    specs: list[tuple[str, str, str, bool, int]] = []
    for g in gpus:
        specs.append((f"gpu:{g.index}", "gpu", f"GPU {g.index} // {_concise_gpu_title(g.short_name)}", True, g.index))
    specs.append(("cpu", "cpu", f"CPU // {sys_snap.cpu.model.upper()}", True, -1))
    if has_thermals:
        specs.append(("thermals", "thermals", "THERMALS & FANS", False, -1))
    mem_title = "MEMORY & SWAP" if sys_snap.memory.swap_total_gib > 0.05 else "MEMORY"
    specs.append(("memory", "memory", mem_title, True, -1))
    if has_battery:
        specs.append(("battery", "battery", "POWER & BATTERY", True, -1))
    if sto_snap.disks or sto_snap.mounts:
        specs.append(("storage", "storage", "STORAGE & IOPS", True, -1))
    if has_network:
        specs.append(("network", "network", "NETWORK & SERVICES", False, -1))
    specs.append(("processes", "processes", "TOP PROCESSES & DCC", False, -1))
    specs.append(("diskmap", "diskmap", "DISK SPACE BREAKDOWN", False, -1))
    if pkg_sources:
        specs.append(("packages", "packages", "INSTALLED PACKAGES", False, -1))

    return [
        ModuleSpec(id=mid, code=f"{idx:02d}", kind=kind, title=title, gpu_index=gpu_idx, default_expanded=exp)
        for idx, (mid, kind, title, exp, gpu_idx) in enumerate(specs, start=1)
    ]


def _build_preset_views(
    modules: list[ModuleSpec],
    gpus: list,
    sys_snap,
    total_vram_gib: float,
) -> dict[str, dict[str, bool]]:
    all_ids = [m.id for m in modules]
    presets: dict[str, dict[str, bool]] = {
        "ALL": {m.id: m.default_expanded for m in modules},
        "DCC": {mid: (mid.startswith("gpu:") or mid in ("cpu", "memory", "storage", "processes")) for mid in all_ids},
        "MINI": {mid: False for mid in all_ids},
        "AUDIT": {mid: (mid in ("storage", "diskmap", "packages")) for mid in all_ids},
    }
    is_mac_unified = IS_MACOS and sys_snap.memory.total_gib >= 16.0
    if gpus and (total_vram_gib >= 16.0 or len(gpus) >= 2 or is_mac_unified):
        presets["LLM"] = {mid: (mid.startswith("gpu:") or mid in ("memory", "storage")) for mid in all_ids}
    if gpus:
        presets["GAME"] = {mid: (mid in ("gpu:0", "cpu", "thermals")) for mid in all_ids}
    return presets


def probe_hardware(
    gpu_col: GpuCollector | None = None,
    sys_col: SystemCollector | None = None,
    sto_col: StorageCollector | None = None,
    net_col: NetworkCollector | None = None,
) -> HardwareProfile:
    """Inspect real machine hardware once at startup and generate the optimal module layout."""
    own_gpu, own_sto = gpu_col is None, sto_col is None
    gc = gpu_col or GpuCollector()
    sc = sys_col or SystemCollector()
    stc = sto_col or StorageCollector()
    nc = net_col or NetworkCollector()
    try:
        gc.wait_initial(0.6)
        wait_initial_hwmon(0.35)
        if hasattr(stc, "wait_initial"):
            stc.wait_initial(0.6)
        gpus = gc.sample()
        sys_snap = sc.sample(gpus)
        sto_snap = stc.sample(sys_snap.nvme_temps)
        net_snap = nc.sample()
    finally:
        if own_gpu:
            gc.close()
        if own_sto and hasattr(stc, "close"):
            stc.close()

    has_battery = _detect_battery()
    has_network = bool(net_snap.interfaces or net_snap.services)
    pkg_sources = _detect_pkg_sources()
    nvme_count = sum(1 for d in sto_snap.disks if "nvme" in d.device.lower() or "nvme" in d.model.lower())
    total_vram_gib = sum(g.vram_total_mib for g in gpus) / 1024.0
    non_cpu_sensors = [t for t in sys_snap.temps if t.category in ("board", "nic", "nvme")]
    has_thermals = bool(non_cpu_sensors or sys_snap.fans or sys_snap.cpu.temp_c is not None)

    modules = _build_module_specs(gpus, sys_snap, sto_snap, has_battery, has_network, has_thermals, pkg_sources)
    presets = _build_preset_views(modules, gpus, sys_snap, total_vram_gib)
    return HardwareProfile(
        hostname=sys_snap.hostname,
        cpu_model=sys_snap.cpu.model,
        cpu_cores=sys_snap.cpu.cores_logical,
        ram_gib=sys_snap.memory.total_gib,
        has_swap=sys_snap.memory.swap_total_gib > 0.05,
        gpu_count=len(gpus),
        gpu_names=[g.short_name for g in gpus],
        total_vram_gib=total_vram_gib,
        disk_count=len(sto_snap.disks),
        nvme_count=nvme_count,
        has_thermals_or_fans=has_thermals,
        has_battery=has_battery,
        has_network=has_network,
        pkg_sources=pkg_sources,
        modules=modules,
        preset_views=presets,
    )
