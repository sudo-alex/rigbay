"""Hardware auto-discovery engine — dynamically generates Rigbay modules from detected hardware."""

from __future__ import annotations

from dataclasses import dataclass, field
import glob
from pathlib import Path
import shutil
import sys

import psutil

from .collectors import GpuCollector, NetworkCollector, StorageCollector, SystemCollector
from .collectors.system import wait_initial_hwmon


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


def _detect_battery() -> bool:
    if sys.platform.startswith("linux"):
        for p in glob.glob("/sys/class/power_supply/BAT*"):
            if Path(p, "capacity").exists():
                return True
    try:
        bat = psutil.sensors_battery()
        if bat is not None:
            return True
    except Exception:
        pass
    return False


def _detect_pkg_sources() -> list[str]:
    sources: list[str] = []
    if sys.platform == "win32":
        sources.append("win")
        if (Path.home() / "scoop" / "apps").is_dir():
            sources.append("scoop")
        sources.append("pip")
        if (Path.home() / ".cargo").exists() or shutil.which("cargo"):
            sources.append("cargo")
        return sources
    if sys.platform == "darwin":
        if shutil.which("brew"):
            sources.append("brew")
        if Path("/Applications").is_dir():
            sources.append("app")
        sources.append("pip")
        if (Path.home() / ".cargo").exists() or shutil.which("cargo"):
            sources.append("cargo")
        return sources

    if shutil.which("dpkg-query"):
        sources.extend(["apt-manual", "apt-all"])
    elif shutil.which("rpm"):
        sources.append("rpm")
    elif shutil.which("pacman"):
        sources.append("pacman")
    if shutil.which("snap"):
        sources.append("snap")
    if shutil.which("flatpak"):
        sources.append("flatpak")
    if shutil.which("python3") or sys.executable:
        sources.append("pip")
    if (Path.home() / ".cargo").exists() or shutil.which("cargo"):
        sources.append("cargo")
    return sources


def probe_hardware(
    gpu_col: GpuCollector | None = None,
    sys_col: SystemCollector | None = None,
    sto_col: StorageCollector | None = None,
    net_col: NetworkCollector | None = None,
) -> HardwareProfile:
    """Inspect real machine hardware once at startup and generate the optimal module layout."""
    own_gpu = gpu_col is None
    gc = gpu_col or GpuCollector()
    sc = sys_col or SystemCollector()
    stc = sto_col or StorageCollector()
    nc = net_col or NetworkCollector()

    try:
        gc.wait_initial(0.6)
        wait_initial_hwmon(0.35)
        gpus = gc.sample()
        sys_snap = sc.sample(gpus)
        sto_snap = stc.sample(sys_snap.nvme_temps)
        net_snap = nc.sample()
    finally:
        if own_gpu:
            gc.close()

    has_battery = _detect_battery()
    has_network = bool(net_snap.interfaces or net_snap.services)
    pkg_sources = _detect_pkg_sources()
    nvme_count = sum(1 for d in sto_snap.disks if d.device.startswith("nvme"))
    total_vram_gib = sum(g.vram_total_mib for g in gpus) / 1024.0
    non_cpu_sensors = [t for t in sys_snap.temps if t.category in ("board", "nic", "nvme")]
    has_thermals = bool(non_cpu_sensors or sys_snap.fans or sys_snap.cpu.temp_c is not None)

    modules: list[ModuleSpec] = []
    idx = 1

    def add_mod(mid: str, kind: str, title: str, expanded: bool = True, gpu_index: int = -1) -> None:
        nonlocal idx
        modules.append(
            ModuleSpec(
                id=mid,
                code=f"{idx:02d}",
                kind=kind,
                title=title,
                gpu_index=gpu_index,
                default_expanded=expanded,
            )
        )
        idx += 1

    # 1) One dedicated collapsible bay per detected GPU (concise header title)
    for g in gpus:
        concise = g.short_name.replace(" Blackwell Max-Q", "").replace(" Blackwell", "")
        add_mod(
            f"gpu:{g.index}",
            "gpu",
            f"GPU {g.index} // {concise.upper()}",
            expanded=True,
            gpu_index=g.index,
        )

    # 2) CPU bay
    add_mod("cpu", "cpu", f"CPU // {sys_snap.cpu.model.upper()}", expanded=True)

    # 3) Thermals & Fans (only if sensors/fans detected)
    if has_thermals:
        add_mod("thermals", "thermals", "THERMALS & FANS", expanded=False)

    # 4) Memory & Swap
    mem_title = "MEMORY & SWAP" if sys_snap.memory.swap_total_gib > 0.05 else "MEMORY"
    add_mod("memory", "memory", mem_title, expanded=True)

    # 5) Laptop Battery (only if present)
    if has_battery:
        add_mod("battery", "battery", "POWER & BATTERY", expanded=True)

    # 6) Storage & Live IOPS (only if disks or mounts exist)
    if sto_snap.disks or sto_snap.mounts:
        add_mod("storage", "storage", "STORAGE & IOPS", expanded=True)

    # 7) Network Throughput & Local Services (auto-detected)
    if has_network:
        add_mod("network", "network", "NETWORK & SERVICES", expanded=False)

    # 8) Top Processes & Active VFX/3D DCC Pipeline Monitor
    add_mod("processes", "processes", "TOP PROCESSES & DCC", expanded=False)

    # 9) Disk Space Breakdown (lazy-loaded on expand)
    add_mod("diskmap", "diskmap", "DISK SPACE BREAKDOWN", expanded=False)

    # 10) Installed Packages (lazy-loaded on expand, only if package managers exist)
    if pkg_sources:
        add_mod("packages", "packages", "INSTALLED PACKAGES", expanded=False)

    # Auto-generated smart view presets adapted to this machine's hardware!
    all_ids = [m.id for m in modules]
    presets: dict[str, dict[str, bool]] = {}

    # ALL: primary live telemetry expanded, deep inspectors collapsed
    presets["ALL"] = {m.id: m.default_expanded for m in modules}

    # LLM preset (auto-generated if >= 16 GiB VRAM or multi-GPU)
    if gpus and (total_vram_gib >= 16.0 or len(gpus) >= 2):
        presets["LLM"] = {
            mid: (mid.startswith("gpu:") or mid in ("memory", "storage"))
            for mid in all_ids
        }

    # DCC preset (Workstation / VFX / 3D: GPUs if present + CPU + Memory/Swap + Storage IOPS + Top Processes & DCC)
    presets["DCC"] = {
        mid: (mid.startswith("gpu:") or mid in ("cpu", "memory", "storage", "processes"))
        for mid in all_ids
    }

    # GAME preset (primary GPU + CPU + Thermals)
    if gpus:
        presets["GAME"] = {
            mid: (mid in ("gpu:0", "cpu", "thermals"))
            for mid in all_ids
        }

    # MINI: every category collapsed to a crisp 1-line live telemetry bar!
    presets["MINI"] = {mid: False for mid in all_ids}

    # AUDIT: storage breakdown + packages + storage mounts
    presets["AUDIT"] = {
        mid: (mid in ("storage", "diskmap", "packages"))
        for mid in all_ids
    }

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
