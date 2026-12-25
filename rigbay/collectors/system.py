"""Cross-platform CPU, thermals, fans, memory, swap, and workload telemetry collector."""

from __future__ import annotations

import glob
import http.client
import json
import logging
import os
import platform
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from ..platform_os import IS_LINUX, IS_MACOS, IS_WINDOWS
from .gpu import GpuMetrics

logger = logging.getLogger(__name__)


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
class SystemSnapshot:
    hostname: str
    kernel: str
    uptime_s: float
    cpu: CpuMetrics
    memory: MemoryMetrics
    temps: list[TempReading] = field(default_factory=list)
    fans: list[FanReading] = field(default_factory=list)
    nvme_temps: dict[str, float] = field(default_factory=dict)
    top_processes: list = field(default_factory=list)
    workloads: list = field(default_factory=list)


def _read_text(path: str | Path) -> str:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _read_int_fast(path: str) -> int | None:
    try:
        with open(path, "rb") as fh:
            raw = fh.read(32).strip()
        return int(raw) if raw.isdigit() else None
    except OSError:
        return None


def _clean_cpu_name(name: str) -> str:
    s = name.strip()
    s = re.sub(r"\s+\d+-Core Processor$", "", s)
    s = re.sub(r"^AMD\s+", "", s)
    s = re.sub(r"^Intel\(R\)\s+Core\(TM\)\s+", "Core ", s)
    s = re.sub(r"\s+CPU\s+@.*$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or "CPU"


def _detect_win_cpu_model() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return _clean_cpu_name(str(val)) if val else None
    except (ImportError, OSError, ValueError, TypeError) as exc:
        logger.debug("Windows CPU model winreg read failed: %s", exc)
        return None


def _detect_macos_cpu_model() -> str | None:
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
    return None


def _detect_cpu_model() -> str:
    if IS_LINUX:
        for line in _read_text("/proc/cpuinfo").splitlines():
            if line.startswith("model name"):
                return _clean_cpu_name(line.split(":", 1)[1])
    elif IS_WINDOWS:
        win_model = _detect_win_cpu_model()
        if win_model:
            return win_model
    elif IS_MACOS:
        mac_model = _detect_macos_cpu_model()
        if mac_model:
            return mac_model
    fallback = platform.processor() or platform.machine()
    return _clean_cpu_name(fallback) if fallback else "CPU"


def _parse_meminfo_line(line: str, vals: dict[str, int]) -> None:
    parts = line.split()
    if len(parts) < 2:
        return
    try:
        vals[parts[0].rstrip(":")] = int(parts[1])
    except ValueError:
        pass


def _read_meminfo() -> MemoryMetrics:
    if not IS_LINUX:
        gib = 1.0 / (1024.0**3)
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        total = vm.total * gib
        avail = vm.available * gib
        used_app = max(0.0, total - avail)
        free_strict = getattr(vm, "free", vm.available) * gib
        cached = (getattr(vm, "cached", 0) + getattr(vm, "buffers", 0) + getattr(vm, "inactive", 0)) * gib
        return MemoryMetrics(
            total_gib=total,
            used_app_gib=used_app,
            available_gib=avail,
            free_strict_gib=free_strict,
            cached_gib=min(total, cached),
            shared_gib=getattr(vm, "shared", 0) * gib,
            swap_total_gib=sw.total * gib,
            swap_used_gib=sw.used * gib,
            swap_free_gib=sw.free * gib,
        )

    vals: dict[str, int] = {}
    for line in _read_text("/proc/meminfo").splitlines():
        _parse_meminfo_line(line, vals)

    kib_to_gib = 1.0 / (1024.0 * 1024.0)
    total = vals.get("MemTotal", 0)
    free = vals.get("MemFree", 0)
    avail = vals.get("MemAvailable", free)
    cache_only = max(0, vals.get("Buffers", 0) + vals.get("Cached", 0) + vals.get("SReclaimable", 0) - vals.get("Shmem", 0))
    swap_total = vals.get("SwapTotal", 0)
    swap_free = vals.get("SwapFree", 0)
    return MemoryMetrics(
        total_gib=total * kib_to_gib,
        used_app_gib=max(0, total - avail) * kib_to_gib,
        available_gib=avail * kib_to_gib,
        free_strict_gib=free * kib_to_gib,
        cached_gib=cache_only * kib_to_gib,
        shared_gib=vals.get("Shmem", 0) * kib_to_gib,
        swap_total_gib=swap_total * kib_to_gib,
        swap_used_gib=max(0, swap_total - swap_free) * kib_to_gib,
        swap_free_gib=swap_free * kib_to_gib,
    )


class _HwmonCache:
    """Caches static /sys/class/hwmon discovery & labels to keep 1s polling Conky-light."""

    def __init__(self) -> None:
        self._last_discover_ts: float = 0.0
        self._last_slow_ts: float = 0.0
        self._fast_temps: list[tuple[str, str, str, str, str, bool]] = []
        self._slow_temps: list[tuple[str, str, str, str, str, bool]] = []
        self._fans: list[tuple[str, str, str]] = []
        self._cached_slow_temps: list[TempReading] = []
        self._cached_nvme_temps: dict[str, float] = {}
        self._cached_fans: list[FanReading] = []

    def _discover_temps(
        self,
        hdir: str,
        name: str,
        dev_base: str,
        fast_t: list[tuple[str, str, str, str, str, bool]],
        slow_t: list[tuple[str, str, str, str, str, bool]],
    ) -> None:
        low_name = name.lower()
        for tf in sorted(glob.glob(f"{hdir}/temp*_input")):
            num = os.path.basename(tf).replace("temp", "").replace("_input", "")
            lbl = _read_text(f"{hdir}/temp{num}_label") or f"temp{num}"
            if low_name in ("k10temp", "coretemp", "zenpower", "cpu_thermal"):
                fast_t.append((tf, name, lbl, "cpu", "", False))
            elif low_name == "nvme":
                is_comp = lbl.lower() == "composite"
                if is_comp or num == "1":
                    slow_t.append((tf, dev_base or name, dev_base.upper() if dev_base else "NVMe", "nvme", dev_base, is_comp))
            elif low_name.startswith(("r8169", "iwlwifi", "ath", "igc", "e1000")):
                slow_t.append((tf, name, "NIC", "nic", "", False))
            else:
                src = name.split("_")[0]
                slow_t.append((tf, src, f"{src} {lbl}", "board", "", False))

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
            self._discover_temps(hdir, name, dev_base, fast_t, slow_t)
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
        return val_c if 1.0 < val_c < 120.0 else None

    def _sample_slow(self, now: float) -> None:
        slow_res: list[TempReading] = []
        nvme_best: dict[str, tuple[str, str, float, bool]] = {}
        for path, src, lbl, cat, dev_key, is_comp in self._slow_temps:
            val_c = self._read_temp_val(path)
            if val_c is None:
                continue
            if cat == "nvme":
                prev = nvme_best.get(dev_key)
                if prev is None or (is_comp and not prev[3]):
                    nvme_best[dev_key] = (src, lbl, val_c, is_comp)
            else:
                slow_res.append(TempReading(source=src, label=lbl, temp_c=val_c, category=cat, device_key=dev_key))

        nvme_res: dict[str, float] = {}
        for dev_key, (src, lbl, val_c, _is_comp) in nvme_best.items():
            nvme_res[dev_key] = val_c
            slow_res.append(TempReading(source=src, label=lbl, temp_c=val_c, category="nvme", device_key=dev_key))

        fan_res: list[FanReading] = []
        for path, src, lbl in self._fans:
            try:
                rpm = int(_read_text(path))
            except ValueError:
                continue
            if 100 <= rpm <= 15000:
                fan_res.append(FanReading(source=src, label=lbl, rpm=rpm))

        self._cached_slow_temps = slow_res
        self._cached_nvme_temps = nvme_res
        self._cached_fans = fan_res
        self._last_slow_ts = now

    def sample(self) -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
        now = time.monotonic()
        if not self._last_discover_ts or (now - self._last_discover_ts) >= 60.0:
            self._discover()
        temps = [
            TempReading(source=src, label=lbl, temp_c=val_c, category=cat, device_key=dev_key)
            for path, src, lbl, cat, dev_key, _ in self._fast_temps
            if (val_c := self._read_temp_val(path)) is not None
        ]
        if not self._last_slow_ts or (now - self._last_slow_ts) >= 2.5:
            self._sample_slow(now)
        temps.extend(self._cached_slow_temps)
        return temps, list(self._cached_fans), dict(self._cached_nvme_temps)


def _lhm_parse_num(raw: str) -> float | None:
    m = re.search(r"(-?\d+(?:[.,]\d+)?)", str(raw or ""))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _lhm_record_temp(
    text: str,
    temp_c: float,
    cur_hw: str,
    cur_kind: str,
    temps: list[TempReading],
    nvme_temps: dict[str, float],
) -> None:
    if not (1.0 < temp_c < 120.0):
        return
    if cur_kind == "cpu":
        lbl = "Tctl" if any(k in text.lower() for k in ("package", "tctl", "tdie")) else text
        temps.append(TempReading(source="lhm", label=lbl, temp_c=temp_c, category="cpu"))
    elif cur_kind == "nvme":
        dev_key = re.sub(r"[^a-z0-9]+", "", cur_hw.lower())[:32] or "nvme"
        if dev_key not in nvme_temps:
            nvme_temps[dev_key] = temp_c
            temps.append(
                TempReading(
                    source=cur_hw[:14] or "NVMe",
                    label=cur_hw[:18] or "NVMe",
                    temp_c=temp_c,
                    category="nvme",
                    device_key=dev_key,
                )
            )
    elif cur_kind == "board":
        temps.append(TempReading(source="board", label=text[:18], temp_c=temp_c, category="board"))


def _lhm_record_leaf(
    text: str,
    val_s: str,
    cur_hw: str,
    cur_kind: str,
    cur_grp: str,
    temps: list[TempReading],
    fans: list[FanReading],
    nvme_temps: dict[str, float],
) -> None:
    num = _lhm_parse_num(val_s)
    if num is None:
        return
    low_val = val_s.lower()
    if cur_grp == "temperatures" and ("°c" in low_val or "°f" in low_val):
        temp_c = (num - 32.0) * 5.0 / 9.0 if "°f" in low_val else num
        _lhm_record_temp(text, temp_c, cur_hw, cur_kind, temps, nvme_temps)
        return
    if cur_grp == "fans" and "rpm" in low_val:
        rpm = int(round(num))
        if 100 <= rpm <= 15000:
            fans.append(FanReading(source="lhm", label=text[:18], rpm=rpm))


def _lhm_node_context(img: str, text: str, hw_name: str, hw_kind: str, group_name: str) -> tuple[str, str, str]:
    if "cpu.png" in img:
        hw_name, hw_kind = text, "cpu"
    elif "mainboard.png" in img or "chip.png" in img:
        hw_name, hw_kind = text, "board"
    elif "hdd.png" in img:
        hw_name, hw_kind = text, "nvme"
    elif "nvidia.png" in img or "ati.png" in img or "intel.png" in img:
        hw_name, hw_kind = text, "gpu"
    if text.lower() in ("temperatures", "fans"):
        group_name = text.lower()
    return hw_name, hw_kind, group_name


def _walk_lhm_node(
    node: dict,
    hw_name: str,
    hw_kind: str,
    group_name: str,
    temps: list[TempReading],
    fans: list[FanReading],
    nvme_temps: dict[str, float],
) -> None:
    text = str(node.get("Text") or "").strip()
    img = str(node.get("ImageURL") or "").lower()
    val_s = str(node.get("Value") or "").strip()
    children = node.get("Children") or []

    hw_name, hw_kind, group_name = _lhm_node_context(img, text, hw_name, hw_kind, group_name)
    if not children and val_s and hw_kind != "gpu":
        _lhm_record_leaf(text, val_s, hw_name, hw_kind, group_name, temps, fans, nvme_temps)
    for ch in children:
        if isinstance(ch, dict):
            _walk_lhm_node(ch, hw_name, hw_kind, group_name, temps, fans, nvme_temps)


def parse_librehardwaremonitor_json(
    data: dict,
) -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
    """Parse optional LibreHardwareMonitor HTTP JSON (http://127.0.0.1:8085/data.json) on Windows."""
    temps: list[TempReading] = []
    fans: list[FanReading] = []
    nvme_temps: dict[str, float] = {}
    if isinstance(data, dict):
        _walk_lhm_node(data, "", "", "", temps, fans, nvme_temps)
    return temps, fans, nvme_temps


class _LhmNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _WinLhmReader:
    """Zero-admin optional LibreHardwareMonitor web-server sensor reader on a background thread (never blocks UI)."""

    _BACKOFF_STEPS = (2.0, 5.0, 15.0, 30.0)

    def __init__(self, url: str = "http://127.0.0.1:8085/data.json") -> None:
        self._url = url
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._wake_ev = threading.Event()
        self._ready_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._poll_interval: float = 2.0
        self._fail_count: int = 0
        self._cached: tuple[list[TempReading], list[FanReading], dict[str, float]] = ([], [], {})
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _LhmNoRedirect())

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._wake_ev.clear()
            self._ready_ev.clear()
            self._thread = threading.Thread(target=self._loop, name="rigbay-lhm-probe", daemon=True)
            self._thread.start()

    def wait_initial(self, timeout_s: float = 0.35) -> None:
        """Start if needed and wait briefly for initial localhost LHM probe during startup."""
        self.start()
        self._ready_ev.wait(timeout=max(0.0, float(timeout_s)))

    def stop(self) -> None:
        with self._lock:
            self._stop_ev.set()
            self._wake_ev.set()
            self._ready_ev.set()
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=0.4)

    def set_poll_interval(self, interval_s: float) -> None:
        with self._lock:
            self._poll_interval = max(2.0, float(interval_s))
        self._wake_ev.set()

    def _read_lhm_json(self) -> dict:
        req = urllib.request.Request(self._url, headers={"Accept": "application/json"})
        with self._opener.open(req, timeout=0.25) as resp:
            raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
        return json.loads(raw)

    def _record_lhm_failure(self) -> float:
        with self._lock:
            self._fail_count += 1
            if self._fail_count >= 3:
                self._cached = ([], [], {})
            idx = min(self._fail_count - 1, len(self._BACKOFF_STEPS) - 1)
            return self._BACKOFF_STEPS[idx]

    def _fetch_lhm_once(self) -> float:
        try:
            parsed = parse_librehardwaremonitor_json(self._read_lhm_json())
            with self._lock:
                self._cached = parsed
                self._fail_count = 0
                return self._poll_interval
        except (urllib.error.URLError, http.client.HTTPException, OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.debug("LHM sensor fetch failed: %s", exc)
            return self._record_lhm_failure()

    def _loop(self) -> None:
        while not self._stop_ev.is_set():
            wait_s = self._fetch_lhm_once()
            self._ready_ev.set()
            self._wake_ev.wait(wait_s)
            if not self._stop_ev.is_set():
                self._wake_ev.clear()

    def sample(self) -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
        self.start()
        with self._lock:
            return self._cached


def wait_initial_hwmon(timeout_s: float = 0.35) -> None:
    """Wait briefly for optional Windows LHM background probe during one-time hardware discovery."""
    if IS_WINDOWS:
        _WIN_LHM_READER.wait_initial(timeout_s)


def set_hwmon_poll_interval(interval_s: float) -> None:
    """Adjust optional background sensor polling cadence (used for hidden-state throttling)."""
    if IS_WINDOWS:
        _WIN_LHM_READER.set_poll_interval(interval_s)


def stop_hwmon_readers() -> None:
    """Stop optional background sensor readers cleanly on shutdown."""
    _WIN_LHM_READER.stop()


_HWMON_CACHE = _HwmonCache()
_WIN_LHM_READER = _WinLhmReader()
_CPUFREQ_CUR_PATHS: list[str] | None = None
_CPUFREQ_MAX_GHZ: float | None = None


def _psutil_chip_temps(chip: str, entries: list) -> list[TempReading]:
    out: list[TempReading] = []
    for ent in entries:
        tc = float(getattr(ent, "current", 0.0) or 0.0)
        if not (1.0 < tc < 120.0):
            continue
        lbl = getattr(ent, "label", "") or chip
        cat = "cpu" if any(k in f"{chip} {lbl}".lower() for k in ("cpu", "core", "package", "tdie")) else "board"
        out.append(TempReading(source=chip[:12], label=lbl[:18], temp_c=tc, category=cat))
    return out


def _read_psutil_temps() -> list[TempReading]:
    temps: list[TempReading] = []
    if not hasattr(psutil, "sensors_temperatures"):
        return temps
    try:
        raw = psutil.sensors_temperatures() or {}
        for chip, entries in raw.items():
            temps.extend(_psutil_chip_temps(chip, entries))
    except (psutil.Error, OSError, ValueError, TypeError) as exc:
        logger.debug("psutil.sensors_temperatures failed: %s", exc)
    return temps


def _read_hwmon() -> tuple[list[TempReading], list[FanReading], dict[str, float]]:
    """Direct cached sysfs /sys/class/hwmon on Linux; optional LHM on Windows; psutil fallback on macOS."""
    if IS_LINUX:
        return _HWMON_CACHE.sample()
    if IS_WINDOWS:
        return _WIN_LHM_READER.sample()
    return _read_psutil_temps(), [], {}


def _sample_even_subset(paths: list[str], limit: int = 16) -> list[str]:
    if len(paths) <= limit:
        return paths
    step = len(paths) / limit
    return [paths[int(i * step)] for i in range(limit)]


def _read_cpu_freq_ghz() -> tuple[float, float]:
    global _CPUFREQ_CUR_PATHS, _CPUFREQ_MAX_GHZ
    if _CPUFREQ_CUR_PATHS is None:
        all_paths = sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"))
        _CPUFREQ_CUR_PATHS = _sample_even_subset(all_paths, limit=16)
        max_vals = [
            val / 1_000_000.0
            for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq")
            if (val := _read_int_fast(path)) is not None
        ]
        _CPUFREQ_MAX_GHZ = max(max_vals) if max_vals else 0.0

    cur_vals = [val / 1_000_000.0 for path in _CPUFREQ_CUR_PATHS if (val := _read_int_fast(path)) is not None]
    if cur_vals:
        return (sum(cur_vals) / len(cur_vals), _CPUFREQ_MAX_GHZ or max(cur_vals))
    if hasattr(psutil, "cpu_freq"):
        try:
            freq = psutil.cpu_freq()
            if freq:
                return (freq.current / 1000.0, (freq.max or freq.current) / 1000.0)
        except (psutil.Error, OSError, ValueError, TypeError) as exc:
            logger.debug("psutil.cpu_freq failed: %s", exc)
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
        vals = [int(x) for x in parts[1:11] if x.isdigit()]
        if len(vals) < 5:
            continue
        usr_tot = vals[0] + vals[1]
        sys_tot = vals[2] + (vals[5] if len(vals) > 5 else 0) + (vals[6] if len(vals) > 6 else 0) + (vals[7] if len(vals) > 7 else 0)
        iowait = vals[4]
        total = usr_tot + sys_tot + iowait + vals[3]
        rows.append((int(tag[3:]), (usr_tot, sys_tot, iowait, vals[3], total)))
    rows.sort(key=lambda r: r[0])
    return [r[1] for r in rows]


def _read_proc_stat_cores() -> list[tuple[int, int, int, int, int]]:
    return parse_proc_stat_cores(_read_text("/proc/stat"))


def _read_loadavg() -> tuple[float, float, float]:
    try:
        if hasattr(os, "getloadavg"):
            return os.getloadavg()
        if hasattr(psutil, "getloadavg"):
            return psutil.getloadavg()
    except OSError:
        pass
    return (0.0, 0.0, 0.0)


def _read_uptime_s() -> float:
    if IS_LINUX:
        uptime_raw = _read_text("/proc/uptime").split()
        return float(uptime_raw[0]) if uptime_raw else 0.0
    try:
        return max(0.0, time.time() - float(psutil.boot_time()))
    except (psutil.Error, OSError, ValueError, TypeError) as exc:
        logger.debug("psutil.boot_time failed: %s", exc)
        return 0.0


def _extract_cpu_temps(temps: list[TempReading]) -> tuple[float | None, float | None]:
    cpu_temp: float | None = None
    ccd_temp: float | None = None
    for t in temps:
        if t.category != "cpu":
            continue
        low = t.label.lower()
        if low in ("tctl", "tdie", "package id 0") or cpu_temp is None:
            cpu_temp = t.temp_c
        if "tccd" in low:
            ccd_temp = t.temp_c
    return cpu_temp, ccd_temp


class SystemCollector:
    """Fast, low-CPU collector for CPU, memory, hwmon thermals, fans, and workloads."""

    def __init__(self, scan_processes: bool = False) -> None:
        self._hostname = socket.gethostname()
        if IS_LINUX and hasattr(os, "uname"):
            self._kernel = os.uname().release.split("+")[0]
        elif IS_WINDOWS:
            self._kernel = f"Win{platform.release()}"
        elif IS_MACOS:
            mac_v = platform.mac_ver()[0]
            self._kernel = f"macOS {mac_v}" if mac_v else f"Darwin {platform.release()}"
        else:
            self._kernel = platform.release().split("+")[0]
        self._cpu_model = _detect_cpu_model()
        self._cores_physical = psutil.cpu_count(logical=False) or os.cpu_count() or 1
        self._cores_logical = psutil.cpu_count(logical=True) or os.cpu_count() or 1
        self._scan_processes = bool(scan_processes)
        self._prev_core_stat = _read_proc_stat_cores() if IS_LINUX else []
        if not IS_LINUX:
            try:
                psutil.cpu_times_percent(interval=None, percpu=True)
            except (psutil.Error, OSError) as exc:
                logger.debug("Initial cpu_times_percent failed: %s", exc)
        psutil.cpu_percent(interval=None, percpu=True)

    def _sample_linux_core_split(self) -> tuple[list[float], list[tuple[float, float, float]]] | None:
        cur = _read_proc_stat_cores()
        if not cur or len(cur) != len(self._prev_core_stat):
            if cur:
                self._prev_core_stat = cur
            return None
        totals: list[float] = []
        splits: list[tuple[float, float, float]] = []
        for (pu, ps, piw, _pidle, pt), (cu, cs, ciw, _cidle, ct) in zip(self._prev_core_stat, cur, strict=True):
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

    @staticmethod
    def _sample_psutil_core_split() -> tuple[list[float], list[tuple[float, float, float]]] | None:
        try:
            ctp = psutil.cpu_times_percent(interval=None, percpu=True)
        except (psutil.Error, OSError, ValueError, TypeError) as exc:
            logger.debug("psutil.cpu_times_percent failed: %s", exc)
            return None
        if not ctp:
            return None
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

    def _sample_per_core_split(self) -> tuple[list[float], list[tuple[float, float, float]]]:
        res = self._sample_linux_core_split() if IS_LINUX else self._sample_psutil_core_split()
        if res is not None:
            return res
        per_core = [float(x) for x in psutil.cpu_percent(interval=None, percpu=True)]
        return per_core, [(v, 0.0, 0.0) for v in per_core]

    def sample(self, gpus: list[GpuMetrics] | None = None) -> SystemSnapshot:
        per_core, per_split = self._sample_per_core_split()
        n_cores = len(per_core) or 1
        total_cpu = sum(per_core) / n_cores if per_core else 0.0
        freq_cur, freq_max = _read_cpu_freq_ghz()
        load1, load5, load15 = _read_loadavg()
        temps, fans, nvme_temps = _read_hwmon()
        cpu_temp, ccd_temp = _extract_cpu_temps(temps)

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
            util_user_pct=(sum(s[0] for s in per_split) / n_cores) if per_split else total_cpu,
            util_sys_pct=(sum(s[1] for s in per_split) / n_cores) if per_split else 0.0,
            util_iowait_pct=(sum(s[2] for s in per_split) / n_cores) if per_split else 0.0,
        )
        return SystemSnapshot(
            hostname=self._hostname,
            kernel=self._kernel,
            uptime_s=_read_uptime_s(),
            cpu=cpu,
            memory=_read_meminfo(),
            temps=temps,
            fans=fans,
            nvme_temps=nvme_temps,
        )
