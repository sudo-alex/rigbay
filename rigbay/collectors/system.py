"""Cross-platform CPU, thermals, fans, memory, swap, and workload telemetry collector."""

from __future__ import annotations

from dataclasses import dataclass, field
import glob
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import psutil

from .gpu import GAME_PATTERNS, LLM_PATTERNS, GpuMetrics


@dataclass
class TempReading:
    source: str       # e.g. "k10temp", "nvme0", "it8696"
    label: str        # e.g. "CPU Tctl", "NVMe 0", "Board"
    temp_c: float
    category: str     # "cpu" | "nvme" | "board" | "nic"
    device_key: str = ""  # e.g. "nvme0" for binding to disk card


@dataclass
class FanReading:
    source: str
    label: str
    rpm: int


@dataclass
class CpuMetrics:
    model: str
    util_total_pct: float
    per_core_pct: list[float]
    freq_ghz: float
    freq_max_ghz: float
    temp_c: float | None
    ccd_temp_c: float | None
    load_1m: float
    load_5m: float
    load_15m: float
    cores_physical: int
    cores_logical: int
    per_core_split: list[tuple[float, float, float]] = field(default_factory=list)  # (user%, sys%, iowait%)
    util_user_pct: float = 0.0
    util_sys_pct: float = 0.0
    util_iowait_pct: float = 0.0


@dataclass
class MemoryMetrics:
    total_gib: float
    used_app_gib: float      # total - available (real app pressure)
    available_gib: float     # free + reclaimable cache
    free_strict_gib: float   # truly unallocated RAM
    cached_gib: float        # buffers + page cache + slab reclaimable
    shared_gib: float        # tmpfs / shmem
    swap_total_gib: float
    swap_used_gib: float
    swap_free_gib: float

    @property
    def used_pct(self) -> float:
        return (self.used_app_gib / self.total_gib * 100.0) if self.total_gib > 0 else 0.0

    @property
    def cache_pct(self) -> float:
        return (self.cached_gib / self.total_gib * 100.0) if self.total_gib > 0 else 0.0

    @property
    def swap_pct(self) -> float:
        return (self.swap_used_gib / self.swap_total_gib * 100.0) if self.swap_total_gib > 0 else 0.0


@dataclass
class ProcessBrief:
    pid: int
    name: str
    cpu_pct: float
    mem_gib: float
    tag: str = ""


@dataclass
class WorkloadBadge:
    kind: str   # "LLM" | "GAME"
    label: str
    detail: str


@dataclass
class SystemSnapshot:
    hostname: str
    kernel: str
    uptime_s: float
    cpu: CpuMetrics
    memory: MemoryMetrics
    temps: list[TempReading] = field(default_factory=list)
    fans: list[FanReading] = field(default_factory=list)
    nvme_temps: dict[str, float] = field(default_factory=dict)
    top_processes: list[ProcessBrief] = field(default_factory=list)
    workloads: list[WorkloadBadge] = field(default_factory=list)


def _read_text(path: str | Path) -> str:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _clean_cpu_name(name: str) -> str:
    s = name.strip()
    s = re.sub(r"\s+8-Core Processor$", "", s)
    s = re.sub(r"\s+\d+-Core Processor$", "", s)
    s = re.sub(r"^AMD\s+", "", s)
    s = re.sub(r"^Intel\(R\)\s+Core\(TM\)\s+", "Core ", s)
    s = re.sub(r"\s+CPU\s+@.*$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or "CPU"


def _detect_cpu_model() -> str:
    if sys.platform.startswith("linux"):
        raw = _read_text("/proc/cpuinfo")
        for line in raw.splitlines():
            if line.startswith("model name"):
                _, val = line.split(":", 1)
                return _clean_cpu_name(val)
    elif sys.platform == "win32":
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if val:
                    return _clean_cpu_name(str(val))
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return _clean_cpu_name(proc.stdout.strip())
        except (OSError, subprocess.TimeoutExpired):
            pass
    fallback = platform.processor() or platform.machine()
    return _clean_cpu_name(fallback) if fallback else "CPU"


def _read_meminfo() -> MemoryMetrics:
    if not sys.platform.startswith("linux"):
        gib = 1.0 / (1024.0**3)
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        total = vm.total * gib
        avail = vm.available * gib
        used_app = max(0.0, total - avail)
        free_strict = getattr(vm, "free", vm.available) * gib
        cached = (getattr(vm, "cached", 0) + getattr(vm, "buffers", 0) + getattr(vm, "inactive", 0)) * gib
        shared = getattr(vm, "shared", 0) * gib
        return MemoryMetrics(
            total_gib=total,
            used_app_gib=used_app,
            available_gib=avail,
            free_strict_gib=free_strict,
            cached_gib=min(total, cached),
            shared_gib=shared,
            swap_total_gib=sw.total * gib,
            swap_used_gib=sw.used * gib,
            swap_free_gib=sw.free * gib,
        )

    vals: dict[str, int] = {}
    raw = _read_text("/proc/meminfo")
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            key = parts[0].rstrip(":")
            try:
                vals[key] = int(parts[1])  # KiB
            except ValueError:
                pass

    kib_to_gib = 1.0 / (1024.0 * 1024.0)
    total = vals.get("MemTotal", 0)
    free = vals.get("MemFree", 0)
    avail = vals.get("MemAvailable", free)
    buffers = vals.get("Buffers", 0)
    cached = vals.get("Cached", 0)
    sreclaim = vals.get("SReclaimable", 0)
    shmem = vals.get("Shmem", 0)
    swap_total = vals.get("SwapTotal", 0)
    swap_free = vals.get("SwapFree", 0)

    used_app = max(0, total - avail)
    # Effective cache (exclude shmem which overlaps with Cached in Linux meminfo)
    cache_only = max(0, buffers + cached + sreclaim - shmem)

    return MemoryMetrics(
        total_gib=total * kib_to_gib,
        used_app_gib=used_app * kib_to_gib,
        available_gib=avail * kib_to_gib,
        free_strict_gib=free * kib_to_gib,
        cached_gib=cache_only * kib_to_gib,
        shared_gib=shmem * kib_to_gib,
        swap_total_gib=swap_total * kib_to_gib,
        swap_used_gib=max(0, swap_total - swap_free) * kib_to_gib,
        swap_free_gib=swap_free * kib_to_gib,
    )


class _HwmonCache:
    """Caches static /sys/class/hwmon discovery & labels to keep 1s polling Conky-light."""

    def __init__(self) -> None:
        self._last_discover_ts: float = 0.0
        self._last_slow_ts: float = 0.0
        # (input_path, source, label, category, device_key, is_nvme_composite)
        self._fast_temps: list[tuple[str, str, str, str, str, bool]] = []
        self._slow_temps: list[tuple[str, str, str, str, str, bool]] = []
        # (input_path, source, label)
        self._fans: list[tuple[str, str, str]] = []
        self._cached_slow_temps: list[TempReading] = []
        self._cached_nvme_temps: dict[str, float] = {}
        self._cached_fans: list[FanReading] = []

    def _discover(self) -> None:
        fast_t: list[tuple[str, str, str, str, str, bool]] = []
        slow_t: list[tuple[str, str, str, str, str, bool]] = []
        fans_m: list[tuple[str, str, str]] = []
        fan_idx = 1

        for hdir in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            name = _read_text(f"{hdir}/name")
            if not name:
                continue
            dev_path = os.path.realpath(f"{hdir}/device") if os.path.exists(f"{hdir}/device") else ""
            dev_base = os.path.basename(dev_path)
            low_name = name.lower()

            for tf in sorted(glob.glob(f"{hdir}/temp*_input")):
                num = os.path.basename(tf).replace("temp", "").replace("_input", "")
                lbl = _read_text(f"{hdir}/temp{num}_label") or f"temp{num}"
                if low_name in ("k10temp", "coretemp", "zenpower", "cpu_thermal"):
                    fast_t.append((tf, name, lbl, "cpu", "", False))
                elif low_name == "nvme":
                    # NVMe temp1_input sends a PCIe Admin Get Log Page (~0.5ms/drive); poll at 2.5s cadence
                    is_comp = lbl.lower() == "composite"
                    if is_comp or num == "1":
                        slow_t.append((tf, dev_base or name, dev_base.upper() if dev_base else "NVMe", "nvme", dev_base, is_comp))
                elif low_name.startswith(("r8169", "iwlwifi", "ath", "igc", "e1000")):
                    slow_t.append((tf, name, "NIC", "nic", "", False))
                else:
                    src = name.split("_")[0]
                    slow_t.append((tf, src, f"{src} {lbl}", "board", "", False))

            for ff in sorted(glob.glob(f"{hdir}/fan*_input")):
                num = os.path.basename(ff).replace("fan", "").replace("_input", "")
                lbl = _read_text(f"{hdir}/fan{num}_label") or f"Fan {fan_idx}"
                fans_m.append((ff, name.split("_")[0], lbl))
                fan_idx += 1

        self._fast_temps = fast_t
        self._slow_temps = slow_t
        self._fans = fans_m
        self._last_discover_ts = time.monotonic()

    @staticmethod
    def _read_temp_val(path: str) -> float | None:
        raw_val = _read_text(path)
        if not raw_val:
            return None
        try:
            val_c = int(raw_val) / 1000.0
        except ValueError:
            return None
        if val_c <= 1.0 or val_c >= 120.0:
            return None
        return val_c

    def sample(self) -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
        now = time.monotonic()
        if not self._last_discover_ts or (now - self._last_discover_ts) >= 60.0:
            self._discover()

        temps: list[TempReading] = []

        # Ultra-fast CPU MSR sensors (~0.03ms) every 1s tick
        for path, src, lbl, cat, dev_key, _ in self._fast_temps:
            val_c = self._read_temp_val(path)
            if val_c is not None:
                temps.append(TempReading(source=src, label=lbl, temp_c=val_c, category=cat, device_key=dev_key))

        # NVMe PCIe admin sensors + slow SMBus/board/NIC temps + fans every 2.5s to stay Conky-light
        if not self._last_slow_ts or (now - self._last_slow_ts) >= 2.5:
            slow_res: list[TempReading] = []
            nvme_res: dict[str, float] = {}
            for path, src, lbl, cat, dev_key, is_comp in self._slow_temps:
                val_c = self._read_temp_val(path)
                if val_c is None:
                    continue
                if cat == "nvme":
                    if is_comp or dev_key not in nvme_res:
                        nvme_res[dev_key] = val_c
                        if is_comp:
                            slow_res.append(TempReading(source=src, label=lbl, temp_c=val_c, category="nvme", device_key=dev_key))
                else:
                    slow_res.append(TempReading(source=src, label=lbl, temp_c=val_c, category=cat, device_key=dev_key))
            fan_res: list[FanReading] = []
            for path, src, lbl in self._fans:
                raw_rpm = _read_text(path)
                try:
                    rpm = int(raw_rpm)
                except ValueError:
                    continue
                if 100 <= rpm <= 15000:
                    fan_res.append(FanReading(source=src, label=lbl, rpm=rpm))
            self._cached_slow_temps = slow_res
            self._cached_nvme_temps = nvme_res
            self._cached_fans = fan_res
            self._last_slow_ts = now

        temps.extend(self._cached_slow_temps)
        return temps, list(self._cached_fans), dict(self._cached_nvme_temps)


def parse_librehardwaremonitor_json(
    data: dict,
) -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
    """Parse optional LibreHardwareMonitor HTTP JSON (http://127.0.0.1:8085/data.json) on Windows."""
    temps: list[TempReading] = []
    fans: list[FanReading] = []
    nvme_temps: dict[str, float] = {}

    def _parse_num(raw: str) -> float | None:
        m = re.search(r"(-?\d+(?:[.,]\d+)?)", str(raw or ""))
        if not m:
            return None
        try:
            return float(m.group(1).replace(",", "."))
        except ValueError:
            return None

    def _walk(node: dict, hw_name: str = "", hw_kind: str = "", group_name: str = "") -> None:
        text = str(node.get("Text") or "").strip()
        img = str(node.get("ImageURL") or "").lower()
        val_s = str(node.get("Value") or "").strip()
        children = node.get("Children") or []

        cur_hw = hw_name
        cur_kind = hw_kind
        cur_grp = group_name

        if "cpu.png" in img:
            cur_hw, cur_kind = text, "cpu"
        elif "mainboard.png" in img or "chip.png" in img:
            cur_hw, cur_kind = text, "board"
        elif "hdd.png" in img:
            cur_hw, cur_kind = text, "nvme"
        elif "nvidia.png" in img or "ati.png" in img or "intel.png" in img:
            cur_hw, cur_kind = text, "gpu"

        if text.lower() in ("temperatures", "fans"):
            cur_grp = text.lower()

        if not children and val_s and cur_kind != "gpu":
            num = _parse_num(val_s)
            if num is not None:
                if cur_grp == "temperatures" and "°c" in val_s.lower() and 1.0 < num < 120.0:
                    if cur_kind == "cpu":
                        lbl = "Tctl" if any(k in text.lower() for k in ("package", "tctl", "tdie")) else text
                        temps.append(TempReading(source="lhm", label=lbl, temp_c=num, category="cpu"))
                    elif cur_kind == "nvme":
                        dev_key = re.sub(r"[^a-z0-9]+", "", cur_hw.lower())[:16] or "nvme"
                        if dev_key not in nvme_temps:
                            nvme_temps[dev_key] = num
                            temps.append(
                                TempReading(
                                    source=cur_hw[:14] or "NVMe",
                                    label=cur_hw[:18] or "NVMe",
                                    temp_c=num,
                                    category="nvme",
                                    device_key=dev_key,
                                )
                            )
                    elif cur_kind == "board":
                        temps.append(TempReading(source="board", label=text[:18], temp_c=num, category="board"))
                elif cur_grp == "fans" and "rpm" in val_s.lower():
                    rpm = int(round(num))
                    if 100 <= rpm <= 15000:
                        fans.append(FanReading(source="lhm", label=text[:18], rpm=rpm))

        for ch in children:
            if isinstance(ch, dict):
                _walk(ch, cur_hw, cur_kind, cur_grp)

    if isinstance(data, dict):
        _walk(data)
    return temps, fans, nvme_temps


class _LhmNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _WinLhmReader:
    """Zero-admin optional LibreHardwareMonitor web-server sensor reader on a background thread (never blocks UI)."""

    def __init__(self, url: str = "http://127.0.0.1:8085/data.json") -> None:
        self._url = url
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._ready_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._poll_interval: float = 2.0
        self._cached: tuple[list[TempReading], list[FanReading], dict[str, float]] = ([], [], {})
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _LhmNoRedirect())

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._ready_ev.clear()
            self._thread = threading.Thread(target=self._loop, name="rigbay-lhm-probe", daemon=True)
            self._thread.start()

    def wait_initial(self, timeout_s: float = 0.35) -> None:
        """Start if needed and wait briefly for initial localhost LHM probe during startup."""
        if self._thread is None or not self._thread.is_alive():
            self.start()
        self._ready_ev.wait(timeout=max(0.0, float(timeout_s)))

    def stop(self) -> None:
        self._stop_ev.set()
        self._ready_ev.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=0.4)

    def set_poll_interval(self, interval_s: float) -> None:
        self._poll_interval = max(2.0, float(interval_s))

    def _loop(self) -> None:
        while not self._stop_ev.is_set():
            wait_s = 30.0
            try:
                req = urllib.request.Request(self._url, headers={"Accept": "application/json"})
                with self._opener.open(req, timeout=0.25) as resp:
                    raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
                data = json.loads(raw)
                parsed = parse_librehardwaremonitor_json(data)
                with self._lock:
                    self._cached = parsed
                wait_s = self._poll_interval
            except Exception:
                with self._lock:
                    self._cached = ([], [], {})
                wait_s = 30.0
            self._ready_ev.set()
            self._stop_ev.wait(wait_s)

    def sample(self) -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
        if self._thread is None or not self._thread.is_alive():
            self.start()
        with self._lock:
            return self._cached


def wait_initial_hwmon(timeout_s: float = 0.35) -> None:
    """Wait briefly for optional Windows LHM background probe during one-time hardware discovery."""
    if sys.platform == "win32":
        _WIN_LHM_READER.wait_initial(timeout_s)


def set_hwmon_poll_interval(interval_s: float) -> None:
    """Adjust optional background sensor polling cadence (used for hidden-state throttling)."""
    if sys.platform == "win32":
        _WIN_LHM_READER.set_poll_interval(interval_s)


def stop_hwmon_readers() -> None:
    """Stop optional background sensor readers cleanly on shutdown."""
    _WIN_LHM_READER.stop()


_HWMON_CACHE = _HwmonCache()
_WIN_LHM_READER = _WinLhmReader()
_CPUFREQ_CUR_PATHS: list[str] | None = None
_CPUFREQ_MAX_GHZ: float | None = None


def _read_hwmon() -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
    """Direct cached sysfs /sys/class/hwmon on Linux; optional LHM on Windows; psutil fallback on macOS."""
    if sys.platform.startswith("linux"):
        return _HWMON_CACHE.sample()
    if sys.platform == "win32":
        return _WIN_LHM_READER.sample()
    # macOS / other POSIX: use psutil.sensors_temperatures() if supported, else cleanly empty
    temps: list[TempReading] = []
    if hasattr(psutil, "sensors_temperatures"):
        try:
            raw = psutil.sensors_temperatures() or {}
            for chip, entries in raw.items():
                for ent in entries:
                    tc = float(getattr(ent, "current", 0.0) or 0.0)
                    if 1.0 < tc < 120.0:
                        lbl = getattr(ent, "label", "") or chip
                        cat = "cpu" if any(k in f"{chip} {lbl}".lower() for k in ("cpu", "core", "package", "tdie")) else "board"
                        temps.append(TempReading(source=chip[:12], label=lbl[:18], temp_c=tc, category=cat))
        except Exception:
            pass
    return temps, [], {}


def _read_cpu_freq_ghz() -> tuple[float, float]:
    global _CPUFREQ_CUR_PATHS, _CPUFREQ_MAX_GHZ
    if _CPUFREQ_CUR_PATHS is None:
        _CPUFREQ_CUR_PATHS = sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"))
        max_vals: list[float] = []
        for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq"):
            raw = _read_text(path)
            if raw.isdigit():
                max_vals.append(int(raw) / 1_000_000.0)
        _CPUFREQ_MAX_GHZ = max(max_vals) if max_vals else 0.0

    cur_vals: list[float] = []
    for path in _CPUFREQ_CUR_PATHS:
        raw = _read_text(path)
        if raw.isdigit():
            cur_vals.append(int(raw) / 1_000_000.0)
    if cur_vals:
        return (sum(cur_vals) / len(cur_vals), _CPUFREQ_MAX_GHZ or max(cur_vals))
    if hasattr(psutil, "cpu_freq"):
        try:
            freq = psutil.cpu_freq()
            if freq:
                return (freq.current / 1000.0, (freq.max or freq.current) / 1000.0)
        except Exception:
            pass
    return (0.0, 0.0)


def parse_proc_stat_cores(text: str) -> list[tuple[int, int, int, int, int]]:
    """
    Parse /proc/stat per-CPU lines (cpu0..cpuN) into [(user_nice, sys_irq, iowait, idle, total)].
    Scales cleanly to 256+ logical cores in a single file read.
    """
    rows: list[tuple[int, tuple[int, int, int, int, int]]] = []
    for line in text.splitlines():
        if not line.startswith("cpu"):
            if rows:
                break
            continue
        parts = line.split()
        tag = parts[0]
        if tag == "cpu" or not tag[3:].isdigit():
            continue
        idx = int(tag[3:])
        vals = [int(x) for x in parts[1:11] if x.isdigit()]
        if len(vals) < 5:
            continue
        user = vals[0]
        nice = vals[1]
        system = vals[2]
        idle = vals[3]
        iowait = vals[4]
        irq = vals[5] if len(vals) > 5 else 0
        softirq = vals[6] if len(vals) > 6 else 0
        steal = vals[7] if len(vals) > 7 else 0
        usr_tot = user + nice
        sys_tot = system + irq + softirq + steal
        total = usr_tot + sys_tot + iowait + idle
        rows.append((idx, (usr_tot, sys_tot, iowait, idle, total)))
    rows.sort(key=lambda r: r[0])
    return [r[1] for r in rows]


def _read_proc_stat_cores() -> list[tuple[int, int, int, int, int]]:
    return parse_proc_stat_cores(_read_text("/proc/stat"))


class SystemCollector:
    """Fast, low-CPU collector for CPU, memory, hwmon thermals, fans, and workloads."""

    def __init__(self, scan_processes: bool = True) -> None:
        self._hostname = socket.gethostname()
        if sys.platform.startswith("linux") and hasattr(os, "uname"):
            self._kernel = os.uname().release.split("+")[0]
        elif sys.platform == "win32":
            self._kernel = f"Win{platform.release()}"
        elif sys.platform == "darwin":
            mac_v = platform.mac_ver()[0]
            self._kernel = f"macOS {mac_v}" if mac_v else f"Darwin {platform.release()}"
        else:
            self._kernel = platform.release().split("+")[0]
        self._cpu_model = _detect_cpu_model()
        self._cores_physical = psutil.cpu_count(logical=False) or os.cpu_count() or 1
        self._cores_logical = psutil.cpu_count(logical=True) or os.cpu_count() or 1
        self._scan_processes = scan_processes
        # Prime both /proc/stat per-core split (Linux) and psutil per-core times (Windows/macOS)
        self._prev_core_stat = _read_proc_stat_cores() if sys.platform.startswith("linux") else []
        if not sys.platform.startswith("linux"):
            try:
                psutil.cpu_times_percent(interval=None, percpu=True)
            except Exception:
                pass
        psutil.cpu_percent(interval=None, percpu=True)
        self._last_proc_scan = 0.0
        self._cached_procs: list[ProcessBrief] = []
        self._cached_proc_workloads: list[WorkloadBadge] = []

    def _sample_per_core_split(self) -> tuple[list[float], list[tuple[float, float, float]]]:
        if sys.platform.startswith("linux"):
            cur = _read_proc_stat_cores()
            if cur and len(cur) == len(self._prev_core_stat):
                totals: list[float] = []
                splits: list[tuple[float, float, float]] = []
                for (pu, ps, piw, _pidle, pt), (cu, cs, ciw, _cidle, ct) in zip(self._prev_core_stat, cur):
                    dt = ct - pt
                    if dt <= 0:
                        totals.append(0.0)
                        splits.append((0.0, 0.0, 0.0))
                        continue
                    u_p = max(0.0, min(100.0, ((cu - pu) / dt) * 100.0))
                    s_p = max(0.0, min(100.0 - u_p, ((cs - ps) / dt) * 100.0))
                    iw_p = max(0.0, min(100.0 - u_p - s_p, ((ciw - piw) / dt) * 100.0))
                    totals.append(min(100.0, u_p + s_p + iw_p))
                    splits.append((u_p, s_p, iw_p))
                self._prev_core_stat = cur
                return totals, splits
            if cur:
                self._prev_core_stat = cur
        else:
            try:
                ctp = psutil.cpu_times_percent(interval=None, percpu=True)
                if ctp:
                    totals_w: list[float] = []
                    splits_w: list[tuple[float, float, float]] = []
                    for t in ctp:
                        u_p = max(0.0, min(100.0, float(getattr(t, "user", 0.0)) + float(getattr(t, "nice", 0.0))))
                        s_raw = float(getattr(t, "system", 0.0)) + float(getattr(t, "interrupt", 0.0)) + float(getattr(t, "dpc", 0.0))
                        s_p = max(0.0, min(100.0 - u_p, s_raw))
                        iw_p = max(0.0, min(100.0 - u_p - s_p, float(getattr(t, "iowait", 0.0))))
                        totals_w.append(min(100.0, u_p + s_p + iw_p))
                        splits_w.append((u_p, s_p, iw_p))
                    return totals_w, splits_w
            except Exception:
                pass
        per_core = [float(x) for x in psutil.cpu_percent(interval=None, percpu=True)]
        return per_core, [(v, 0.0, 0.0) for v in per_core]

    def _scan_processes_and_workloads(self) -> tuple[list[ProcessBrief], list[WorkloadBadge]]:
        now = time.monotonic()
        # Scan process list at most every 3 seconds to stay Conky-light
        if now - self._last_proc_scan < 3.0:
            return self._cached_procs, self._cached_proc_workloads
        self._last_proc_scan = now

        briefs: list[ProcessBrief] = []
        workloads: list[WorkloadBadge] = []
        seen_tags: set[str] = set()

        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
            try:
                info = p.info
                name = info.get("name") or ""
                if not name:
                    continue
                cpu = float(info.get("cpu_percent") or 0.0)
                mem_info = info.get("memory_info")
                mem_gib = (mem_info.rss / (1024**3)) if mem_info else 0.0
                if cpu < 0.5 and mem_gib < 0.15 and not (LLM_PATTERNS.search(name) or GAME_PATTERNS.search(name)):
                    continue
                try:
                    cmd = " ".join((p.cmdline() or [])[:6])
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                    cmd = ""
                hay = f"{name} {cmd}"
                tag = ""
                if LLM_PATTERNS.search(hay):
                    tag = "LLM"
                    m = LLM_PATTERNS.search(hay)
                    lbl = m.group(1) if m else name
                    key = f"LLM:{lbl.lower()}"
                    if key not in seen_tags:
                        seen_tags.add(key)
                        workloads.append(WorkloadBadge("LLM", lbl, f"{mem_gib:.1f}G RAM"))
                elif GAME_PATTERNS.search(hay) and (cpu > 5.0 or mem_gib > 0.4):
                    tag = "GAME"
                    key = f"GAME:{name.lower()}"
                    if key not in seen_tags:
                        seen_tags.add(key)
                        workloads.append(WorkloadBadge("GAME", name[:18], f"{cpu:.0f}% CPU"))

                if cpu >= 0.5 or mem_gib >= 0.15 or tag:
                    briefs.append(
                        ProcessBrief(
                            pid=int(info["pid"]),
                            name=name[:24],
                            cpu_pct=cpu,
                            mem_gib=mem_gib,
                            tag=tag,
                        )
                    )
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        briefs.sort(key=lambda b: (b.cpu_pct, b.mem_gib), reverse=True)
        self._cached_procs = briefs[:6]
        self._cached_proc_workloads = workloads[:4]
        return self._cached_procs, self._cached_proc_workloads

    def sample(self, gpus: list[GpuMetrics] | None = None) -> SystemSnapshot:
        per_core, per_split = self._sample_per_core_split()
        n_cores = len(per_core) or 1
        total_cpu = sum(per_core) / n_cores if per_core else 0.0
        tot_usr = sum(s[0] for s in per_split) / n_cores if per_split else total_cpu
        tot_sys = sum(s[1] for s in per_split) / n_cores if per_split else 0.0
        tot_iow = sum(s[2] for s in per_split) / n_cores if per_split else 0.0
        freq_cur, freq_max = _read_cpu_freq_ghz()

        try:
            if hasattr(os, "getloadavg"):
                load1, load5, load15 = os.getloadavg()
            elif hasattr(psutil, "getloadavg"):
                load1, load5, load15 = psutil.getloadavg()
            else:
                load1 = load5 = load15 = 0.0
        except OSError:
            load1 = load5 = load15 = 0.0

        if sys.platform.startswith("linux"):
            uptime_raw = _read_text("/proc/uptime").split()
            uptime_s = float(uptime_raw[0]) if uptime_raw else 0.0
        else:
            try:
                uptime_s = max(0.0, time.time() - float(psutil.boot_time()))
            except Exception:
                uptime_s = 0.0

        temps, fans, nvme_temps = _read_hwmon()
        cpu_temp: float | None = None
        ccd_temp: float | None = None
        for t in temps:
            if t.category == "cpu":
                low = t.label.lower()
                if low in ("tctl", "tdie", "package id 0") or cpu_temp is None:
                    if low in ("tctl", "tdie", "package id 0"):
                        cpu_temp = t.temp_c
                    elif cpu_temp is None:
                        cpu_temp = t.temp_c
                if "tccd" in low:
                    ccd_temp = t.temp_c

        cpu = CpuMetrics(
            model=self._cpu_model,
            util_total_pct=total_cpu,
            per_core_pct=per_core,
            freq_ghz=freq_cur,
            freq_max_ghz=freq_max,
            temp_c=cpu_temp,
            ccd_temp_c=ccd_temp,
            load_1m=load1,
            load_5m=load5,
            load_15m=load15,
            cores_physical=self._cores_physical,
            cores_logical=self._cores_logical,
            per_core_split=per_split,
            util_user_pct=tot_usr,
            util_sys_pct=tot_sys,
            util_iowait_pct=tot_iow,
        )

        mem = _read_meminfo()
        top_procs, proc_workloads = (
            self._scan_processes_and_workloads() if self._scan_processes else ([], [])
        )

        # Enrich workloads from GPU telemetry (catches high-VRAM loaded LLM even when idle!)
        workloads = list(proc_workloads)
        if gpus:
            seen_llm = any(w.kind == "LLM" for w in workloads)
            for g in gpus:
                for gp in g.processes:
                    if gp.tag == "LLM":
                        seen_llm = True
                        workloads.insert(
                            0,
                            WorkloadBadge(
                                "LLM",
                                gp.name,
                                f"{gp.vram_mib / 1024.0:.1f}G on {g.short_name}",
                            ),
                        )
                    elif gp.tag == "GAME":
                        workloads.insert(
                            0,
                            WorkloadBadge(
                                "GAME",
                                gp.name,
                                f"{g.util_gpu_pct:.0f}% on {g.short_name}",
                            ),
                        )
                # Heuristic: huge VRAM allocation (>20 GiB) when process PID is hidden/containerized
                if not seen_llm and g.vram_used_mib >= 20 * 1024:
                    state_lbl = "Inferencing" if g.util_gpu_pct >= 15 else "VRAM Loaded"
                    workloads.append(
                        WorkloadBadge(
                            "LLM",
                            state_lbl,
                            f"{g.vram_used_mib / 1024.0:.1f}G on {g.short_name}",
                        )
                    )
                    seen_llm = True

        # Deduplicate badges by (kind, label)
        dedup_badges: list[WorkloadBadge] = []
        seen_keys: set[tuple[str, str]] = set()
        for b in workloads:
            k = (b.kind, b.label.lower())
            if k not in seen_keys:
                seen_keys.add(k)
                dedup_badges.append(b)

        return SystemSnapshot(
            hostname=self._hostname,
            kernel=self._kernel,
            uptime_s=uptime_s,
            cpu=cpu,
            memory=mem,
            temps=temps,
            fans=fans,
            nvme_temps=nvme_temps,
            top_processes=top_procs,
            workloads=dedup_badges[:3],
        )
