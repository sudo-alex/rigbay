"""Zero-subprocess Top Processes & VFX/3D DCC awareness collector (Nuke, Houdini, Unreal, Blender, Maya, Resolve)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import glob
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile
import threading
import time

import psutil

from .gpu import GpuMetrics, classify_process_tag, extract_process_targets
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


_ARNOLD_KICK_RE = re.compile(r"^kick$", re.IGNORECASE)
_ARNOLD_HINT_RE = re.compile(r"arnold|\.ass(?:\b|$)", re.IGNORECASE)


def classify_dcc_app(comm: str, cmdline: str | Sequence[str] = "") -> tuple[str, str]:
    """Identify VFX/3D DCC app and pipeline role from executable basename + interpreter target."""
    targets = extract_process_targets(comm, cmdline)
    candidates = [c for c in (targets.comm_base, targets.argv0_base, targets.interp_base, targets.interp_target) if c]
    if not candidates:
        return "", ""
    cmdline_str = cmdline if isinstance(cmdline, str) else " ".join(str(a) for a in cmdline)
    for rx, app_name, role in _DCC_RULES:
        if app_name == "Arnold":
            if any(_ARNOLD_KICK_RE.match(c) for c in (targets.comm_base, targets.argv0_base, targets.interp_base)) and (
                _ARNOLD_HINT_RE.search(targets.argv0) or _ARNOLD_HINT_RE.search(cmdline_str)
            ):
                return app_name, role
            continue
        if any(rx.search(c) for c in candidates):
            return app_name, role
    return "", ""


_UNSAFE_RM_TARGETS = frozenset({
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/opt", "/proc", "/root",
    "/run", "/sbin", "/sys", "/tmp", "/usr", "/var", "/var/tmp",
    "/applications", "/library", "/system", "/users",
    "/private", "/private/etc", "/private/tmp", "/private/var", "/private/var/tmp",
})


def _strip_trailing_sep(path: str | Path) -> str:
    """Strip trailing path separators without stripping filesystem root ('/' or 'C:\\')."""
    s = str(path)
    if sys.platform == "win32":
        stripped = s.rstrip("\\/")
        if len(stripped) == 2 and stripped[1] == ":":
            return stripped + "\\"
        return stripped or s
    stripped = s.rstrip("/")
    return stripped or ("/" if s.startswith("/") else s)


def _is_link_or_reparse(path: str | Path) -> bool:
    """Return True if path is a symlink or Windows NTFS junction/reparse point."""
    try:
        lst = os.lstat(_strip_trailing_sep(path))
    except OSError:
        return False
    if stat.S_ISLNK(lst.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(getattr(lst, "st_file_attributes", 0) & reparse_flag)


def _is_owned_by_current_user(path: str | Path) -> bool:
    """On POSIX, verify path is owned by the current uid; always True on Windows."""
    if not hasattr(os, "getuid"):
        return True
    try:
        return os.lstat(_strip_trailing_sep(path)).st_uid == os.getuid()
    except OSError:
        return False


def _has_intermediate_link_under_root(raw_path: str | Path, allowed_roots: list[Path]) -> bool:
    """Reject symlinks/junctions anywhere from an allow-listed root down to the target."""
    p = Path(_strip_trailing_sep(os.path.abspath(str(raw_path))))
    cur = p
    for _ in range(64):
        try:
            cur_real = Path(os.path.realpath(str(cur)))
        except OSError:
            return True
        if any(cur_real == r for r in allowed_roots):
            return False
        if _is_link_or_reparse(cur):
            return True
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def _allowed_cache_roots() -> list[Path]:
    """Return resolved allow-listed parent directories for safe read-only cleanup commands."""
    home = Path.home()
    candidates: list[str | Path] = [tempfile.gettempdir()]
    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        temp_env = os.environ.get("TEMP") or os.environ.get("TMP") or str(local_app / "Temp")
        candidates.extend([
            temp_env,
            local_app / "Temp",
            local_app / "NVIDIA",
            local_app / "UnrealEngine",
            local_app / "pip",
            local_app / "uv",
            home / ".nuke",
        ])
    else:
        candidates.extend([
            "/tmp",
            "/var/tmp",
            home / ".cache",
            home / ".nuke",
            home / ".config" / "Epic",
            home / ".local" / "share" / "Trash",
            home / ".npm",
        ])
        if sys.platform == "darwin":
            candidates.append(home / "Library" / "Caches")

    roots: list[Path] = []
    seen: set[str] = set()
    for c in candidates:
        try:
            rp = Path(os.path.realpath(os.path.expanduser(str(c))))
        except OSError:
            continue
        key = str(rp).lower() if sys.platform == "win32" else str(rp)
        if key not in seen:
            seen.add(key)
            roots.append(rp)
    return roots


def safe_glob_dirs(root: str | Path, pattern: str) -> list[str]:
    """Glob subdirectories directly under root, rejecting symlinks, foreign owners, and escapes."""
    root_s = os.path.expanduser(str(root))
    if not root_s or not os.path.isdir(root_s):
        return []
    try:
        root_real = Path(os.path.realpath(root_s))
    except OSError:
        return []

    hits: list[str] = []
    for hit in sorted(glob.glob(os.path.join(root_s, pattern))):
        if _is_link_or_reparse(hit):
            continue
        try:
            lst = os.lstat(hit)
        except OSError:
            continue
        if not stat.S_ISDIR(lst.st_mode):
            continue
        if hasattr(os, "getuid") and lst.st_uid != os.getuid():
            continue
        try:
            hit_real = Path(os.path.realpath(hit))
        except OSError:
            continue
        if hit_real == root_real or not hit_real.is_relative_to(root_real):
            continue
        hits.append(str(hit_real))
    return hits


def safe_rm_command(
    path: str | Path,
    contents_only: bool = True,
    allowed_roots: list[Path] | None = None,
) -> str | None:
    """Build a safe read-only cleanup command allow-listed to known cache/temp roots."""
    raw_in = str(path)
    if any(ch in raw_in for ch in ("\x00", "\n", "\r")):
        return None
    raw = _strip_trailing_sep(os.path.expanduser(raw_in).strip())
    if not raw:
        return None
    if os.path.lexists(raw):
        if _is_link_or_reparse(raw) or not _is_owned_by_current_user(raw):
            return None

    real = os.path.realpath(raw)
    real_p = Path(real)
    home_real = os.path.realpath(str(Path.home()))
    roots = allowed_roots if allowed_roots is not None else _allowed_cache_roots()
    if _has_intermediate_link_under_root(raw, roots):
        return None

    if sys.platform == "win32":
        norm = real.rstrip("\\/").lower()
        home_norm = home_real.rstrip("\\/").lower()
        win_sys = os.environ.get("SystemRoot", r"C:\Windows").rstrip("\\/").lower()
        parts = real_p.parts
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
        win_temp_norm = os.path.realpath(os.environ.get("TEMP") or tempfile.gettempdir()).rstrip("\\/").lower()
        in_allowed = any(
            (real_p != r and real_p.is_relative_to(r))
            or (contents_only and norm == win_temp_norm and real_p == r)
            for r in roots
        )
        if not in_allowed:
            return None
        ps_escaped = real.replace("'", "''")
        return (
            f"Get-ChildItem -LiteralPath '{ps_escaped}' -Force | Remove-Item -Recurse -Force"
            if contents_only
            else f"Remove-Item -LiteralPath '{ps_escaped}' -Recurse -Force"
        )

    real_posix = real.rstrip("/") or "/"
    home_posix = home_real.rstrip("/")
    if real_posix.lower() in _UNSAFE_RM_TARGETS or real_posix == home_posix or len(Path(real_posix).parts) < 3:
        return None
    in_allowed = any(real_p != r and real_p.is_relative_to(r) for r in roots)
    if not in_allowed:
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

    nuke_env = os.environ.get("NUKE_DISK_CACHE", "").strip()
    if nuke_env:
        add("NUKE", "Nuke Disk Cache", nuke_env, contents_only=True)
    h_env = os.environ.get("HOUDINI_TEMP_DIR", "").strip()
    if h_env:
        add("HOUDINI", "Houdini Temp Cache", h_env, contents_only=True)

    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        temp_dir = Path(os.environ.get("TEMP") or (local_app / "Temp"))
        for hit in safe_glob_dirs(temp_dir, "nuke*"):
            add("NUKE", "Nuke Disk Cache", hit, contents_only=True)
        add("NUKE", "Nuke Disk Cache", home / ".nuke" / "TileCache", contents_only=True)
        for hit in safe_glob_dirs(temp_dir, "houdini_temp*"):
            add("HOUDINI", "Houdini Temp Cache", hit, contents_only=True)
        add("UNREAL", "Unreal Engine DDC", local_app / "UnrealEngine" / "Common" / "DerivedDataCache", contents_only=True)
        for hit in safe_glob_dirs(temp_dir, "blender_*"):
            add("BLENDER", "Blender Temp", hit, contents_only=False)
        return out

    if sys.platform == "darwin":
        for root_d in ("/var/tmp", "/tmp"):
            for hit in safe_glob_dirs(root_d, "nuke*"):
                add("NUKE", "Nuke Disk Cache", hit, contents_only=True)
        add("NUKE", "Nuke Disk Cache", home / ".nuke" / "TileCache", contents_only=True)
        for root_d in ("/tmp", "/var/tmp"):
            for hit in safe_glob_dirs(root_d, "houdini_temp*"):
                add("HOUDINI", "Houdini Temp Cache", hit, contents_only=True)
        add("UNREAL", "Unreal Engine DDC", home / "Library" / "Caches" / "UnrealEngine" / "Common" / "DerivedDataCache", contents_only=True)
        return out

    # Linux paths
    for root_d, pat in (("/var/tmp", "nuke-u*"), ("/var/tmp", "nuke*"), ("/tmp", "nuke-u*"), ("/tmp", "nuke*")):
        for hit in safe_glob_dirs(root_d, pat):
            add("NUKE", "Nuke Disk Cache", hit, contents_only=True)
    add("NUKE", "Nuke Disk Cache", home / ".nuke" / "TileCache", contents_only=True)

    for root_d in ("/tmp", "/var/tmp"):
        for hit in safe_glob_dirs(root_d, "houdini_temp*"):
            add("HOUDINI", "Houdini Temp Cache", hit, contents_only=True)

    for ddc in (
        home / ".cache" / "UnrealEngine" / "Common" / "DerivedDataCache",
        home / ".config" / "Epic" / "UnrealEngine" / "Common" / "DerivedDataCache",
    ):
        add("UNREAL", "Unreal Engine DDC", ddc, contents_only=True)

    for hit in safe_glob_dirs("/tmp", "blender_*"):
        add("BLENDER", "Blender Temp", hit, contents_only=False)

    return out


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
            self._cache_thread = threading.Thread(
                target=self._cache_loop, name="rigbay-dcc-cache", daemon=True
            )
            self._cache_thread.start()
        if auto_start:
            self.start()

    def start(self) -> None:
        with self._lock:
            self._stop_ev.clear()
            self._wake_ev.clear()
            if self._scan_caches and (self._cache_thread is None or not self._cache_thread.is_alive()):
                self._cache_thread = threading.Thread(
                    target=self._cache_loop, name="rigbay-dcc-cache", daemon=True
                )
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

    def _cache_loop(self) -> None:
        while not self._stop_ev.is_set():
            try:
                found: list[DccCacheStatus] = []
                for app, label, path, cmd in discover_dcc_cache_paths():
                    if self._stop_ev.is_set():
                        break
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    sz, trunc = _dir_size_fast(path, self._stop_ev, root_dev=st.st_dev, max_entries=45_000)
                    if sz >= 2 * 1024 * 1024:  # >= 2 MiB
                        found.append(
                            DccCacheStatus(app=app, label=label, path=path, size_bytes=sz, command=cmd, truncated=trunc)
                        )
                found.sort(key=lambda c: c.size_bytes, reverse=True)
                with self._lock:
                    self._dcc_caches = found
            except Exception:
                pass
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
            except Exception:
                pass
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

        # Fetch lightweight attrs first; read cmdline lazily ONLY for processes passing the filter
        for proc in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            if self._stop_ev.is_set():
                break
            try:
                info = proc.info
                pid = int(info["pid"])
                comm = str(info.get("name") or "")
                mem_info = info.get("memory_info")
                ram_gib = (mem_info.rss / (1024.0**3)) if mem_info else 0.0
                raw_cpu = float(info.get("cpu_percent") or 0.0)
                cpu_pct = min(100.0, raw_cpu / self._cpu_cores)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, TypeError, ValueError):
                continue

            vram_mib = vram_by_pid.get(pid, 0.0)
            if ram_gib < 0.03 and raw_cpu < 2.0 and vram_mib < 25.0:
                continue

            cmdline_list: list[str] = []
            try:
                cmdline_list = [str(a) for a in (proc.cmdline() or [])[:6] if a]
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                cmdline_list = []
            cmdline = " ".join(cmdline_list)

            ct_fn = getattr(proc, "create_time", None)
            try:
                create_time = float(ct_fn() or 0.0) if callable(ct_fn) else 0.0
            except (psutil.Error, OSError, TypeError, ValueError):
                create_time = 0.0

            dcc_app, dcc_role = classify_dcc_app(comm, cmdline_list)
            tag = gpu_tag_by_pid.get(pid, "")
            if not tag:
                tag = "DCC" if dcc_app else classify_process_tag(comm, cmdline_list)

            if tag == "GAME" and (vram_mib >= 128.0 or raw_cpu >= 20.0):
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
                    create_time=create_time,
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

        return ProcessDccSnapshot(
            top_ram=top_ram,
            top_cpu=top_cpu,
            top_vram=top_vram,
            active_dccs=active_dccs,
            shader_workers=shader_workers,
            dcc_caches=caches,
            workload_mode=workload,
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

        if force:
            snap = self._scan_once(gpus, llm)
            with self._lock:
                self._cached_snap = snap
                self._last_sample_ts = time.monotonic()
            return snap

        if not running:
            now = time.monotonic()
            if last_ts == 0.0 or (now - last_ts) >= poll_int:
                snap = self._scan_once(gpus, llm)
                with self._lock:
                    self._cached_snap = snap
                    self._last_sample_ts = now
                return snap

        with self._lock:
            snap = self._cached_snap
            snap.dcc_caches = list(self._dcc_caches)
            return snap
