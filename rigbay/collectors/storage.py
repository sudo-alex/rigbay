"""Cross-platform disk IOPS/throughput, mounted volume telemetry, and async storage breakdown scanner."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import platform
import re
import sys
import threading
import time

import psutil

from .fs_safety import (
    SKIP_ROOT_DIRS,
    _dir_size_fast as _fs_dir_size_fast,
    _is_link_or_reparse,
    _is_owned_by_current_user,
    safe_rm_command,
)

logger = logging.getLogger(__name__)

WHOLE_DISK_RE = re.compile(r"^(nvme\d+n\d+|sd[a-z]+|vd[a-z]+|hd[a-z]+|xvd[a-z]+|mmcblk\d+)$")
VIRTUAL_FS = {
    "proc",
    "sysfs",
    "devtmpfs",
    "devpts",
    "tmpfs",
    "cgroup",
    "cgroup2",
    "pstore",
    "securityfs",
    "debugfs",
    "tracefs",
    "configfs",
    "fusectl",
    "fuse.portal",
    "fuse.gvfsd-fuse",
    "autofs",
    "mqueue",
    "hugetlbfs",
    "squashfs",
    "overlay",
    "efivarfs",
    "bpf",
    "rpc_pipefs",
    "nsfs",
    "binfmt_misc",
    "ramfs",
}


@dataclass
class DiskIoMetrics:
    device: str            # e.g. "nvme1n1"
    model: str             # e.g. "NVMe SSD 2TB"
    size_gib: float
    read_iops: float = 0.0
    write_iops: float = 0.0
    read_mb_s: float = 0.0
    write_mb_s: float = 0.0
    busy_pct: float = 0.0
    temp_c: float | None = None

    @property
    def total_iops(self) -> float:
        return self.read_iops + self.write_iops

    @property
    def total_mb_s(self) -> float:
        return self.read_mb_s + self.write_mb_s


@dataclass
class MountMetrics:
    mountpoint: str
    device: str
    fstype: str
    total_gib: float
    used_gib: float
    free_gib: float
    used_pct: float


@dataclass
class StorageSnapshot:
    disks: list[DiskIoMetrics] = field(default_factory=list)
    mounts: list[MountMetrics] = field(default_factory=list)
    total_read_iops: float = 0.0
    total_write_iops: float = 0.0
    total_read_mb_s: float = 0.0
    total_write_mb_s: float = 0.0


@dataclass
class DirEntryUsage:
    name: str
    path: str
    size_bytes: int
    is_dir: bool
    category: str = ""  # Optional label for hotspot view (e.g. "LLM", "Games", "Home")
    truncated: bool = False


@dataclass
class ReclaimItem:
    """Safe reclaimable disk space candidate with copy-to-clipboard cleanup command."""

    label: str
    category: str       # "KERNEL" | "APT" | "PYTHON" | "LOGS" | "CACHE"
    size_bytes: int
    detail: str
    command: str
    truncated: bool = False


_KERNEL_PKG_RE = re.compile(r"^linux-(?:image|modules|modules-extra|headers)-(\d+\.\d+\.\d+[^\s]*)$")
_KERNEL_NUM_RE = re.compile(r"\d+")
_KERNEL_PRE_SPLIT_RE = re.compile(r"(?=~|-rc\d+)", re.IGNORECASE)


def _dir_size_fast(
    root_path: str,
    cancel: threading.Event,
    root_dev: int | None = None,
    max_entries: int = 250_000,
) -> tuple[int, bool]:
    """Iterative same-filesystem directory size calculation (respects storage.SKIP_ROOT_DIRS patch seam)."""
    return _fs_dir_size_fast(
        root_path,
        cancel,
        root_dev=root_dev,
        max_entries=max_entries,
        skip_root_dirs=SKIP_ROOT_DIRS,
    )


def _kernel_ver_tuple(ver: str) -> tuple[tuple[int, ...], int, tuple[int, ...]]:
    """Extract comparable version key handling Debian ~bpo/-rc pre-releases below release."""
    parts = _KERNEL_PRE_SPLIT_RE.split(ver, maxsplit=1)
    base_part = parts[0]
    if len(parts) > 1:
        has_no_pre = 0
        pre_nums = tuple(int(tok) for tok in _KERNEL_NUM_RE.findall(parts[1])[:4])
    else:
        has_no_pre = 1
        pre_nums = ()
    base_nums = [int(tok) for tok in _KERNEL_NUM_RE.findall(base_part)[:6]]
    while len(base_nums) < 6:
        base_nums.append(0)
    return (tuple(base_nums), has_no_pre, pre_nums)


def _parse_dpkg_kernel_block(block: str) -> tuple[str, int] | None:
    pkg = ""
    installed = False
    size_kb = 0
    for line in block.splitlines():
        if line.startswith("Package:"):
            pkg = line.split(":", 1)[1].strip()
        elif line.startswith("Status:"):
            installed = "install ok installed" in line.split(":", 1)[1]
        elif line.startswith("Installed-Size:"):
            val = line.split(":", 1)[1].strip()
            if val.isdigit():
                size_kb = int(val)
    if not installed or not pkg:
        return None
    m = _KERNEL_PKG_RE.match(pkg)
    return (m.group(1), size_kb) if m else None


def detect_old_kernels_from_dpkg_status(status_text: str, running_release: str) -> tuple[list[str], int]:
    """
    Parse /var/lib/dpkg/status for installed kernel packages strictly older than running_release.
    Returns (sorted_obsolete_versions, total_installed_bytes).
    """
    running = running_release.strip()
    if not running:
        return [], 0
    running_key = _kernel_ver_tuple(running)
    obsolete_versions: set[str] = set()
    total_kb = 0

    for block in status_text.split("\n\n"):
        if not block.strip():
            continue
        parsed = _parse_dpkg_kernel_block(block)
        if parsed is None:
            continue
        ver, size_kb = parsed
        if ver == running or running.startswith(f"{ver}-") or ver.startswith(f"{running}-"):
            continue
        if _kernel_ver_tuple(ver) >= running_key:
            continue
        obsolete_versions.add(ver)
        total_kb += size_kb

    return sorted(obsolete_versions), total_kb * 1024


def _read_sys(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_linux_diskstats() -> dict[str, tuple[int, int, int, int, int]]:
    out: dict[str, tuple[int, int, int, int, int]] = {}
    try:
        raw = Path("/proc/diskstats").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return out
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) < 14 or not WHOLE_DISK_RE.match(parts[2]):
            continue
        try:
            out[parts[2]] = (int(parts[3]), int(parts[5]), int(parts[7]), int(parts[9]), int(parts[12]))
        except ValueError:
            continue
    return out


def _read_diskstats() -> dict[str, tuple[int, int, int, int, int]]:
    """Return {dev: (reads_completed, sectors_read, writes_completed, sectors_written, io_ms)}."""
    if sys.platform.startswith("linux"):
        return _read_linux_diskstats()
    out: dict[str, tuple[int, int, int, int, int]] = {}
    try:
        counters = psutil.disk_io_counters(perdisk=True) or {}
        for dev, c in counters.items():
            if sys.platform == "darwin" and re.match(r"^disk\d+s\d+", dev):
                continue
            io_ms = int(getattr(c, "busy_time", 0) or (getattr(c, "read_time", 0) + getattr(c, "write_time", 0)))
            out[dev] = (int(c.read_count), int(c.read_bytes // 512), int(c.write_count), int(c.write_bytes // 512), io_ms)
    except (psutil.Error, OSError, ValueError, TypeError) as exc:
        logger.debug("psutil.disk_io_counters failed: %s", exc)
    return out


def _discover_linux_disk_meta() -> dict[str, tuple[str, float]]:
    meta: dict[str, tuple[str, float]] = {}
    sys_block = Path("/sys/block")
    if not sys_block.exists():
        return meta
    for entry in sys_block.iterdir():
        dev = entry.name
        if not WHOLE_DISK_RE.match(dev):
            continue
        model = re.sub(r"\s+", " ", _read_sys(f"/sys/block/{dev}/device/model") or dev).strip()
        sectors_s = _read_sys(f"/sys/block/{dev}/size")
        size_gib = (int(sectors_s) * 512.0 / (1024**3)) if sectors_s.isdigit() else 0.0
        meta[dev] = (model, size_gib)
    return meta


def _discover_win_disk_meta() -> dict[str, tuple[str, float]]:
    meta: dict[str, tuple[str, float]] = {}
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\disk\Enum") as key:
            cnt, _ = winreg.QueryValueEx(key, "Count")
            for idx in range(int(cnt)):
                try:
                    pnp_s = str(winreg.QueryValueEx(key, str(idx))[0])
                except OSError:
                    continue
                m_prod = re.search(r"Prod_([^&\\]+)", pnp_s, re.IGNORECASE)
                if m_prod:
                    model = m_prod.group(1).replace("_", " ").strip()
                elif "\\" in pnp_s:
                    model = pnp_s.split("\\")[1].replace("_", " ").strip()
                else:
                    model = f"PhysicalDrive{idx}"
                meta[f"PhysicalDrive{idx}"] = (model or f"PhysicalDrive{idx}", 0.0)
    except (ImportError, OSError, ValueError, TypeError) as exc:
        logger.debug("Windows disk metadata discovery failed: %s", exc)
    return meta


def _partition_mount_metric(part) -> MountMetrics | None:
    if sys.platform == "win32":
        if not part.fstype or "cdrom" in (part.opts or "").lower():
            return None
    else:
        if part.fstype.lower() in VIRTUAL_FS or part.device.startswith("/dev/loop"):
            return None
        if part.mountpoint.startswith(("/snap/", "/boot/efi", "/etc/", "/usr/")) or part.mountpoint in ("/boot", "/etc"):
            return None
        if sys.platform == "darwin" and part.mountpoint.startswith("/System/Volumes/"):
            return None
    try:
        usage = psutil.disk_usage(part.mountpoint)
    except OSError:
        return None
    if usage.total < 1024 * 1024 * 1024:
        return None
    return MountMetrics(
        mountpoint=part.mountpoint,
        device=part.device,
        fstype=part.fstype,
        total_gib=usage.total / (1024**3),
        used_gib=usage.used / (1024**3),
        free_gib=usage.free / (1024**3),
        used_pct=float(usage.percent),
    )


class StorageCollector:
    """Zero-subprocess live IOPS, throughput, and mounted filesystem collector."""

    def __init__(self, auto_start: bool = True) -> None:
        self._prev_stats: dict[str, tuple[int, int, int, int, int]] = {}
        self._prev_ts: float = 0.0
        self._disk_meta: dict[str, tuple[str, float]] = {}
        self._last_meta_ts: float = -120.0
        self._lock = threading.Lock()
        self._cached_mounts: list[MountMetrics] = []
        self._mount_stop = threading.Event()
        self._mount_wake = threading.Event()
        self._mount_ready = threading.Event()
        self._mount_interval: float = 4.0
        self._mount_thread: threading.Thread | None = None
        self._discover_disk_meta()
        self._prev_stats = _read_diskstats()
        self._prev_ts = time.monotonic()
        if auto_start:
            self.start()

    def start(self) -> None:
        with self._lock:
            if self._mount_thread is not None and self._mount_thread.is_alive():
                return
            self._mount_stop.clear()
            self._mount_wake.clear()
            self._mount_ready.clear()
            self._mount_thread = threading.Thread(target=self._mount_loop, name="rigbay-mount-poll", daemon=True)
            self._mount_thread.start()

    def stop(self) -> None:
        with self._lock:
            self._mount_stop.set()
            self._mount_wake.set()
            self._mount_ready.set()
            t = self._mount_thread
            self._mount_thread = None
        if t is not None and t.is_alive():
            t.join(timeout=0.5)

    def close(self) -> None:
        self.stop()

    def wait_initial(self, timeout_s: float = 0.6) -> None:
        """Start mount poller if needed and wait briefly for initial mount scan."""
        self.start()
        self._mount_ready.wait(timeout=max(0.0, float(timeout_s)))

    def set_mount_interval(self, interval_s: float) -> None:
        with self._lock:
            self._mount_interval = max(2.0, float(interval_s))
        self._mount_wake.set()

    def _mount_loop(self) -> None:
        while not self._mount_stop.is_set():
            try:
                self._sample_mounts()
            except (psutil.Error, OSError, ValueError, RuntimeError) as exc:
                logger.debug("Mount poll failed: %s", exc)
            self._mount_ready.set()
            with self._lock:
                wait_s = self._mount_interval
            self._mount_wake.wait(wait_s)
            if not self._mount_stop.is_set():
                self._mount_wake.clear()

    def _discover_disk_meta(self) -> None:
        self._last_meta_ts = time.monotonic()
        if sys.platform.startswith("linux"):
            self._disk_meta.update(_discover_linux_disk_meta())
        elif sys.platform == "win32":
            self._disk_meta.update(_discover_win_disk_meta())

    def _sample_mounts(self) -> list[MountMetrics]:
        by_dev: dict[str, list[MountMetrics]] = {}
        for part in psutil.disk_partitions(all=False):
            m = _partition_mount_metric(part)
            if m is not None:
                by_dev.setdefault(part.device, []).append(m)

        mounts: list[MountMetrics] = []
        for dev_mounts in by_dev.values():
            dev_mounts.sort(key=lambda m: (len(m.mountpoint), m.mountpoint))
            mounts.append(dev_mounts[0])
        mounts.sort(key=lambda m: (0 if m.mountpoint in ("/", "C:\\", "C:/") else 1, -m.total_gib, m.mountpoint))
        with self._lock:
            self._cached_mounts = mounts
        return mounts

    @staticmethod
    def _match_nvme_temp(dev: str, model: str, nvme_temps: dict[str, float]) -> float | None:
        if not nvme_temps:
            return None
        ctrl_key = re.sub(r"n\d+$", "", dev) if dev.startswith("nvme") else dev
        if ctrl_key in nvme_temps:
            return nvme_temps[ctrl_key]
        model_norm = re.sub(r"[^a-z0-9]+", "", model.lower())
        if len(model_norm) >= 4:
            for k, val in nvme_temps.items():
                if len(k) >= 4 and (k in model_norm or model_norm in k):
                    return val
        return None

    def _build_disk_metric(
        self,
        dev: str,
        cur_vals: tuple[int, int, int, int, int],
        dt: float,
        now: float,
        nvme_temps: dict[str, float],
    ) -> DiskIoMetrics:
        if dev not in self._disk_meta:
            if (now - self._last_meta_ts) >= 60.0:
                self._discover_disk_meta()
            self._disk_meta.setdefault(dev, (dev, 0.0))
        model, size_gib = self._disk_meta[dev]
        r, sr, w, sw, io_ms = cur_vals
        prev = self._prev_stats.get(dev)
        r_iops = w_iops = r_mb = w_mb = busy = 0.0
        if prev is not None and self._prev_ts > 0:
            pr, psr, pw, psw, pio = prev
            r_iops = max(0, r - pr) / dt
            w_iops = max(0, w - pw) / dt
            r_mb = (max(0, sr - psr) * 512.0) / (1024.0 * 1024.0) / dt
            w_mb = (max(0, sw - psw) * 512.0) / (1024.0 * 1024.0) / dt
            busy = min(100.0, (max(0, io_ms - pio) / (dt * 1000.0)) * 100.0)
        return DiskIoMetrics(
            device=dev,
            model=model,
            size_gib=size_gib,
            read_iops=r_iops,
            write_iops=w_iops,
            read_mb_s=r_mb,
            write_mb_s=w_mb,
            busy_pct=busy,
            temp_c=self._match_nvme_temp(dev, model, nvme_temps),
        )

    def sample(self, nvme_temps: dict[str, float] | None = None) -> StorageSnapshot:
        now = time.monotonic()
        dt = max(0.05, now - self._prev_ts)
        cur = _read_diskstats()
        temps = nvme_temps or {}
        disks = [self._build_disk_metric(dev, cur[dev], dt, now, temps) for dev in sorted(cur.keys())]
        self._prev_stats = cur
        self._prev_ts = now
        with self._lock:
            mounts = list(self._cached_mounts)
        return StorageSnapshot(
            disks=disks,
            mounts=mounts,
            total_read_iops=sum(d.read_iops for d in disks),
            total_write_iops=sum(d.write_iops for d in disks),
            total_read_mb_s=sum(d.read_mb_s for d in disks),
            total_write_mb_s=sum(d.write_mb_s for d in disks),
        )


def _generic_dev_candidates(home: Path) -> list[tuple[str, str, Path]]:
    out: list[tuple[str, str, Path]] = []
    for name in ("Projects", "src", "code", "dev", "workspace"):
        p = home / name
        if p.is_dir():
            out.append(("DEV", f"Dev ({name})", p))
    return out


def _generic_houdini_candidates(home: Path) -> list[tuple[str, str, Path]]:
    return [("DCC", f"Houdini ({p.name})", p) for p in sorted(home.glob("houdini[0-9]*")) if p.is_dir()]


def _win_hotspot_candidates(home: Path, dev_dirs: list[tuple[str, str, Path]]) -> list[tuple[str, str, Path]]:
    local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    prog_x86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
    return [
        ("LLM", "HuggingFace Cache", home / ".cache" / "huggingface"),
        ("LLM", "Ollama Models", home / ".ollama"),
        ("LLM", "LM Studio Models", home / ".lmstudio"),
        ("DCC", "Unreal Engine DDC", local_app / "UnrealEngine" / "Common" / "DerivedDataCache"),
        *_generic_houdini_candidates(home),
        ("DCC", "Nuke User Dir", home / ".nuke"),
        ("GAMES", "Steam Library", prog_x86 / "Steam" / "steamapps"),
        ("GAMES", "Games Folder", home / "Games"),
        *dev_dirs,
        ("DEV", "Cargo / Rust", home / ".cargo"),
        ("DEV", "Pip Cache", local_app / "pip" / "Cache"),
        ("DEV", "UV Cache", local_app / "uv" / "cache"),
        ("MEDIA", "Downloads", home / "Downloads"),
        ("MEDIA", "Videos", home / "Videos"),
    ]


def _macos_hotspot_candidates(home: Path, dev_dirs: list[tuple[str, str, Path]]) -> list[tuple[str, str, Path]]:
    caches = home / "Library" / "Caches"
    appsup = home / "Library" / "Application Support"
    return [
        ("LLM", "HuggingFace Cache", home / ".cache" / "huggingface"),
        ("LLM", "Ollama Models", home / ".ollama"),
        ("LLM", "LM Studio Models", home / ".lmstudio"),
        ("DCC", "Unreal Engine DDC", caches / "UnrealEngine" / "Common" / "DerivedDataCache"),
        *_generic_houdini_candidates(home),
        ("DCC", "Nuke User Dir", home / ".nuke"),
        ("GAMES", "Steam Library", appsup / "Steam"),
        ("APPS", "Applications", Path("/Applications")),
        ("DEV", "Homebrew Cache", caches / "Homebrew"),
        *dev_dirs,
        ("DEV", "Cargo / Rust", home / ".cargo"),
        ("DEV", "Pip / UV Cache", caches / "pip"),
        ("MEDIA", "Downloads", home / "Downloads"),
        ("MEDIA", "Movies", home / "Movies"),
    ]


def _linux_hotspot_candidates(home: Path, dev_dirs: list[tuple[str, str, Path]]) -> list[tuple[str, str, Path]]:
    extra_llm: list[tuple[str, str, Path]] = []
    llm_env = os.environ.get("RIGBAY_LLM_MODELS_DIR", "").strip()
    if llm_env:
        extra_llm.append(("LLM", "LLM Models", Path(os.path.expanduser(llm_env))))
    return [
        ("LLM", "HuggingFace Cache", home / ".cache" / "huggingface"),
        ("LLM", "Ollama Models", home / ".ollama"),
        ("LLM", "Ollama (System)", Path("/usr/share/ollama")),
        ("LLM", "Ollama (Var)", Path("/var/lib/ollama")),
        ("LLM", "vLLM Models", Path("/var/lib/vllm")),
        *extra_llm,
        ("LLM", "LM Studio Models", home / ".lmstudio"),
        ("LLM", "vLLM Cache", home / ".cache" / "vllm"),
        ("DCC", "Unreal Engine DDC", home / ".cache" / "UnrealEngine" / "Common" / "DerivedDataCache"),
        *_generic_houdini_candidates(home),
        ("DCC", "Nuke User Dir", home / ".nuke"),
        ("GAMES", "Steam Library", home / ".local" / "share" / "Steam"),
        ("GAMES", "Steam (Legacy)", home / ".steam" / "steam"),
        ("GAMES", "Games Folder", home / "Games"),
        ("GAMES", "Heroic / Lutris", home / ".local" / "share" / "lutris"),
        ("APPS", "Flatpak (User)", home / ".local" / "share" / "flatpak"),
        ("APPS", "Flatpak (System)", Path("/var/lib/flatpak")),
        *dev_dirs,
        ("DEV", "Cargo / Rust", home / ".cargo"),
        ("DEV", "Pip / UV Cache", home / ".cache" / "pip"),
        ("DEV", "Docker Data", Path("/var/lib/docker")),
        ("DEV", "Podman / Containers", home / ".local" / "share" / "containers"),
        ("MEDIA", "Downloads", home / "Downloads"),
        ("MEDIA", "Videos", home / "Videos"),
        ("SYS", "/var/cache", Path("/var/cache")),
        ("SYS", "/var/log", Path("/var/log")),
        ("SYS", "/usr", Path("/usr")),
        ("SYS", "/opt", Path("/opt")),
    ]


def _hotspot_candidates(home: Path) -> list[tuple[str, str, Path]]:
    dev_dirs = _generic_dev_candidates(home)
    if sys.platform == "win32":
        return _win_hotspot_candidates(home, dev_dirs)
    if sys.platform == "darwin":
        return _macos_hotspot_candidates(home, dev_dirs)
    return _linux_hotspot_candidates(home, dev_dirs)


def _multi_safe_rm(paths: list[Path], contents_only: bool = True) -> str:
    targets = [p for p in paths if p.exists()] or list(paths)
    cmds: list[str] = []
    for p in targets:
        c = safe_rm_command(p, contents_only=contents_only)
        if c and c not in cmds:
            cmds.append(c)
    if not cmds:
        return ""
    if sys.platform != "win32" and all(c.startswith("rm -rf ") for c in cmds):
        return "rm -rf " + " ".join(c[len("rm -rf ") :] for c in cmds)
    sep = "; " if sys.platform == "win32" else " && "
    return sep.join(cmds)


def _detect_linux_kernel_reclaim() -> ReclaimItem | None:
    dpkg_status = Path("/var/lib/dpkg/status")
    if not sys.platform.startswith("linux") or not dpkg_status.exists():
        return None
    try:
        raw = dpkg_status.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    running_rel = os.uname().release if hasattr(os, "uname") else platform.release()
    old_vers, kbytes = detect_old_kernels_from_dpkg_status(raw, running_rel)
    if not old_vers:
        return None
    ver_preview = ", ".join(old_vers[:3]) + ("…" if len(old_vers) > 3 else "")
    return ReclaimItem(
        label=f"Old Kernels ({len(old_vers)})",
        category="KERNEL",
        size_bytes=kbytes,
        detail=f"{ver_preview} · keeping {running_rel}",
        command="sudo apt autoremove --purge",
    )


def _win_reclaim_buckets(home: Path, glob_fn) -> tuple[list[tuple[str, str, list[Path], str, str]], list[Path], list[Path]]:
    local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    temp_dir = Path(os.environ.get("TEMP") or (local_app / "Temp"))
    nv_paths = [local_app / "NVIDIA" / "DXCache", local_app / "NVIDIA" / "GLCache"]
    py_paths = [local_app / "pip" / "Cache", local_app / "uv" / "cache"]
    raw_buckets = [
        ("Windows User Temp", "CACHE", [temp_dir], str(temp_dir), safe_rm_command(temp_dir, contents_only=True) or ""),
        ("NVIDIA Shader DXCache", "CACHE", nv_paths, r"%LOCALAPPDATA%\NVIDIA\DXCache + GLCache", _multi_safe_rm(nv_paths)),
        ("Python Pip / UV Cache", "PYTHON", py_paths, r"%LOCALAPPDATA%\pip\Cache + uv\cache", _multi_safe_rm(py_paths)),
        (
            "Unreal Engine DDC",
            "DCC",
            [local_app / "UnrealEngine" / "Common" / "DerivedDataCache"],
            "Unreal DerivedDataCache",
            safe_rm_command(local_app / "UnrealEngine" / "Common" / "DerivedDataCache", contents_only=True) or "",
        ),
    ]
    nuke_paths = [Path(p) for p in glob_fn(temp_dir, "nuke*")]
    houdini_paths = [Path(p) for p in glob_fn(temp_dir, "houdini_temp*")]
    return [b for b in raw_buckets if b[4]], nuke_paths, houdini_paths


def _macos_reclaim_buckets(home: Path, glob_fn) -> tuple[list[tuple[str, str, list[Path], str, str]], list[Path], list[Path]]:
    caches = home / "Library" / "Caches"
    buckets = [
        ("Homebrew Cache", "BREW", [caches / "Homebrew"], "~/Library/Caches/Homebrew", "brew cleanup --prune=all"),
        ("Python Pip / UV Cache", "PYTHON", [caches / "pip", caches / "uv"], "~/Library/Caches/pip + uv", "rm -rf ~/Library/Caches/pip ~/Library/Caches/uv"),
        (
            "Unreal Engine DDC",
            "DCC",
            [caches / "UnrealEngine" / "Common" / "DerivedDataCache"],
            "Unreal DerivedDataCache",
            "rm -rf ~/Library/Caches/UnrealEngine/Common/DerivedDataCache/*",
        ),
    ]
    nuke_paths = [Path(p) for p in glob_fn("/var/tmp", "nuke*") + glob_fn("/tmp", "nuke*")]
    houdini_paths = [Path(p) for p in glob_fn("/tmp", "houdini_temp*") + glob_fn("/var/tmp", "houdini_temp*")]
    return buckets, nuke_paths, houdini_paths


def _linux_reclaim_buckets(home: Path, glob_fn) -> tuple[list[tuple[str, str, list[Path], str, str]], list[Path], list[Path]]:
    buckets = [
        ("APT Package Cache", "APT", [Path("/var/cache/apt/archives")], "/var/cache/apt/archives", "sudo apt clean"),
        ("DNF Package Cache", "RPM", [Path("/var/cache/dnf"), Path("/var/cache/libdnf5")], "/var/cache/dnf", "sudo dnf clean all"),
        ("Pacman Package Cache", "PACMAN", [Path("/var/cache/pacman/pkg")], "/var/cache/pacman/pkg", "sudo paccache -rk2"),
        ("Python Pip / UV Cache", "PYTHON", [home / ".cache" / "pip", home / ".cache" / "uv"], "~/.cache/pip + ~/.cache/uv", "rm -rf ~/.cache/pip ~/.cache/uv"),
        ("Systemd Journal Logs", "LOGS", [Path("/var/log/journal")], "/var/log/journal", "sudo journalctl --vacuum-time=7d"),
        ("Trash & Thumbnails", "CACHE", [home / ".local" / "share" / "Trash", home / ".cache" / "thumbnails"], "~/.local/share/Trash + ~/.cache/thumbnails", "rm -rf ~/.cache/thumbnails/* ~/.local/share/Trash/files/*"),
        ("Node / Go Build Caches", "CACHE", [home / ".npm" / "_cacache", home / ".cache" / "go-build"], "~/.npm/_cacache + ~/.cache/go-build", "rm -rf ~/.npm/_cacache ~/.cache/go-build"),
        ("Shader / Mesa / NV Cache", "CACHE", [home / ".cache" / "nvidia", home / ".cache" / "mesa_shader_cache"], "~/.cache/nvidia + mesa_shader_cache", "rm -rf ~/.cache/nvidia ~/.cache/mesa_shader_cache"),
        (
            "Unreal Engine DDC",
            "DCC",
            [
                home / ".cache" / "UnrealEngine" / "Common" / "DerivedDataCache",
                home / ".config" / "Epic" / "UnrealEngine" / "Common" / "DerivedDataCache",
            ],
            "Unreal DerivedDataCache",
            "rm -rf ~/.cache/UnrealEngine/Common/DerivedDataCache/*",
        ),
    ]
    nuke_paths = [Path(p) for p in glob_fn("/var/tmp", "nuke*") + glob_fn("/tmp", "nuke*")]
    houdini_paths = [Path(p) for p in glob_fn("/tmp", "houdini_temp*") + glob_fn("/var/tmp", "houdini_temp*")]
    return buckets, nuke_paths, houdini_paths


def _append_dcc_env_bucket(
    buckets: list[tuple[str, str, list[Path], str, str]],
    paths: list[Path],
    env_var: str,
    label: str,
) -> None:
    raw = os.environ.get(env_var, "").strip()
    env_p = os.path.expanduser(raw) if raw else ""
    if (
        env_p
        and os.path.isdir(env_p)
        and not _is_link_or_reparse(env_p)
        and _is_owned_by_current_user(env_p)
        and safe_rm_command(env_p, contents_only=True)
    ):
        paths.insert(0, Path(os.path.realpath(env_p)))
    if not paths:
        return
    cmd = _multi_safe_rm(paths, contents_only=True)
    if cmd:
        detail = str(paths[0]) if len(paths) == 1 else f"{paths[0]} (+{len(paths) - 1} more)"
        buckets.append((label, "DCC", paths, detail, cmd))


class DiskUsageScanner:
    """Computes 'where all disk usage is': smart hotspots + interactive directory drill-down."""

    @staticmethod
    def scan_directory(target: str, cancel: threading.Event, limit: int = 40) -> list[DirEntryUsage]:
        root = os.path.abspath(os.path.expanduser(target))
        try:
            root_dev = os.stat(root).st_dev
            with os.scandir(root) as it:
                children = list(it)
        except OSError:
            return []

        entries: list[DirEntryUsage] = []
        for child in children:
            if cancel.is_set():
                break
            if child.path in SKIP_ROOT_DIRS:
                continue
            try:
                st = child.stat(follow_symlinks=False)
            except OSError:
                continue
            if root_dev and st.st_dev and st.st_dev != root_dev:
                continue
            is_dir = child.is_dir(follow_symlinks=False)
            sz, trunc = _dir_size_fast(child.path, cancel, root_dev=root_dev) if is_dir else (
                (st.st_blocks * 512 if getattr(st, "st_blocks", 0) > 0 else st.st_size),
                False,
            )
            if sz > 0:
                entries.append(DirEntryUsage(name=child.name, path=child.path, size_bytes=sz, is_dir=is_dir, truncated=trunc))
        entries.sort(key=lambda e: e.size_bytes, reverse=True)
        return entries[:limit]

    @staticmethod
    def scan_hotspots(cancel: threading.Event) -> list[DirEntryUsage]:
        """Scan high-signal LLM, gaming, container, system, and home storage buckets."""
        results: list[DirEntryUsage] = []
        seen_real: set[str] = set()
        for cat, label, path in _hotspot_candidates(Path.home()):
            if cancel.is_set():
                break
            if not path.exists():
                continue
            real = os.path.realpath(path)
            if real in seen_real:
                continue
            seen_real.add(real)
            try:
                st = os.stat(real)
            except OSError:
                continue
            sz, trunc = _dir_size_fast(real, cancel, root_dev=st.st_dev, max_entries=160_000)
            if sz >= 1024 * 1024:
                results.append(DirEntryUsage(name=label, path=real, size_bytes=sz, is_dir=True, category=cat, truncated=trunc))
        results.sort(key=lambda e: e.size_bytes, reverse=True)
        return results

    @staticmethod
    def scan_reclaimable(cancel: threading.Event) -> list[ReclaimItem]:
        """Scan safe reclaimable space buckets (old kernels, package/pip/shader caches). Read-only; never deletes."""
        items: list[ReclaimItem] = []
        if not cancel.is_set():
            k_item = _detect_linux_kernel_reclaim()
            if k_item is not None:
                items.append(k_item)

        from . import dcc

        home = Path.home()
        if sys.platform == "win32":
            buckets, nuke_paths, houdini_paths = _win_reclaim_buckets(home, dcc.safe_glob_dirs)
        elif sys.platform == "darwin":
            buckets, nuke_paths, houdini_paths = _macos_reclaim_buckets(home, dcc.safe_glob_dirs)
        else:
            buckets, nuke_paths, houdini_paths = _linux_reclaim_buckets(home, dcc.safe_glob_dirs)

        _append_dcc_env_bucket(buckets, nuke_paths, "NUKE_DISK_CACHE", "Nuke Disk Cache")
        _append_dcc_env_bucket(buckets, houdini_paths, "HOUDINI_TEMP_DIR", "Houdini Temp / Sim Cache")

        for label, cat, paths, detail, cmd in buckets:
            if cancel.is_set():
                break
            total = 0
            any_trunc = False
            for p in paths:
                if not p.exists():
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                sz, trunc = _dir_size_fast(str(p), cancel, root_dev=st.st_dev, max_entries=120_000)
                total += sz
                any_trunc |= trunc
            if total >= 1024 * 1024:
                items.append(ReclaimItem(label=label, category=cat, size_bytes=total, detail=detail, command=cmd, truncated=any_trunc))

        items.sort(key=lambda x: x.size_bytes, reverse=True)
        return items
