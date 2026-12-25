"""Zero-subprocess Top Processes & VFX/3D DCC awareness collector (Nuke, Houdini, Unreal, Blender, Maya, Resolve)."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import threading
import time

import psutil

from ..platform_os import IS_MACOS, IS_WINDOWS
from .fs_safety import (
    _allowed_cache_roots,
    _dir_size_fast,
    _has_intermediate_link_under_root,
    _is_link_or_reparse,
    _is_owned_by_current_user,
    _strip_trailing_sep,
    safe_glob_dirs,
    safe_rm_command as _fs_safe_rm_command,
)
from .gpu import GpuMetrics
from .llm import LlmMetrics
from .proc_classify import classify_dcc_app, classify_process_tag

logger = logging.getLogger(__name__)

__all__ = [
    "DccAppStatus",
    "DccCacheStatus",
    "ProcessDccCollector",
    "ProcessDccSnapshot",
    "TopProcessEntry",
    "_allowed_cache_roots",
    "_has_intermediate_link_under_root",
    "_is_link_or_reparse",
    "_is_owned_by_current_user",
    "_strip_trailing_sep",
    "classify_dcc_app",
    "discover_dcc_cache_paths",
    "safe_glob_dirs",
    "safe_rm_command",
]


@dataclass
class TopProcessEntry:
    pid: int
    name: str
    cmd_short: str
    cpu_pct: float
    ram_gib: float
    vram_mib: float = 0.0
    tag: str = ""  # "DCC" | "LLM" | "GAME" | ""
    create_time: float = 0.0


@dataclass
class DccAppStatus:
    app: str            # e.g. "Houdini FX", "Nuke", "Unreal Editor", "Karma XPU"
    role: str           # "COMP" | "SIM/COOK" | "RENDER" | "SHADER" | "3D" | "COLOR" | "TEX" | "DCC"
    pid: int
    cpu_pct: float = 0.0
    ram_gib: float = 0.0
    vram_mib: float = 0.0
    instances: int = 1


@dataclass
class DccCacheStatus:
    app: str            # "NUKE" | "HOUDINI" | "UNREAL" | "BLENDER"
    label: str
    path: str
    size_bytes: int
    command: str
    truncated: bool = False


@dataclass
class ProcessDccSnapshot:
    top_ram: list[TopProcessEntry] = field(default_factory=list)
    top_cpu: list[TopProcessEntry] = field(default_factory=list)
    top_vram: list[TopProcessEntry] = field(default_factory=list)
    active_dccs: list[DccAppStatus] = field(default_factory=list)
    shader_workers: int = 0
    dcc_caches: list[DccCacheStatus] = field(default_factory=list)
    workload_mode: str = "IDLE"  # "DCC" | "GAME" | "LLM" | "IDLE"


def safe_rm_command(
    path: str | Path,
    contents_only: bool = True,
    allowed_roots: list[Path] | None = None,
) -> str | None:
    """Build a safe read-only cleanup command (respects dcc._allowed_cache_roots patch seam)."""
    roots = allowed_roots if allowed_roots is not None else _allowed_cache_roots()
    return _fs_safe_rm_command(path, contents_only=contents_only, allowed_roots=roots)


def _add_dcc_cache(
    out: list[tuple[str, str, str, str]],
    seen: set[str],
    app: str,
    label: str,
    path: str | Path,
    contents_only: bool = True,
) -> None:
    ps = os.path.expanduser(str(path))
    if not ps or not os.path.lexists(ps) or _is_link_or_reparse(ps) or not os.path.isdir(ps):
        return
    if not _is_owned_by_current_user(ps):
        return
    real = os.path.realpath(ps)
    if real in seen:
        return
    cmd = safe_rm_command(ps, contents_only=contents_only)
    if not cmd:
        return
    seen.add(real)
    out.append((app, label, real, cmd))


def _discover_win_dcc_caches(out: list[tuple[str, str, str, str]], seen: set[str], home: Path) -> None:
    local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    temp_dir = Path(os.environ.get("TEMP") or (local_app / "Temp"))
    for hit in safe_glob_dirs(temp_dir, "nuke*"):
        _add_dcc_cache(out, seen, "NUKE", "Nuke Disk Cache", hit, True)
    _add_dcc_cache(out, seen, "NUKE", "Nuke Disk Cache", home / ".nuke" / "TileCache", True)
    for hit in safe_glob_dirs(temp_dir, "houdini_temp*"):
        _add_dcc_cache(out, seen, "HOUDINI", "Houdini Temp Cache", hit, True)
    _add_dcc_cache(
        out, seen, "UNREAL", "Unreal Engine DDC",
        local_app / "UnrealEngine" / "Common" / "DerivedDataCache", True,
    )
    for hit in safe_glob_dirs(temp_dir, "blender_*"):
        _add_dcc_cache(out, seen, "BLENDER", "Blender Temp", hit, False)


def _discover_macos_dcc_caches(out: list[tuple[str, str, str, str]], seen: set[str], home: Path) -> None:
    for root_d in ("/var/tmp", "/tmp"):
        for hit in safe_glob_dirs(root_d, "nuke*"):
            _add_dcc_cache(out, seen, "NUKE", "Nuke Disk Cache", hit, True)
        for hit in safe_glob_dirs(root_d, "houdini_temp*"):
            _add_dcc_cache(out, seen, "HOUDINI", "Houdini Temp Cache", hit, True)
    _add_dcc_cache(out, seen, "NUKE", "Nuke Disk Cache", home / ".nuke" / "TileCache", True)
    _add_dcc_cache(
        out, seen, "UNREAL", "Unreal Engine DDC",
        home / "Library" / "Caches" / "UnrealEngine" / "Common" / "DerivedDataCache", True,
    )


def _discover_linux_dcc_caches(out: list[tuple[str, str, str, str]], seen: set[str], home: Path) -> None:
    for root_d, pat in (("/var/tmp", "nuke-u*"), ("/var/tmp", "nuke*"), ("/tmp", "nuke-u*"), ("/tmp", "nuke*")):
        for hit in safe_glob_dirs(root_d, pat):
            _add_dcc_cache(out, seen, "NUKE", "Nuke Disk Cache", hit, True)
    _add_dcc_cache(out, seen, "NUKE", "Nuke Disk Cache", home / ".nuke" / "TileCache", True)
    for root_d in ("/tmp", "/var/tmp"):
        for hit in safe_glob_dirs(root_d, "houdini_temp*"):
            _add_dcc_cache(out, seen, "HOUDINI", "Houdini Temp Cache", hit, True)
    for ddc in (
        home / ".cache" / "UnrealEngine" / "Common" / "DerivedDataCache",
        home / ".config" / "Epic" / "UnrealEngine" / "Common" / "DerivedDataCache",
    ):
        _add_dcc_cache(out, seen, "UNREAL", "Unreal Engine DDC", ddc, True)
    for hit in safe_glob_dirs("/tmp", "blender_*"):
        _add_dcc_cache(out, seen, "BLENDER", "Blender Temp", hit, False)


def discover_dcc_cache_paths() -> list[tuple[str, str, str, str]]:
    """Return existing (app, label, path, safe_cleanup_cmd) tuples for Nuke, Houdini, Unreal DDC, Blender."""
    out: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    home = Path.home()

    nuke_env = os.environ.get("NUKE_DISK_CACHE", "").strip()
    if nuke_env:
        _add_dcc_cache(out, seen, "NUKE", "Nuke Disk Cache", nuke_env, True)
    h_env = os.environ.get("HOUDINI_TEMP_DIR", "").strip()
    if h_env:
        _add_dcc_cache(out, seen, "HOUDINI", "Houdini Temp Cache", h_env, True)

    if IS_WINDOWS:
        _discover_win_dcc_caches(out, seen, home)
    elif IS_MACOS:
        _discover_macos_dcc_caches(out, seen, home)
    else:
        _discover_linux_dcc_caches(out, seen, home)
    return out


def _build_gpu_pid_maps(gpus: list[GpuMetrics] | None) -> tuple[dict[int, float], dict[int, str]]:
    vram_by_pid: dict[int, float] = {}
    gpu_tag_by_pid: dict[int, str] = {}
    for g in gpus or []:
        for gp in g.processes:
            vram_by_pid[gp.pid] = vram_by_pid.get(gp.pid, 0.0) + gp.vram_mib
            if gp.tag:
                gpu_tag_by_pid[gp.pid] = gp.tag
    return vram_by_pid, gpu_tag_by_pid


def _read_proc_cmdline_and_ctime(proc: psutil.Process) -> tuple[list[str], float]:
    try:
        cmdline_list = [str(a) for a in (proc.cmdline() or [])[:6] if a]
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
        cmdline_list = []
    ct_fn = getattr(proc, "create_time", None)
    try:
        create_time = float(ct_fn() or 0.0) if callable(ct_fn) else 0.0
    except (psutil.Error, OSError, TypeError, ValueError):
        create_time = 0.0
    return cmdline_list, create_time


def _read_proc_candidate(
    proc: psutil.Process,
    cpu_cores: int,
    vram_by_pid: dict[int, float],
    gpu_tag_by_pid: dict[int, str],
) -> tuple[TopProcessEntry, str, str, float] | None:
    try:
        info = proc.info
        pid = int(info["pid"])
        comm = str(info.get("name") or "")
        mem_info = info.get("memory_info")
        ram_gib = (mem_info.rss / (1024.0**3)) if mem_info else 0.0
        raw_cpu = float(info.get("cpu_percent") or 0.0)
        cpu_pct = min(100.0, raw_cpu / cpu_cores)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, TypeError, ValueError):
        return None

    vram_mib = vram_by_pid.get(pid, 0.0)
    if ram_gib < 0.03 and raw_cpu < 2.0 and vram_mib < 25.0:
        return None

    cmdline_list, create_time = _read_proc_cmdline_and_ctime(proc)
    dcc_app, dcc_role = classify_dcc_app(comm, cmdline_list)
    tag = gpu_tag_by_pid.get(pid, "") or ("DCC" if dcc_app else classify_process_tag(comm, cmdline_list))
    disp_name = dcc_app or comm
    if disp_name.lower().startswith("vllm"):
        disp_name = "vLLM Engine"
    entry = TopProcessEntry(
        pid=pid,
        name=disp_name[:22],
        cmd_short=(" ".join(cmdline_list) or comm)[:96],
        cpu_pct=round(cpu_pct, 1),
        ram_gib=round(ram_gib, 2),
        vram_mib=round(vram_mib, 0),
        tag=tag,
        create_time=create_time,
    )
    return entry, dcc_app, dcc_role, raw_cpu


def _accumulate_dcc_group(
    dcc_groups: dict[str, DccAppStatus],
    dcc_app: str,
    dcc_role: str,
    entry: TopProcessEntry,
) -> None:
    grp = dcc_groups.get(dcc_app)
    if grp is None:
        dcc_groups[dcc_app] = DccAppStatus(
            app=dcc_app,
            role=dcc_role,
            pid=entry.pid,
            cpu_pct=entry.cpu_pct,
            ram_gib=entry.ram_gib,
            vram_mib=entry.vram_mib,
            instances=1,
        )
        return
    grp.cpu_pct = min(100.0, grp.cpu_pct + entry.cpu_pct)
    grp.ram_gib += entry.ram_gib
    grp.vram_mib += entry.vram_mib
    grp.instances += 1


def _resolve_workload_mode(has_game: bool, active_dccs: list[DccAppStatus], llm: LlmMetrics | None) -> str:
    if has_game:
        return "GAME"
    if active_dccs:
        return "DCC"
    if llm is not None and llm.active and llm.status == "INFERENCING":
        return "LLM"
    return "IDLE"


class ProcessDccCollector:
    """
    Conky-light Top Processes & DCC Workstation telemetry collector.
    Samples psutil processes on a background thread (never blocking the GUI thread)
    with lazy cmdline fetching, and measures DCC scratch caches asynchronously every 30s.
    """

    def __init__(self, poll_interval_s: float = 2.0, scan_caches: bool = True, auto_start: bool = True) -> None:
        self._poll_interval = max(1.0, float(poll_interval_s))
        self._scan_caches = bool(scan_caches)
        self._last_sample_ts: float = 0.0
        self._cached_snap = ProcessDccSnapshot()
        self._cpu_cores = max(1, psutil.cpu_count(logical=True) or 1)
        self._lock = threading.Lock()
        self._dcc_caches: list[DccCacheStatus] = []
        self._ctx_gpus: list[GpuMetrics] = []
        self._ctx_llm: LlmMetrics | None = None
        self._stop_ev = threading.Event()
        self._wake_ev = threading.Event()
        self._cache_thread: threading.Thread | None = None
        self._proc_thread: threading.Thread | None = None
        if self._scan_caches:
            self._cache_thread = threading.Thread(target=self._cache_loop, name="rigbay-dcc-cache", daemon=True)
            self._cache_thread.start()
        if auto_start:
            self.start()

    def start(self) -> None:
        with self._lock:
            self._stop_ev.clear()
            self._wake_ev.clear()
            if self._scan_caches and (self._cache_thread is None or not self._cache_thread.is_alive()):
                self._cache_thread = threading.Thread(target=self._cache_loop, name="rigbay-dcc-cache", daemon=True)
                self._cache_thread.start()
            if self._proc_thread is None or not self._proc_thread.is_alive():
                self._proc_thread = threading.Thread(target=self._proc_loop, name="rigbay-proc-scan", daemon=True)
                self._proc_thread.start()

    def set_poll_interval(self, interval_s: float) -> None:
        with self._lock:
            self._poll_interval = max(1.0, float(interval_s))
        self._wake_ev.set()

    def stop(self) -> None:
        self._stop_ev.set()
        self._wake_ev.set()
        with self._lock:
            proc_t = self._proc_thread
            cache_t = self._cache_thread
        if proc_t is not None and proc_t.is_alive():
            proc_t.join(timeout=0.5)
        if cache_t is not None and cache_t.is_alive():
            cache_t.join(timeout=0.5)

    def close(self) -> None:
        self.stop()

    def _scan_caches_once(self) -> list[DccCacheStatus]:
        found: list[DccCacheStatus] = []
        for app, label, path, cmd in discover_dcc_cache_paths():
            if self._stop_ev.is_set():
                break
            try:
                st = os.stat(path)
            except OSError:
                continue
            sz, trunc = _dir_size_fast(path, self._stop_ev, root_dev=st.st_dev, max_entries=45_000)
            if sz >= 2 * 1024 * 1024:
                found.append(DccCacheStatus(app=app, label=label, path=path, size_bytes=sz, command=cmd, truncated=trunc))
        found.sort(key=lambda c: c.size_bytes, reverse=True)
        return found

    def _cache_loop(self) -> None:
        while not self._stop_ev.is_set():
            try:
                found = self._scan_caches_once()
                with self._lock:
                    self._dcc_caches = found
            except (OSError, ValueError, RuntimeError) as exc:
                logger.debug("DCC cache scan failed: %s", exc)
            self._stop_ev.wait(30.0)

    def _proc_loop(self) -> None:
        while not self._stop_ev.is_set():
            try:
                with self._lock:
                    gpus = list(self._ctx_gpus)
                    llm = self._ctx_llm
                snap = self._scan_once(gpus, llm)
                with self._lock:
                    self._cached_snap = snap
                    self._last_sample_ts = time.monotonic()
            except (psutil.Error, OSError, ValueError, TypeError, RuntimeError) as exc:
                logger.debug("DCC process scan failed: %s", exc)
            with self._lock:
                wait_s = self._poll_interval
            self._wake_ev.wait(wait_s)
            if not self._stop_ev.is_set():
                self._wake_ev.clear()

    def _scan_once(
        self,
        gpus: list[GpuMetrics] | None = None,
        llm: LlmMetrics | None = None,
    ) -> ProcessDccSnapshot:
        vram_by_pid, gpu_tag_by_pid = _build_gpu_pid_maps(gpus)
        entries: list[TopProcessEntry] = []
        dcc_groups: dict[str, DccAppStatus] = {}
        shader_workers = 0
        has_game = False

        for proc in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            if self._stop_ev.is_set():
                break
            parsed = _read_proc_candidate(proc, self._cpu_cores, vram_by_pid, gpu_tag_by_pid)
            if parsed is None:
                continue
            entry, dcc_app, dcc_role, raw_cpu = parsed
            if entry.tag == "GAME" and (entry.vram_mib >= 128.0 or raw_cpu >= 20.0):
                has_game = True
            if dcc_app:
                shader_workers += 1 if dcc_role == "SHADER" else 0
                _accumulate_dcc_group(dcc_groups, dcc_app, dcc_role, entry)
            entries.append(entry)

        top_ram = sorted(entries, key=lambda e: (-e.ram_gib, -e.cpu_pct))[:10]
        top_cpu = sorted(entries, key=lambda e: (-e.cpu_pct, -e.ram_gib))[:10]
        top_vram = sorted((e for e in entries if e.vram_mib > 0), key=lambda e: (-e.vram_mib, -e.ram_gib))[:10]
        active_dccs = sorted(
            dcc_groups.values(),
            key=lambda d: (0 if d.role in ("RENDER", "SHADER", "SIM/COOK") else 1, -d.ram_gib - d.vram_mib / 1024.0),
        )
        with self._lock:
            caches = list(self._dcc_caches)

        return ProcessDccSnapshot(
            top_ram=top_ram,
            top_cpu=top_cpu,
            top_vram=top_vram,
            active_dccs=active_dccs,
            shader_workers=shader_workers,
            dcc_caches=caches,
            workload_mode=_resolve_workload_mode(has_game, active_dccs, llm),
        )

    def sample(
        self,
        gpus: list[GpuMetrics] | None = None,
        llm: LlmMetrics | None = None,
        force: bool = False,
    ) -> ProcessDccSnapshot:
        with self._lock:
            if gpus is not None:
                self._ctx_gpus = list(gpus)
            self._ctx_llm = llm
            running = self._proc_thread is not None and self._proc_thread.is_alive()
            poll_int = self._poll_interval
            last_ts = self._last_sample_ts

        if force or (not running and (last_ts == 0.0 or (time.monotonic() - last_ts) >= poll_int)):
            snap = self._scan_once(gpus, llm)
            with self._lock:
                self._cached_snap = snap
                self._last_sample_ts = time.monotonic()
            return snap

        with self._lock:
            snap = self._cached_snap
            snap.dcc_caches = list(self._dcc_caches)
            return snap
