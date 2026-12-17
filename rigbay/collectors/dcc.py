"""Zero-subprocess Top Processes & VFX/3D DCC awareness collector (Nuke, Houdini, Unreal, Blender, Maya, Resolve)."""

from __future__ import annotations

from dataclasses import dataclass, field
import glob
import os
from pathlib import Path
import re
import shlex
import sys
import threading
import time

import psutil

from .gpu import DCC_PATTERNS, GAME_PATTERNS, LLM_PATTERNS, GpuMetrics
from .llm import LlmMetrics
from .storage import _dir_size_fast


@dataclass
class TopProcessEntry:
    pid: int
    name: str
    cmd_short: str
    cpu_pct: float
    ram_gib: float
    vram_mib: float = 0.0
    tag: str = ""  # "DCC" | "LLM" | "GAME" | ""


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


@dataclass
class ProcessDccSnapshot:
    top_ram: list[TopProcessEntry] = field(default_factory=list)
    top_cpu: list[TopProcessEntry] = field(default_factory=list)
    top_vram: list[TopProcessEntry] = field(default_factory=list)
    active_dccs: list[DccAppStatus] = field(default_factory=list)
    shader_workers: int = 0
    dcc_caches: list[DccCacheStatus] = field(default_factory=list)
    workload_mode: str = "IDLE"  # "DCC" | "GAME" | "LLM" | "IDLE"


_DCC_RULES: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"(?:^|[/\\])(?:nukestudio|nukex|nuke\d*\.?\d*)(?:\.exe)?(?:\b|$)", re.I), "Nuke", "COMP"),
    (re.compile(r"(?:^|[/\\])houdinifx(?:\.exe)?\b", re.I), "Houdini FX", "SIM/COOK"),
    (re.compile(r"(?:^|[/\\])hindie(?:\.exe)?\b", re.I), "Houdini Indie", "SIM/COOK"),
    (re.compile(r"(?:^|[/\\])(?:houdinicore|houdini)(?:\.exe)?\b", re.I), "Houdini", "SIM/COOK"),
    (re.compile(r"(?:^|[/\\])(?:hython|hbatch|pdg)(?:\.exe)?\b", re.I), "Hython / PDG", "SIM/COOK"),
    (re.compile(r"(?:^|[/\\])karma(?:\.exe)?\b", re.I), "Karma XPU", "RENDER"),
    (re.compile(r"(?:^|[/\\])husk(?:\.exe)?\b", re.I), "Husk USD", "RENDER"),
    (re.compile(r"(?:^|[/\\])mantra(?:\.exe)?\b", re.I), "Mantra", "RENDER"),
    (re.compile(r"shadercompilewo", re.I), "Unreal Shaders", "SHADER"),
    (re.compile(r"unrealbuildtool|ubt\b|unreallightmass", re.I), "Unreal Build", "BUILD"),
    (re.compile(r"unrealeditor", re.I), "Unreal Editor", "DCC"),
    (re.compile(r"(?:^|[/\\])blender(?:\.exe)?\b", re.I), "Blender", "3D"),
    (re.compile(r"(?:^|[/\\])(?:maya\.bin|mayabatch|maya)(?:\.exe)?\b", re.I), "Maya", "3D"),
    (re.compile(r"(?:^|[/\\])kick(?:\.exe)?\b.*(?:arnold|\.ass)", re.I), "Arnold", "RENDER"),
    (re.compile(r"(?:^|[/\\])resolve(?:\.exe)?\b", re.I), "DaVinci Resolve", "COLOR"),
    (re.compile(r"substance.*(?:painter|designer|sampler)", re.I), "Substance 3D", "TEX"),
    (re.compile(r"(?:^|[/\\])mari(?:\.exe)?\b", re.I), "Mari", "TEX"),
    (re.compile(r"(?:^|[/\\])katana(?:\.exe)?\b", re.I), "Katana", "LOOKDEV"),
    (re.compile(r"(?:^|[/\\])natron(?:\.exe)?\b", re.I), "Natron", "COMP"),
    (re.compile(r"(?:^|[/\\])redshift", re.I), "Redshift", "RENDER"),
]


def classify_dcc_app(comm: str, cmdline: str = "") -> tuple[str, str]:
    """Identify VFX/3D DCC app and pipeline role from process comm + cmdline."""
    clean_comm = comm[:-4] if comm.lower().endswith(".exe") else comm
    hay = f"{clean_comm} {cmdline}".strip()
    if not hay:
        return "", ""
    for rx, app_name, role in _DCC_RULES:
        if rx.search(clean_comm) or rx.search(hay):
            return app_name, role
    return "", ""


_UNSAFE_RM_TARGETS = frozenset({
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/opt", "/proc", "/root",
    "/run", "/sbin", "/sys", "/tmp", "/usr", "/var", "/var/tmp",
    "/applications", "/library", "/system", "/users",
    "/private", "/private/etc", "/private/tmp", "/private/var", "/private/var/tmp",
})


def safe_rm_command(path: str | Path, contents_only: bool = True) -> str | None:
    """Build a safe read-only cleanup command, refusing root/home/system directories on all OSes."""
    raw_in = str(path)
    if any(ch in raw_in for ch in ("\x00", "\n", "\r")):
        return None
    raw = os.path.expanduser(raw_in).strip()
    if not raw:
        return None
    real = os.path.realpath(raw)
    home_real = os.path.realpath(str(Path.home()))
    if sys.platform == "win32":
        norm = real.rstrip("\\/").lower()
        home_norm = home_real.rstrip("\\/").lower()
        win_sys = os.environ.get("SystemRoot", r"C:\Windows").rstrip("\\/").lower()
        parts = Path(real).parts
        if (
            not norm
            or len(parts) < 3
            or norm == home_norm
            or norm == win_sys
            or norm.endswith(":\\users")
            or norm.endswith(":\\program files")
            or norm.endswith(":\\program files (x86)")
        ):
            return None
        ps_escaped = real.replace("'", "''")
        return (
            f"Remove-Item -Recurse -Force '{ps_escaped}\\*'"
            if contents_only
            else f"Remove-Item -Recurse -Force '{ps_escaped}'"
        )

    real_posix = real.rstrip("/") or "/"
    home_posix = home_real.rstrip("/")
    if real_posix.lower() in _UNSAFE_RM_TARGETS or real_posix == home_posix or len(Path(real_posix).parts) < 3:
        return None
    quoted = shlex.quote(real_posix)
    return f"rm -rf {quoted}/*" if contents_only else f"rm -rf {quoted}"


def discover_dcc_cache_paths() -> list[tuple[str, str, str, str]]:
    """Return existing (app, label, path, safe_cleanup_cmd) tuples for Nuke, Houdini, Unreal DDC, Blender."""
    out: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    home = Path.home()

    def add(app: str, label: str, p: str | Path, contents_only: bool = True) -> None:
        ps = os.path.expanduser(str(p))
        if not ps or not os.path.exists(ps):
            return
        real = os.path.realpath(ps)
        if real in seen:
            return
        cmd = safe_rm_command(real, contents_only=contents_only)
        if not cmd:
            return
        seen.add(real)
        out.append((app, label, real, cmd))

    nuke_env = os.environ.get("NUKE_DISK_CACHE", "").strip()
    if nuke_env:
        add("NUKE", "Nuke Disk Cache", nuke_env, contents_only=True)
    h_env = os.environ.get("HOUDINI_TEMP_DIR", "").strip()
    if h_env:
        add("HOUDINI", "Houdini Temp Cache", h_env, contents_only=True)

    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        temp_dir = Path(os.environ.get("TEMP") or (local_app / "Temp"))
        for pat in (str(temp_dir / "nuke*"), str(home / ".nuke" / "TileCache")):
            for hit in sorted(glob.glob(pat)):
                if os.path.isdir(hit):
                    add("NUKE", "Nuke Disk Cache", hit, contents_only=True)
        for hit in sorted(glob.glob(str(temp_dir / "houdini_temp*"))):
            if os.path.isdir(hit):
                add("HOUDINI", "Houdini Temp Cache", hit, contents_only=True)
        ddc_win = local_app / "UnrealEngine" / "Common" / "DerivedDataCache"
        if ddc_win.is_dir():
            add("UNREAL", "Unreal Engine DDC", ddc_win, contents_only=True)
        for hit in sorted(glob.glob(str(temp_dir / "blender_*"))):
            if os.path.isdir(hit):
                add("BLENDER", "Blender Temp", hit, contents_only=False)
        return out

    if sys.platform == "darwin":
        for pat in ("/var/tmp/nuke*", "/tmp/nuke*", str(home / ".nuke" / "TileCache")):
            for hit in sorted(glob.glob(pat)):
                if os.path.isdir(hit):
                    add("NUKE", "Nuke Disk Cache", hit, contents_only=True)
        for pat in ("/tmp/houdini_temp*", "/var/tmp/houdini_temp*"):
            for hit in sorted(glob.glob(pat)):
                if os.path.isdir(hit):
                    add("HOUDINI", "Houdini Temp Cache", hit, contents_only=True)
        ddc_mac = home / "Library" / "Caches" / "UnrealEngine" / "Common" / "DerivedDataCache"
        if ddc_mac.is_dir():
            add("UNREAL", "Unreal Engine DDC", ddc_mac, contents_only=True)
        return out

    # Linux paths (unchanged)
    for pat in ("/var/tmp/nuke-u*", "/var/tmp/nuke*", "/tmp/nuke-u*", str(home / ".nuke" / "TileCache")):
        for hit in sorted(glob.glob(pat)):
            if os.path.isdir(hit):
                add("NUKE", "Nuke Disk Cache", hit, contents_only=True)

    for pat in ("/tmp/houdini_temp*", "/var/tmp/houdini_temp*"):
        for hit in sorted(glob.glob(pat)):
            if os.path.isdir(hit):
                add("HOUDINI", "Houdini Temp Cache", hit, contents_only=True)

    for ddc in (
        home / ".cache" / "UnrealEngine" / "Common" / "DerivedDataCache",
        home / ".config" / "Epic" / "UnrealEngine" / "Common" / "DerivedDataCache",
    ):
        if ddc.is_dir():
            add("UNREAL", "Unreal Engine DDC", ddc, contents_only=True)

    for hit in sorted(glob.glob("/tmp/blender_*")):
        if os.path.isdir(hit):
            add("BLENDER", "Blender Temp", hit, contents_only=False)

    return out


class ProcessDccCollector:
    """
    Conky-light Top Processes & DCC Workstation telemetry collector.
    Samples psutil processes at most every 2s and measures DCC scratch caches asynchronously every 30s.
    """

    def __init__(self, poll_interval_s: float = 2.0, scan_caches: bool = True) -> None:
        self._poll_interval = max(1.0, float(poll_interval_s))
        self._last_sample_ts: float = 0.0
        self._cached_snap = ProcessDccSnapshot()
        self._cpu_cores = max(1, psutil.cpu_count(logical=True) or 1)
        self._lock = threading.Lock()
        self._dcc_caches: list[DccCacheStatus] = []
        self._stop_ev = threading.Event()
        self._cache_thread: threading.Thread | None = None
        if scan_caches:
            self._cache_thread = threading.Thread(
                target=self._cache_loop, name="rigbay-dcc-cache", daemon=True
            )
            self._cache_thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        if self._cache_thread is not None and self._cache_thread.is_alive():
            self._cache_thread.join(timeout=0.5)

    def close(self) -> None:
        self.stop()

    def _cache_loop(self) -> None:
        while not self._stop_ev.is_set():
            found: list[DccCacheStatus] = []
            for app, label, path, cmd in discover_dcc_cache_paths():
                if self._stop_ev.is_set():
                    break
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                sz = _dir_size_fast(path, self._stop_ev, root_dev=st.st_dev, max_entries=45_000)
                if sz >= 2 * 1024 * 1024:  # >= 2 MiB
                    found.append(DccCacheStatus(app=app, label=label, path=path, size_bytes=sz, command=cmd))
            found.sort(key=lambda c: c.size_bytes, reverse=True)
            with self._lock:
                self._dcc_caches = found
            self._stop_ev.wait(30.0)

    def sample(
        self,
        gpus: list[GpuMetrics] | None = None,
        llm: LlmMetrics | None = None,
        force: bool = False,
    ) -> ProcessDccSnapshot:
        now = time.monotonic()
        if not force and self._last_sample_ts > 0 and (now - self._last_sample_ts) < self._poll_interval:
            # Keep DCC caches fresh even on cached process ticks
            with self._lock:
                self._cached_snap.dcc_caches = list(self._dcc_caches)
            return self._cached_snap
        self._last_sample_ts = now

        # Build PID -> VRAM map from NVML GPU samples
        vram_by_pid: dict[int, float] = {}
        gpu_tag_by_pid: dict[int, str] = {}
        for g in gpus or []:
            for gp in g.processes:
                vram_by_pid[gp.pid] = vram_by_pid.get(gp.pid, 0.0) + gp.vram_mib
                if gp.tag:
                    gpu_tag_by_pid[gp.pid] = gp.tag

        entries: list[TopProcessEntry] = []
        dcc_groups: dict[str, DccAppStatus] = {}
        shader_workers = 0
        has_game = False

        for proc in psutil.process_iter(["pid", "name", "cmdline", "memory_info", "cpu_percent"]):
            try:
                info = proc.info
                pid = int(info["pid"])
                comm = str(info.get("name") or "")
                cmdline_list = info.get("cmdline") or []
                cmdline = " ".join(str(a) for a in cmdline_list[:6])
                mem_info = info.get("memory_info")
                ram_gib = (mem_info.rss / (1024.0**3)) if mem_info else 0.0
                # Normalize psutil cpu_percent to 0..100% total-rig scale
                raw_cpu = float(info.get("cpu_percent") or 0.0)
                cpu_pct = min(100.0, raw_cpu / self._cpu_cores)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, TypeError, ValueError):
                continue

            vram_mib = vram_by_pid.get(pid, 0.0)
            if ram_gib < 0.03 and cpu_pct < 0.8 and vram_mib < 25.0:
                continue

            hay = f"{comm} {cmdline}"
            dcc_app, dcc_role = classify_dcc_app(comm, cmdline)
            tag = gpu_tag_by_pid.get(pid, "")
            if not tag:
                if LLM_PATTERNS.search(hay):
                    tag = "LLM"
                elif dcc_app or DCC_PATTERNS.search(hay):
                    tag = "DCC"
                elif GAME_PATTERNS.search(hay):
                    tag = "GAME"

            if tag == "GAME" and (vram_mib >= 128.0 or cpu_pct >= 6.0):
                has_game = True

            if dcc_app:
                if dcc_role == "SHADER":
                    shader_workers += 1
                grp = dcc_groups.get(dcc_app)
                if grp is None:
                    dcc_groups[dcc_app] = DccAppStatus(
                        app=dcc_app,
                        role=dcc_role,
                        pid=pid,
                        cpu_pct=cpu_pct,
                        ram_gib=ram_gib,
                        vram_mib=vram_mib,
                        instances=1,
                    )
                else:
                    grp.cpu_pct = min(100.0, grp.cpu_pct + cpu_pct)
                    grp.ram_gib += ram_gib
                    grp.vram_mib += vram_mib
                    grp.instances += 1

            disp_name = dcc_app or comm
            if disp_name.lower().startswith("vllm"):
                disp_name = "vLLM Engine"
            cmd_short = (cmdline or comm)[:96]
            entries.append(
                TopProcessEntry(
                    pid=pid,
                    name=disp_name[:22],
                    cmd_short=cmd_short,
                    cpu_pct=round(cpu_pct, 1),
                    ram_gib=round(ram_gib, 2),
                    vram_mib=round(vram_mib, 0),
                    tag=tag,
                )
            )

        top_ram = sorted(entries, key=lambda e: (-e.ram_gib, -e.cpu_pct))[:10]
        top_cpu = sorted(entries, key=lambda e: (-e.cpu_pct, -e.ram_gib))[:10]
        top_vram = sorted([e for e in entries if e.vram_mib > 0], key=lambda e: (-e.vram_mib, -e.ram_gib))[:10]
        active_dccs = sorted(
            dcc_groups.values(),
            key=lambda d: (0 if d.role in ("RENDER", "SHADER", "SIM/COOK") else 1, -d.ram_gib - d.vram_mib / 1024.0),
        )

        # Determine dominant workstation workload for Auto-Profile Switching
        if has_game:
            workload = "GAME"
        elif active_dccs:
            workload = "DCC"
        elif llm is not None and llm.active and llm.status == "INFERENCING":
            workload = "LLM"
        else:
            workload = "IDLE"

        with self._lock:
            caches = list(self._dcc_caches)

        snap = ProcessDccSnapshot(
            top_ram=top_ram,
            top_cpu=top_cpu,
            top_vram=top_vram,
            active_dccs=active_dccs,
            shader_workers=shader_workers,
            dcc_caches=caches,
            workload_mode=workload,
        )
        self._cached_snap = snap
        return snap
