"""Cross-platform disk IOPS/throughput, mounted volume telemetry, and async storage breakdown scanner."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import platform
import re
import sys
import threading
import time

import psutil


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
    model: str             # e.g. "Samsung SSD 990 PRO 2TB"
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


def detect_old_kernels_from_dpkg_status(status_text: str, running_release: str) -> tuple[list[str], int]:
    """
    Parse /var/lib/dpkg/status for installed kernel packages strictly older than running_release.
    Returns (sorted_obsolete_versions, total_installed_bytes).
    """
    obsolete_versions: set[str] = set()
    total_kb = 0
    running = running_release.strip()
    if not running:
        return [], 0
    running_key = _kernel_ver_tuple(running)

    for block in status_text.split("\n\n"):
        if not block.strip():
            continue
        pkg = ""
        installed = False
        size_kb = 0
        for line in block.splitlines():
            if line.startswith("Package:"):
                pkg = line.split(":", 1)[1].strip()
            elif line.startswith("Status:"):
                st = line.split(":", 1)[1].strip()
                installed = "install ok installed" in st
            elif line.startswith("Installed-Size:"):
                val = line.split(":", 1)[1].strip()
                if val.isdigit():
                    size_kb = int(val)
        if not installed or not pkg:
            continue
        m = _KERNEL_PKG_RE.match(pkg)
        if not m:
            continue
        ver = m.group(1)
        # Skip running kernel release and any newer installed-but-not-yet-booted kernels
        if ver == running or running.startswith(f"{ver}-") or ver.startswith(f"{running}-"):
            continue
        ver_key = _kernel_ver_tuple(ver)
        if running_key and ver_key and ver_key >= running_key:
            continue
        obsolete_versions.add(ver)
        total_kb += size_kb

    return sorted(obsolete_versions), total_kb * 1024


def _read_sys(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_diskstats() -> dict[str, tuple[int, int, int, int, int]]:
    """Return {dev: (reads_completed, sectors_read, writes_completed, sectors_written, io_ms)}."""
    out: dict[str, tuple[int, int, int, int, int]] = {}
    if sys.platform.startswith("linux"):
        try:
            raw = Path("/proc/diskstats").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return out
        for line in raw.splitlines():
            parts = line.split()
            if len(parts) < 14:
                continue
            dev = parts[2]
            if not WHOLE_DISK_RE.match(dev):
                continue
            try:
                reads = int(parts[3])
                sec_r = int(parts[5])
                writes = int(parts[7])
                sec_w = int(parts[9])
                io_ms = int(parts[12])
                out[dev] = (reads, sec_r, writes, sec_w, io_ms)
            except ValueError:
                continue
        return out

    try:
        counters = psutil.disk_io_counters(perdisk=True) or {}
        for dev, c in counters.items():
            # On macOS, skip partition slices like disk0s1 if whole disk0 exists
            if sys.platform == "darwin" and re.match(r"^disk\d+s\d+", dev):
                continue
            io_ms = int(getattr(c, "busy_time", 0) or (getattr(c, "read_time", 0) + getattr(c, "write_time", 0)))
            out[dev] = (
                int(c.read_count),
                int(c.read_bytes // 512),
                int(c.write_count),
                int(c.write_bytes // 512),
                io_ms,
            )
    except Exception:
        pass
    return out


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
        # Baseline read so first UI tick has clean deltas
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
            self._mount_thread = threading.Thread(
                target=self._mount_loop, name="rigbay-mount-poll", daemon=True
            )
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
            except Exception:
                pass
            self._mount_ready.set()
            with self._lock:
                wait_s = self._mount_interval
            self._mount_wake.wait(wait_s)
            if not self._mount_stop.is_set():
                self._mount_wake.clear()

    def _discover_disk_meta(self) -> None:
        self._last_meta_ts = time.monotonic()
        if sys.platform.startswith("linux"):
            sys_block = Path("/sys/block")
            if not sys_block.exists():
                return
            for entry in sys_block.iterdir():
                dev = entry.name
                if not WHOLE_DISK_RE.match(dev):
                    continue
                model = _read_sys(f"/sys/block/{dev}/device/model") or dev
                model = re.sub(r"\s+", " ", model).strip()
                sectors_s = _read_sys(f"/sys/block/{dev}/size")
                size_gib = (int(sectors_s) * 512.0 / (1024**3)) if sectors_s.isdigit() else 0.0
                self._disk_meta[dev] = (model, size_gib)
            return
        if sys.platform == "win32":
            try:
                import winreg  # type: ignore[import-not-found]

                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\disk\Enum"
                ) as key:
                    cnt, _ = winreg.QueryValueEx(key, "Count")
                    for idx in range(int(cnt)):
                        try:
                            pnp, _ = winreg.QueryValueEx(key, str(idx))
                        except OSError:
                            continue
                        pnp_s = str(pnp)
                        m_prod = re.search(r"Prod_([^&\\]+)", pnp_s, re.IGNORECASE)
                        if m_prod:
                            model = m_prod.group(1).replace("_", " ").strip()
                        elif "\\" in pnp_s:
                            model = pnp_s.split("\\")[1].replace("_", " ").strip()
                        else:
                            model = f"PhysicalDrive{idx}"
                        self._disk_meta[f"PhysicalDrive{idx}"] = (model or f"PhysicalDrive{idx}", 0.0)
            except Exception:
                pass

    def _sample_mounts(self) -> list[MountMetrics]:
        by_dev: dict[str, list[MountMetrics]] = {}
        for part in psutil.disk_partitions(all=False):
            if sys.platform == "win32":
                if not part.fstype or "cdrom" in (part.opts or "").lower():
                    continue
            else:
                if part.fstype.lower() in VIRTUAL_FS:
                    continue
                if part.device.startswith("/dev/loop"):
                    continue
                if part.mountpoint.startswith(("/snap/", "/boot/efi", "/etc/", "/usr/")) or part.mountpoint in ("/boot", "/etc"):
                    continue
                if sys.platform == "darwin" and part.mountpoint.startswith("/System/Volumes/"):
                    continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            if usage.total < 1024 * 1024 * 1024:  # skip tiny <1 GiB boot/EFI partitions
                continue
            m = MountMetrics(
                mountpoint=part.mountpoint,
                device=part.device,
                fstype=part.fstype,
                total_gib=usage.total / (1024**3),
                used_gib=usage.used / (1024**3),
                free_gib=usage.free / (1024**3),
                used_pct=float(usage.percent),
            )
            by_dev.setdefault(part.device, []).append(m)

        # Deduplicate bind-mounts on the same underlying block device (prefer shortest mountpoint)
        mounts: list[MountMetrics] = []
        for dev_mounts in by_dev.values():
            dev_mounts.sort(key=lambda m: (len(m.mountpoint), m.mountpoint))
            mounts.append(dev_mounts[0])

        mounts.sort(
            key=lambda m: (
                0 if m.mountpoint in ("/", "C:\\", "C:/") else 1,
                -m.total_gib,
                m.mountpoint,
            )
        )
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

    def sample(self, nvme_temps: dict[str, float] | None = None) -> StorageSnapshot:
        now = time.monotonic()
        dt = max(0.05, now - self._prev_ts)
        cur = _read_diskstats()
        nvme_temps = nvme_temps or {}

        disks: list[DiskIoMetrics] = []
        tot_r_iops = 0.0
        tot_w_iops = 0.0
        tot_r_mb = 0.0
        tot_w_mb = 0.0

        for dev in sorted(cur.keys()):
            if dev not in self._disk_meta:
                if (now - self._last_meta_ts) >= 60.0:
                    self._discover_disk_meta()
                self._disk_meta.setdefault(dev, (dev, 0.0))
            model, size_gib = self._disk_meta[dev]
            r, sr, w, sw, io_ms = cur[dev]
            prev = self._prev_stats.get(dev)

            r_iops = w_iops = r_mb = w_mb = busy = 0.0
            if prev is not None and self._prev_ts > 0:
                pr, psr, pw, psw, pio = prev
                dr = max(0, r - pr)
                dw = max(0, w - pw)
                dsr = max(0, sr - psr)
                dsw = max(0, sw - psw)
                dio = max(0, io_ms - pio)

                r_iops = dr / dt
                w_iops = dw / dt
                r_mb = (dsr * 512.0) / (1024.0 * 1024.0) / dt
                w_mb = (dsw * 512.0) / (1024.0 * 1024.0) / dt
                busy = min(100.0, (dio / (dt * 1000.0)) * 100.0)

            temp_c = self._match_nvme_temp(dev, model, nvme_temps)

            disks.append(
                DiskIoMetrics(
                    device=dev,
                    model=model,
                    size_gib=size_gib,
                    read_iops=r_iops,
                    write_iops=w_iops,
                    read_mb_s=r_mb,
                    write_mb_s=w_mb,
                    busy_pct=busy,
                    temp_c=temp_c,
                )
            )
            tot_r_iops += r_iops
            tot_w_iops += w_iops
            tot_r_mb += r_mb
            tot_w_mb += w_mb

        self._prev_stats = cur
        self._prev_ts = now

        with self._lock:
            mounts = list(self._cached_mounts)

        return StorageSnapshot(
            disks=disks,
            mounts=mounts,
            total_read_iops=tot_r_iops,
            total_write_iops=tot_w_iops,
            total_read_mb_s=tot_r_mb,
            total_write_mb_s=tot_w_mb,
        )


SKIP_ROOT_DIRS = {"/proc", "/sys", "/dev", "/run", "/tmp"}


def _dir_size_fast(
    root_path: str,
    cancel: threading.Event,
    root_dev: int | None = None,
    max_entries: int = 250_000,
) -> tuple[int, bool]:
    """Iterative same-filesystem directory size calculation with cancellation and truncation flag."""
    total = 0
    truncated = False
    seen_inodes: set[tuple[int, int]] = set()
    stack = [root_path]
    visited = 0

    while stack:
        if cancel.is_set():
            break
        if visited >= max_entries:
            truncated = True
            break
        cur = stack.pop()
        if cur != root_path and cur in SKIP_ROOT_DIRS:
            continue
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if visited >= max_entries:
                        truncated = True
                        return total, True
                    visited += 1
                    if visited & 2047 == 0 and cancel.is_set():
                        return total, truncated
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if root_dev and st.st_dev and st.st_dev != root_dev:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        if st.st_nlink > 1 and st.st_ino:
                            key = (st.st_dev, st.st_ino)
                            if key in seen_inodes:
                                continue
                            seen_inodes.add(key)
                        blocks = getattr(st, "st_blocks", 0)
                        total += blocks * 512 if blocks > 0 else st.st_size
        except OSError:
            continue
    return total, truncated


class DiskUsageScanner:
    """Computes 'where all disk usage is': smart hotspots + interactive directory drill-down."""

    @staticmethod
    def scan_directory(
        target: str,
        cancel: threading.Event,
        limit: int = 40,
    ) -> list[DirEntryUsage]:
        root = os.path.abspath(os.path.expanduser(target))
        try:
            root_st = os.stat(root)
        except OSError:
            return []
        root_dev = root_st.st_dev

        entries: list[DirEntryUsage] = []
        try:
            with os.scandir(root) as it:
                children = list(it)
        except OSError:
            return []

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
            trunc = False
            if is_dir:
                sz, trunc = _dir_size_fast(child.path, cancel, root_dev=root_dev)
            else:
                blocks = getattr(st, "st_blocks", 0)
                sz = blocks * 512 if blocks > 0 else st.st_size
            if sz > 0:
                entries.append(
                    DirEntryUsage(
                        name=child.name,
                        path=child.path,
                        size_bytes=sz,
                        is_dir=is_dir,
                        truncated=trunc,
                    )
                )

        entries.sort(key=lambda e: e.size_bytes, reverse=True)
        return entries[:limit]

    @staticmethod
    def scan_hotspots(cancel: threading.Event) -> list[DirEntryUsage]:
        """Scan high-signal LLM, gaming, container, system, and home storage buckets."""
        home = Path.home()
        if sys.platform == "win32":
            local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
            prog_x86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
            candidates: list[tuple[str, str, Path]] = [
                ("LLM", "HuggingFace Cache", home / ".cache" / "huggingface"),
                ("LLM", "Ollama Models", home / ".ollama"),
                ("LLM", "LM Studio Models", home / ".lmstudio"),
                ("DCC", "Unreal Engine DDC", local_app / "UnrealEngine" / "Common" / "DerivedDataCache"),
                ("DCC", "Nuke User Dir", home / ".nuke"),
                ("GAMES", "Steam Library", prog_x86 / "Steam" / "steamapps"),
                ("GAMES", "Games Folder", home / "Games"),
                ("DEV", "Repos", home / "repos"),
                ("DEV", "Cargo / Rust", home / ".cargo"),
                ("DEV", "Pip Cache", local_app / "pip" / "Cache"),
                ("DEV", "UV Cache", local_app / "uv" / "cache"),
                ("MEDIA", "Downloads", home / "Downloads"),
                ("MEDIA", "Videos", home / "Videos"),
            ]
        elif sys.platform == "darwin":
            caches = home / "Library" / "Caches"
            appsup = home / "Library" / "Application Support"
            candidates = [
                ("LLM", "HuggingFace Cache", home / ".cache" / "huggingface"),
                ("LLM", "Ollama Models", home / ".ollama"),
                ("LLM", "LM Studio Models", home / ".lmstudio"),
                ("DCC", "Unreal Engine DDC", caches / "UnrealEngine" / "Common" / "DerivedDataCache"),
                ("DCC", "Nuke User Dir", home / ".nuke"),
                ("GAMES", "Steam Library", appsup / "Steam"),
                ("APPS", "Applications", Path("/Applications")),
                ("DEV", "Homebrew Cache", caches / "Homebrew"),
                ("DEV", "Repos", home / "repos"),
                ("DEV", "Cargo / Rust", home / ".cargo"),
                ("DEV", "Pip / UV Cache", caches / "pip"),
                ("MEDIA", "Downloads", home / "Downloads"),
                ("MEDIA", "Movies", home / "Movies"),
            ]
        else:
            candidates = [
                ("LLM", "HuggingFace Cache", home / ".cache" / "huggingface"),
                ("LLM", "Ollama Models", home / ".ollama"),
                ("LLM", "Ollama (System)", Path("/usr/share/ollama")),
                ("LLM", "LLM Stack Models", Path("/var/lib/llm-stack")),
                ("LLM", "LM Studio Models", home / ".lmstudio"),
                ("LLM", "vLLM Cache", home / ".cache" / "vllm"),
                ("DCC", "Unreal Engine DDC", home / ".cache" / "UnrealEngine" / "Common" / "DerivedDataCache"),
                ("DCC", "Houdini User Prefs", home / "houdini20.5"),
                ("DCC", "Nuke User Dir", home / ".nuke"),
                ("GAMES", "Steam Library", home / ".local" / "share" / "Steam"),
                ("GAMES", "Steam (Legacy)", home / ".steam" / "steam"),
                ("GAMES", "Games Folder", home / "Games"),
                ("GAMES", "Heroic / Lutris", home / ".local" / "share" / "lutris"),
                ("APPS", "Flatpak (User)", home / ".local" / "share" / "flatpak"),
                ("APPS", "Flatpak (System)", Path("/var/lib/flatpak")),
                ("DEV", "Repos", home / "repos"),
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

        results: list[DirEntryUsage] = []
        seen_real: set[str] = set()
        for cat, label, path in candidates:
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
            if sz >= 1024 * 1024:  # >= 1 MiB
                results.append(
                    DirEntryUsage(
                        name=label,
                        path=real,
                        size_bytes=sz,
                        is_dir=True,
                        category=cat,
                        truncated=trunc,
                    )
                )

        results.sort(key=lambda e: e.size_bytes, reverse=True)
        return results

    @staticmethod
    def scan_reclaimable(cancel: threading.Event) -> list[ReclaimItem]:
        """
        Scan safe reclaimable space buckets (old Linux kernels, APT cache, pip/uv cache,
        systemd journal logs, thumbnails/trash, npm/go build caches). Read-only; never deletes.
        """
        items: list[ReclaimItem] = []
        home = Path.home()

        # 1) Obsolete installed Linux kernel packages (pure /var/lib/dpkg/status parse)
        dpkg_status = Path("/var/lib/dpkg/status")
        if sys.platform.startswith("linux") and dpkg_status.exists() and not cancel.is_set():
            try:
                raw = dpkg_status.read_text(encoding="utf-8", errors="ignore")
                running_rel = os.uname().release if hasattr(os, "uname") else platform.release()
                old_vers, kbytes = detect_old_kernels_from_dpkg_status(raw, running_rel)
                if old_vers:
                    ver_preview = ", ".join(old_vers[:3]) + ("…" if len(old_vers) > 3 else "")
                    items.append(
                        ReclaimItem(
                            label=f"Old Kernels ({len(old_vers)})",
                            category="KERNEL",
                            size_bytes=kbytes,
                            detail=f"{ver_preview} · keeping {running_rel}",
                            command="sudo apt autoremove --purge",
                        )
                    )
            except OSError:
                pass

        # 2) Directory-backed safe cache buckets
        from .dcc import _is_link_or_reparse, _is_owned_by_current_user, safe_glob_dirs, safe_rm_command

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

        if sys.platform == "win32":
            local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
            temp_dir = Path(os.environ.get("TEMP") or (local_app / "Temp"))
            nv_paths = [local_app / "NVIDIA" / "DXCache", local_app / "NVIDIA" / "GLCache"]
            py_paths = [local_app / "pip" / "Cache", local_app / "uv" / "cache"]
            buckets: list[tuple[str, str, list[Path], str, str]] = [
                (
                    "Windows User Temp",
                    "CACHE",
                    [temp_dir],
                    str(temp_dir),
                    safe_rm_command(temp_dir, contents_only=True) or "",
                ),
                (
                    "NVIDIA Shader DXCache",
                    "CACHE",
                    nv_paths,
                    r"%LOCALAPPDATA%\NVIDIA\DXCache + GLCache",
                    _multi_safe_rm(nv_paths, contents_only=True),
                ),
                (
                    "Python Pip / UV Cache",
                    "PYTHON",
                    py_paths,
                    r"%LOCALAPPDATA%\pip\Cache + uv\cache",
                    _multi_safe_rm(py_paths, contents_only=True),
                ),
                (
                    "Unreal Engine DDC",
                    "DCC",
                    [local_app / "UnrealEngine" / "Common" / "DerivedDataCache"],
                    "Unreal DerivedDataCache",
                    safe_rm_command(local_app / "UnrealEngine" / "Common" / "DerivedDataCache", contents_only=True) or "",
                ),
            ]
            buckets = [b for b in buckets if b[4]]
            nuke_paths = [Path(p) for p in safe_glob_dirs(temp_dir, "nuke*")]
            houdini_paths = [Path(p) for p in safe_glob_dirs(temp_dir, "houdini_temp*")]
        elif sys.platform == "darwin":
            caches = home / "Library" / "Caches"
            buckets = [
                (
                    "Homebrew Cache",
                    "BREW",
                    [caches / "Homebrew"],
                    "~/Library/Caches/Homebrew",
                    "brew cleanup --prune=all",
                ),
                (
                    "Python Pip / UV Cache",
                    "PYTHON",
                    [caches / "pip", caches / "uv"],
                    "~/Library/Caches/pip + uv",
                    "rm -rf ~/Library/Caches/pip ~/Library/Caches/uv",
                ),
                (
                    "Unreal Engine DDC",
                    "DCC",
                    [caches / "UnrealEngine" / "Common" / "DerivedDataCache"],
                    "Unreal DerivedDataCache",
                    "rm -rf ~/Library/Caches/UnrealEngine/Common/DerivedDataCache/*",
                ),
            ]
            nuke_paths = [Path(p) for p in safe_glob_dirs("/var/tmp", "nuke*") + safe_glob_dirs("/tmp", "nuke*")]
            houdini_paths = [Path(p) for p in safe_glob_dirs("/tmp", "houdini_temp*") + safe_glob_dirs("/var/tmp", "houdini_temp*")]
        else:
            buckets = [
                (
                    "APT Package Cache",
                    "APT",
                    [Path("/var/cache/apt/archives")],
                    "/var/cache/apt/archives",
                    "sudo apt clean",
                ),
                (
                    "DNF Package Cache",
                    "RPM",
                    [Path("/var/cache/dnf"), Path("/var/cache/libdnf5")],
                    "/var/cache/dnf",
                    "sudo dnf clean all",
                ),
                (
                    "Pacman Package Cache",
                    "PACMAN",
                    [Path("/var/cache/pacman/pkg")],
                    "/var/cache/pacman/pkg",
                    "sudo paccache -rk2",
                ),
                (
                    "Python Pip / UV Cache",
                    "PYTHON",
                    [home / ".cache" / "pip", home / ".cache" / "uv"],
                    "~/.cache/pip + ~/.cache/uv",
                    "rm -rf ~/.cache/pip ~/.cache/uv",
                ),
                (
                    "Systemd Journal Logs",
                    "LOGS",
                    [Path("/var/log/journal")],
                    "/var/log/journal",
                    "sudo journalctl --vacuum-time=7d",
                ),
                (
                    "Trash & Thumbnails",
                    "CACHE",
                    [home / ".local" / "share" / "Trash", home / ".cache" / "thumbnails"],
                    "~/.local/share/Trash + ~/.cache/thumbnails",
                    "rm -rf ~/.cache/thumbnails/* ~/.local/share/Trash/files/*",
                ),
                (
                    "Node / Go Build Caches",
                    "CACHE",
                    [home / ".npm" / "_cacache", home / ".cache" / "go-build"],
                    "~/.npm/_cacache + ~/.cache/go-build",
                    "rm -rf ~/.npm/_cacache ~/.cache/go-build",
                ),
                (
                    "Shader / Mesa / NV Cache",
                    "CACHE",
                    [home / ".cache" / "nvidia", home / ".cache" / "mesa_shader_cache"],
                    "~/.cache/nvidia + mesa_shader_cache",
                    "rm -rf ~/.cache/nvidia ~/.cache/mesa_shader_cache",
                ),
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
            nuke_paths = [Path(p) for p in safe_glob_dirs("/var/tmp", "nuke*") + safe_glob_dirs("/tmp", "nuke*")]
            houdini_paths = [Path(p) for p in safe_glob_dirs("/tmp", "houdini_temp*") + safe_glob_dirs("/var/tmp", "houdini_temp*")]

        # Dynamically include active Nuke Disk Cache & Houdini Temp / Sim Cache dirs if present & safe
        nuke_env_raw = os.environ.get("NUKE_DISK_CACHE", "").strip()
        nuke_env = os.path.expanduser(nuke_env_raw) if nuke_env_raw else ""
        if (
            nuke_env
            and os.path.isdir(nuke_env)
            and not _is_link_or_reparse(nuke_env)
            and _is_owned_by_current_user(nuke_env)
            and safe_rm_command(nuke_env, contents_only=True)
        ):
            nuke_paths.insert(0, Path(os.path.realpath(nuke_env)))
        if nuke_paths:
            ncmd = _multi_safe_rm(nuke_paths, contents_only=True)
            if ncmd:
                ndetail = str(nuke_paths[0]) if len(nuke_paths) == 1 else f"{nuke_paths[0]} (+{len(nuke_paths) - 1} more)"
                buckets.append(("Nuke Disk Cache", "DCC", nuke_paths, ndetail, ncmd))

        h_env_raw = os.environ.get("HOUDINI_TEMP_DIR", "").strip()
        h_env = os.path.expanduser(h_env_raw) if h_env_raw else ""
        if (
            h_env
            and os.path.isdir(h_env)
            and not _is_link_or_reparse(h_env)
            and _is_owned_by_current_user(h_env)
            and safe_rm_command(h_env, contents_only=True)
        ):
            houdini_paths.insert(0, Path(os.path.realpath(h_env)))
        if houdini_paths:
            hcmd = _multi_safe_rm(houdini_paths, contents_only=True)
            if hcmd:
                hdetail = (
                    str(houdini_paths[0])
                    if len(houdini_paths) == 1
                    else f"{houdini_paths[0]} (+{len(houdini_paths) - 1} more)"
                )
                buckets.append(("Houdini Temp / Sim Cache", "DCC", houdini_paths, hdetail, hcmd))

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
            if total >= 1024 * 1024:  # >= 1 MiB
                items.append(
                    ReclaimItem(
                        label=label,
                        category=cat,
                        size_bytes=total,
                        detail=detail,
                        command=cmd,
                        truncated=any_trunc,
                    )
                )

        items.sort(key=lambda x: x.size_bytes, reverse=True)
        return items
