"""Lightweight system telemetry collectors for Rigbay."""

from .dcc import (
    DccAppStatus,
    DccCacheStatus,
    ProcessDccCollector,
    ProcessDccSnapshot,
    TopProcessEntry,
    classify_dcc_app,
    discover_dcc_cache_paths,
)
from .gpu import GpuCollector, GpuMetrics, GpuProcess, parse_macos_ioreg_gpu
from .llm import LlmCollector, LlmMetrics, parse_prometheus_metrics, shorten_model_name
from .network import (
    InterfaceMetrics,
    ListeningService,
    NetworkCollector,
    NetworkSnapshot,
    parse_proc_net_dev,
    parse_proc_net_tcp,
)
from .packages import PackageCollector, PackageEntry, PackageInventory
from .peaks import SessionPeaks, SessionPeakTracker
from .storage import (
    DirEntryUsage,
    DiskIoMetrics,
    DiskUsageScanner,
    MountMetrics,
    ReclaimItem,
    StorageCollector,
    StorageSnapshot,
    detect_old_kernels_from_dpkg_status,
)
from .system import (
    CpuMetrics,
    FanReading,
    MemoryMetrics,
    SystemCollector,
    SystemSnapshot,
    TempReading,
    parse_librehardwaremonitor_json,
    parse_proc_stat_cores,
)

__all__ = [
    "CpuMetrics",
    "DccAppStatus",
    "DccCacheStatus",
    "DirEntryUsage",
    "DiskIoMetrics",
    "DiskUsageScanner",
    "FanReading",
    "GpuCollector",
    "GpuMetrics",
    "GpuProcess",
    "InterfaceMetrics",
    "ListeningService",
    "LlmCollector",
    "LlmMetrics",
    "MemoryMetrics",
    "MountMetrics",
    "NetworkCollector",
    "NetworkSnapshot",
    "PackageCollector",
    "PackageEntry",
    "PackageInventory",
    "ProcessDccCollector",
    "ProcessDccSnapshot",
    "ReclaimItem",
    "SessionPeakTracker",
    "SessionPeaks",
    "StorageCollector",
    "StorageSnapshot",
    "SystemCollector",
    "SystemSnapshot",
    "TempReading",
    "TopProcessEntry",
    "classify_dcc_app",
    "detect_old_kernels_from_dpkg_status",
    "discover_dcc_cache_paths",
    "parse_librehardwaremonitor_json",
    "parse_macos_ioreg_gpu",
    "parse_proc_net_dev",
    "parse_proc_net_tcp",
    "parse_proc_stat_cores",
    "parse_prometheus_metrics",
    "shorten_model_name",
]
