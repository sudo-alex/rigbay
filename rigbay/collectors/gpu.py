"""Cross-platform GPU collector: NVML ctypes (Linux/Windows), AMD sysfs (Linux), winreg (Windows), IOAccelerator (macOS)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import glob
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

from ..platform_os import NO_WINDOW_FLAGS
from .proc_classify import (
    DCC_PATTERNS,
    GAME_PATTERNS,
    LLM_PATTERNS,
    ProcessTargets,
    classify_pid,
    classify_process_tag,
    extract_process_targets,
    is_known_interpreter,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DCC_PATTERNS",
    "GAME_PATTERNS",
    "GpuCollector",
    "GpuMetrics",
    "GpuProcess",
    "LLM_PATTERNS",
    "ProcessTargets",
    "classify_process_tag",
    "extract_process_targets",
    "is_known_interpreter",
    "parse_macos_ioreg_gpu",
    "shorten_gpu_name",
]


@dataclass
class GpuProcess:
    pid: int
    name: str
    vram_mib: float
    kind: str = "compute"  # "compute" | "graphics"
    tag: str = ""  # "LLM" | "DCC" | "GAME" | ""


@dataclass
class GpuMetrics:
    index: int
    name: str
    short_name: str
    temp_c: float | None = None
    util_gpu_pct: float = 0.0
    util_mem_pct: float = 0.0
    vram_used_mib: float = 0.0
    vram_total_mib: float = 0.0
    vram_free_mib: float = 0.0
    power_w: float | None = None
    power_limit_w: float | None = None
    fan_pct: int | None = None
    clock_graphics_mhz: int | None = None
    clock_mem_mhz: int | None = None
    pstate: str = ""
    processes: list[GpuProcess] = field(default_factory=list)

    @property
    def vram_pct(self) -> float:
        if self.vram_total_mib <= 0:
            return 0.0
        return (self.vram_used_mib / self.vram_total_mib) * 100.0


def shorten_gpu_name(name: str) -> str:
    s = name.strip()
    s = re.sub(r"^NVIDIA\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^GeForce\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+Max-Q\s+Workstation\s+Edition$", " Max-Q", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+Workstation\s+Edition$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+Laptop\s+GPU$", " Mobile", s, flags=re.IGNORECASE)
    return s


def _classify_process(pid: int) -> tuple[str, str]:
    """Read process name and cmdline cleanly, preserving gpu.sys.platform test seam."""
    return classify_pid(pid, is_linux=sys.platform.startswith("linux"))


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [
        ("gpu", ctypes.c_uint),
        ("memory", ctypes.c_uint),
    ]


class _NvmlProcessInfoV2(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
        ("gpuInstanceId", ctypes.c_uint),
        ("computeInstanceId", ctypes.c_uint),
    ]


class _NvmlProcessInfoV1(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
    ]


def _parse_ioreg_gpu_block(blk: str, idx: int) -> GpuMetrics | None:
    if "PerformanceStatistics" not in blk and "model" not in blk:
        return None
    m_model = re.search(r'"model"\s*=\s*"([^"]+)"', blk) or re.search(r'"IOClass"\s*=\s*"([^"]+)"', blk)
    if not m_model:
        return None
    name = m_model.group(1).strip()
    if not name:
        return None
    m_util = re.search(r'"Device Utilization %"\s*=\s*(\d+)', blk)
    util_gpu = float(m_util.group(1)) if m_util else 0.0
    m_used = re.search(r'"In use system memory"\s*=\s*(\d+)', blk) or re.search(r'"vramUsedBytes"\s*=\s*(\d+)', blk)
    vram_used_mib = (int(m_used.group(1)) / (1024.0 * 1024.0)) if m_used else 0.0

    vram_tot_mib = 0.0
    m_tot = re.search(r'"Alloc system memory"\s*=\s*(\d+)', blk)
    if m_tot:
        vram_tot_mib = int(m_tot.group(1)) / (1024.0 * 1024.0)
    else:
        m_vram = re.search(r'"VRAM,totalMB"\s*=\s*(\d+)', blk)
        if m_vram:
            vram_tot_mib = float(m_vram.group(1))
    if vram_tot_mib < vram_used_mib:
        vram_tot_mib = max(vram_used_mib, 1024.0)

    short = shorten_gpu_name(re.sub(r"^Apple\s+", "Apple ", name))[:24]
    return GpuMetrics(
        index=idx,
        name=name,
        short_name=short,
        util_gpu_pct=min(100.0, max(0.0, util_gpu)),
        vram_used_mib=vram_used_mib,
        vram_total_mib=vram_tot_mib,
        vram_free_mib=max(0.0, vram_tot_mib - vram_used_mib),
    )


def parse_macos_ioreg_gpu(text: str, start_index: int = 0) -> list[GpuMetrics]:
    """Parse `ioreg -r -d 1 -w 0 -c IOAccelerator` output for Apple Silicon / Metal GPUs."""
    out: list[GpuMetrics] = []
    idx = start_index
    for blk in re.split(r"(?=^\+-o\s+)", text, flags=re.MULTILINE):
        gpu = _parse_ioreg_gpu_block(blk, idx)
        if gpu is not None:
            out.append(gpu)
            idx += 1
    return out


def _read_sys_str(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_amd_hwmon(dev: Path) -> tuple[float | None, float | None, float | None, int | None]:
    temp_c: float | None = None
    power_w: float | None = None
    power_lim_w: float | None = None
    fan_pct: int | None = None
    for hw in sorted(glob.glob(str(dev / "hwmon" / "hwmon*"))):
        hwp = Path(hw)
        t_raw = _read_sys_str(hwp / "temp1_input")
        if t_raw.lstrip("-").isdigit() and 1.0 < (tc := int(t_raw) / 1000.0) < 120.0:
            temp_c = tc
        p_avg = _read_sys_str(hwp / "power1_average")
        p_raw = p_avg if (p_avg.isdigit() and int(p_avg) > 0) else _read_sys_str(hwp / "power1_input")
        if p_raw.isdigit():
            power_w = int(p_raw) / 1_000_000.0
        pl_raw = _read_sys_str(hwp / "power1_cap")
        if pl_raw.isdigit() and int(pl_raw) > 0:
            power_lim_w = int(pl_raw) / 1_000_000.0
        pwm_raw = _read_sys_str(hwp / "pwm1")
        pwm_max = _read_sys_str(hwp / "pwm1_max") or "255"
        if pwm_raw.isdigit() and pwm_max.isdigit() and int(pwm_max) > 0:
            fan_pct = int(round((int(pwm_raw) / int(pwm_max)) * 100.0))
        break
    return temp_c, power_w, power_lim_w, fan_pct


def _read_amd_sclk(dev: Path) -> int | None:
    for ln in _read_sys_str(dev / "pp_dpm_sclk").splitlines():
        if "*" not in ln:
            continue
        m = re.search(r"(\d+)\s*Mhz", ln, re.I)
        if m:
            return int(m.group(1))
    return None


def _read_amd_card(card_dir: str, idx: int, skip_tiny_igpu: bool) -> GpuMetrics | None:
    base = os.path.basename(card_dir)
    if "-" in base:
        return None
    dev = Path(card_dir) / "device"
    if _read_sys_str(dev / "vendor").lower() != "0x1002":
        return None
    vram_tot_s = _read_sys_str(dev / "mem_info_vram_total")
    if not vram_tot_s.isdigit():
        return None
    vram_tot_mib = int(vram_tot_s) / (1024.0 * 1024.0)
    if skip_tiny_igpu and vram_tot_mib < 1536.0:
        return None

    vram_used_s = _read_sys_str(dev / "mem_info_vram_used")
    vram_used_mib = (int(vram_used_s) / (1024.0 * 1024.0)) if vram_used_s.isdigit() else 0.0
    busy_s = _read_sys_str(dev / "gpu_busy_percent")
    mem_busy_s = _read_sys_str(dev / "mem_busy_percent")
    temp_c, power_w, power_lim_w, fan_pct = _read_amd_hwmon(dev)
    prod = _read_sys_str(dev / "product_name") or f"AMD Radeon ({base})"

    return GpuMetrics(
        index=idx,
        name=prod,
        short_name=re.sub(r"^AMD\s+", "", prod, flags=re.I)[:24],
        temp_c=temp_c,
        util_gpu_pct=float(busy_s) if busy_s.isdigit() else 0.0,
        util_mem_pct=float(mem_busy_s) if mem_busy_s.isdigit() else 0.0,
        vram_used_mib=vram_used_mib,
        vram_total_mib=vram_tot_mib,
        vram_free_mib=max(0.0, vram_tot_mib - vram_used_mib),
        power_w=power_w,
        power_limit_w=power_lim_w,
        fan_pct=fan_pct,
        clock_graphics_mhz=_read_amd_sclk(dev),
    )


def _is_pci_driver_disabled(winreg, ikey) -> bool:
    try:
        cfg_flags, _ = winreg.QueryValueEx(ikey, "ConfigFlags")
        return isinstance(cfg_flags, int) and bool(cfg_flags & 0x1)
    except OSError:
        return False


def _read_pci_inst_driver(winreg, dev_key, inst_name: str, class_prefix: str) -> str | None:
    try:
        with winreg.OpenKey(dev_key, inst_name) as ikey:
            drv_s = str(winreg.QueryValueEx(ikey, "Driver")[0]).strip().lower()
            if not drv_s.startswith(class_prefix) or _is_pci_driver_disabled(winreg, ikey):
                return None
            return drv_s
    except OSError:
        return None


def _enum_key_names(winreg, key) -> list[str]:
    names: list[str] = []
    for i in range(winreg.QueryInfoKey(key)[0]):
        try:
            names.append(winreg.EnumKey(key, i))
        except OSError:
            continue
    return names


def _read_pci_dev_drivers(winreg, pci_root, dev_name: str, class_prefix: str) -> list[str]:
    try:
        with winreg.OpenKey(pci_root, dev_name) as dev_key:
            inst_names = _enum_key_names(winreg, dev_key)
            return [
                drv_s
                for inst_name in inst_names
                if (drv_s := _read_pci_inst_driver(winreg, dev_key, inst_name, class_prefix))
            ]
    except OSError:
        return []


def _read_winreg_gpu_entry(winreg, sub) -> tuple[str, float] | None:
    try:
        name = str(winreg.QueryValueEx(sub, "DriverDesc")[0]).strip()
    except OSError:
        return None
    if not name or "microsoft basic" in name.lower():
        return None
    try:
        match_id = str(winreg.QueryValueEx(sub, "MatchingDeviceId")[0]).strip()
        drv_ver = str(winreg.QueryValueEx(sub, "DriverVersion")[0]).strip()
        if not match_id or not drv_ver:
            return None
    except OSError:
        return None
    vram_bytes = 0
    for vkey in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
        try:
            raw_v, _ = winreg.QueryValueEx(sub, vkey)
            if isinstance(raw_v, int) and raw_v > 0:
                vram_bytes = raw_v
                break
            if isinstance(raw_v, bytes) and len(raw_v) >= 4:
                vram_bytes = int.from_bytes(raw_v[:8], "little", signed=False)
                break
        except OSError:
            continue
    return name, vram_bytes / (1024.0 * 1024.0)


def _smi_float(tok: str) -> float | None:
    s = tok.strip()
    if not s or s in ("[N/A]", "N/A", "[Not Supported]"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


class GpuCollector:
    """Polls GPUs via direct NVML ctypes (Linux/Windows), AMD sysfs (Linux), winreg (Windows), or IOKit (macOS)."""

    NVML_SUCCESS = 0
    NVML_ERROR_INSUFFICIENT_SIZE = 7
    NVML_TEMPERATURE_GPU = 0
    NVML_CLOCK_GRAPHICS = 0
    NVML_CLOCK_MEM = 2
    NVML_VALUE_NOT_AVAILABLE = (1 << 64) - 1

    def __init__(self) -> None:
        self._nvml: ctypes.CDLL | None = None
        self._handles: list[tuple[int, ctypes.c_void_p, str, str]] = []
        self._use_smi_fallback = False
        self._win_reg_cache: list[tuple[str, float]] | None = None
        self._bg_lock = threading.Lock()
        self._bg_stop = threading.Event()
        self._bg_ready = threading.Event()
        self._bg_thread: threading.Thread | None = None
        self._bg_gpus: list[GpuMetrics] = []
        self._bg_interval: float = 2.0
        self._fn_pwr_lim = None
        self._fn_comp_procs: tuple | None = None
        self._fn_gfx_procs: tuple | None = None
        self._fan_cache: dict[int, tuple[int | None, float]] = {}
        self._plim_cache: dict[int, tuple[float | None, float]] = {}
        self._amd_cards_ts: float = 0.0
        self._amd_cards: list[str] = []
        self._init_nvml()
        if sys.platform == "darwin":
            self._start_bg_sampler("macos")
        elif self._use_smi_fallback:
            if shutil.which("nvidia-smi"):
                self._start_bg_sampler("smi")
            else:
                self._use_smi_fallback = False

    def _start_bg_sampler(self, mode: str) -> None:
        if self._bg_thread is not None and self._bg_thread.is_alive():
            return
        self._bg_stop.clear()
        self._bg_ready.clear()
        self._bg_thread = threading.Thread(target=self._bg_loop, args=(mode,), name=f"rigbay-gpu-{mode}", daemon=True)
        self._bg_thread.start()

    def wait_initial(self, timeout_s: float = 0.6) -> None:
        """Wait briefly for initial background GPU probe (macOS ioreg / nvidia-smi) during startup."""
        if self._bg_thread is not None and self._bg_thread.is_alive():
            self._bg_ready.wait(timeout=max(0.0, float(timeout_s)))

    def set_bg_interval(self, interval_s: float) -> None:
        self._bg_interval = max(1.0, float(interval_s))

    def _bg_loop(self, mode: str) -> None:
        backoff = 5.0
        while not self._bg_stop.is_set():
            try:
                res = self._sample_macos_ioreg_once() if mode == "macos" else self._sample_nvidia_smi()
            except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
                logger.debug("Background GPU sampler (%s) failed: %s", mode, exc)
                res = None
            if res is not None:
                with self._bg_lock:
                    self._bg_gpus = res
                backoff = 5.0
                wait_s = self._bg_interval
            else:
                wait_s = min(60.0, backoff)
                backoff = min(60.0, backoff * 2.0)
            self._bg_ready.set()
            self._bg_stop.wait(wait_s)

    @staticmethod
    def _nvml_candidate_libs() -> tuple[list[str], object]:
        if sys.platform == "win32":
            sysroot = os.environ.get("SystemRoot", r"C:\Windows")
            progfiles = os.environ.get("ProgramFiles", r"C:\Program Files")
            cands = [
                "nvml.dll",
                os.path.join(sysroot, "System32", "nvml.dll"),
                os.path.join(progfiles, "NVIDIA Corporation", "NVSMI", "nvml.dll"),
            ]
            return cands, getattr(ctypes, "WinDLL", ctypes.CDLL)
        return ["libnvidia-ml.so.1", "libnvidia-ml.so"], ctypes.CDLL

    @staticmethod
    def _bind_proc_fn(lib: ctypes.CDLL, candidates: tuple[tuple[str, type], ...]) -> tuple | None:
        for fn_name, cls in candidates:
            fn = getattr(lib, fn_name, None)
            if fn is not None:
                fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(cls)]
                fn.restype = ctypes.c_int
                return (fn, cls)
        return None

    def _collect_nvml_handles(self, lib: ctypes.CDLL, count: int) -> list[tuple[int, ctypes.c_void_p, str, str]]:
        get_handle = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(lib, "nvmlDeviceGetHandleByIndex")
        get_handle.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
        get_handle.restype = ctypes.c_int
        get_name = getattr(lib, "nvmlDeviceGetName", None)
        if get_name is not None:
            get_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint]
            get_name.restype = ctypes.c_int
        handles = []
        for idx in range(count):
            h = ctypes.c_void_p()
            if get_handle(idx, ctypes.byref(h)) == self.NVML_SUCCESS:
                buf = ctypes.create_string_buffer(128)
                lib.nvmlDeviceGetName(h, buf, 128)
                full_name = buf.value.decode("utf-8", errors="replace").strip()
                handles.append((idx, h, full_name, shorten_gpu_name(full_name)))
        return handles

    @staticmethod
    def _safe_nvml_shutdown(shutdown_fn) -> None:
        if shutdown_fn is None:
            return
        try:
            shutdown_fn()
        except (OSError, AttributeError, ctypes.ArgumentError) as shut_exc:
            logger.debug("NVML cleanup shutdown failed: %s", shut_exc)

    def _bind_nvml_lib(self, lib: ctypes.CDLL) -> bool:
        init_fn = getattr(lib, "nvmlInit_v2", None) or getattr(lib, "nvmlInit")
        init_fn.argtypes = []
        init_fn.restype = ctypes.c_int
        if init_fn() != self.NVML_SUCCESS:
            return False

        shutdown_fn = getattr(lib, "nvmlShutdown", None)
        if shutdown_fn is not None:
            shutdown_fn.argtypes = []
            shutdown_fn.restype = ctypes.c_int

        try:
            count = ctypes.c_uint(0)
            get_count = getattr(lib, "nvmlDeviceGetCount_v2", None) or getattr(lib, "nvmlDeviceGetCount")
            get_count.argtypes = [ctypes.POINTER(ctypes.c_uint)]
            get_count.restype = ctypes.c_int
            if get_count(ctypes.byref(count)) != self.NVML_SUCCESS:
                self._safe_nvml_shutdown(shutdown_fn)
                return False

            self._handles = self._collect_nvml_handles(lib, count.value)
            self._configure_nvml_signatures(lib)
            self._nvml = lib
            self._fn_pwr_lim = getattr(lib, "nvmlDeviceGetEnforcedPowerLimit", None) or getattr(
                lib, "nvmlDeviceGetPowerManagementLimit", None
            )
            if self._fn_pwr_lim is not None:
                self._fn_pwr_lim.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
                self._fn_pwr_lim.restype = ctypes.c_int
            self._fn_comp_procs = self._bind_proc_fn(
                lib,
                (
                    ("nvmlDeviceGetComputeRunningProcesses_v3", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetComputeRunningProcesses_v2", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetComputeRunningProcesses", _NvmlProcessInfoV1),
                ),
            )
            self._fn_gfx_procs = self._bind_proc_fn(
                lib,
                (
                    ("nvmlDeviceGetGraphicsRunningProcesses_v3", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetGraphicsRunningProcesses_v2", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetGraphicsRunningProcesses", _NvmlProcessInfoV1),
                ),
            )
            return True
        except (OSError, AttributeError, ValueError, TypeError, ctypes.ArgumentError) as exc:
            logger.debug("NVML binding failed: %s", exc)
            self._safe_nvml_shutdown(shutdown_fn)
            return False

    def _init_nvml(self) -> None:
        if sys.platform == "darwin":
            return
        candidates, loader = self._nvml_candidate_libs()
        for libname in candidates:
            try:
                lib = loader(libname)  # type: ignore[operator]
            except OSError:
                continue
            try:
                if self._bind_nvml_lib(lib):
                    return
            except (OSError, AttributeError, ValueError, TypeError, ctypes.ArgumentError) as exc:
                logger.debug("NVML init candidate %s failed: %s", libname, exc)
                continue
        self._use_smi_fallback = True

    @staticmethod
    def _configure_nvml_signatures(lib: ctypes.CDLL) -> None:
        """Define explicit argtypes/restype on NVML ctypes functions."""
        sigs = (
            ("nvmlDeviceGetTemperature", [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], ctypes.c_int),
            ("nvmlDeviceGetUtilizationRates", [ctypes.c_void_p, ctypes.POINTER(_NvmlUtilization)], ctypes.c_int),
            ("nvmlDeviceGetMemoryInfo", [ctypes.c_void_p, ctypes.POINTER(_NvmlMemory)], ctypes.c_int),
            ("nvmlDeviceGetPowerUsage", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)], ctypes.c_int),
            ("nvmlDeviceGetFanSpeed", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)], ctypes.c_int),
            ("nvmlDeviceGetClockInfo", [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], ctypes.c_int),
            ("nvmlDeviceGetPerformanceState", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)], ctypes.c_int),
        )
        for fn_name, argtypes, restype in sigs:
            fn = getattr(lib, fn_name, None)
            if fn is not None:
                fn.argtypes = argtypes
                fn.restype = restype

    def close(self) -> None:
        self._bg_stop.set()
        if self._bg_thread is not None and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=0.5)
        if self._nvml is not None:
            try:
                self._nvml.nvmlShutdown()
            except (OSError, AttributeError, ctypes.ArgumentError) as exc:
                logger.debug("nvmlShutdown failed on close: %s", exc)
            self._nvml = None
            self._handles = []

    def _query_processes(self, handle: ctypes.c_void_p, kind: str) -> list[GpuProcess]:
        assert self._nvml is not None
        pair = self._fn_comp_procs if kind == "compute" else self._fn_gfx_procs
        if pair is None:
            return []
        fn, struct_cls = pair

        count = ctypes.c_uint(0)
        rc = fn(handle, ctypes.byref(count), None)
        if rc not in (self.NVML_SUCCESS, self.NVML_ERROR_INSUFFICIENT_SIZE) or count.value == 0:
            return []

        cap = count.value + 4
        arr = (struct_cls * cap)()
        c_cap = ctypes.c_uint(cap)
        if fn(handle, ctypes.byref(c_cap), arr) != self.NVML_SUCCESS:
            return []

        results: list[GpuProcess] = []
        for entry in arr[: c_cap.value]:
            raw_mem = entry.usedGpuMemory
            vram_mib = 0.0 if raw_mem >= self.NVML_VALUE_NOT_AVAILABLE else raw_mem / (1024 * 1024)
            name, tag = _classify_process(int(entry.pid))
            results.append(GpuProcess(pid=int(entry.pid), name=name, vram_mib=vram_mib, kind=kind, tag=tag))
        return results

    def sample(self) -> list[GpuMetrics]:
        if sys.platform == "darwin":
            with self._bg_lock:
                return list(self._bg_gpus)

        nv_gpus: list[GpuMetrics] = []
        if self._nvml is not None and self._handles:
            nv_gpus = self._sample_nvml()
        elif self._use_smi_fallback:
            with self._bg_lock:
                nv_gpus = list(self._bg_gpus)

        if sys.platform.startswith("linux"):
            now = time.monotonic()
            if not self._amd_cards_ts or (now - self._amd_cards_ts) >= 60.0:
                self._amd_cards = [
                    c for c in sorted(glob.glob("/sys/class/drm/card[0-9]*"))
                    if "-" not in os.path.basename(c)
                    and _read_sys_str(Path(c) / "device" / "vendor").lower() == "0x1002"
                ]
                self._amd_cards_ts = now
            if not self._amd_cards:
                return nv_gpus
            return nv_gpus + self._sample_amd_sysfs(
                start_index=len(nv_gpus), skip_tiny_igpu=bool(nv_gpus), card_dirs=self._amd_cards
            )

        if sys.platform == "win32":
            return nv_gpus + self._sample_windows_registry_gpus(
                start_index=len(nv_gpus), skip_nvidia=bool(nv_gpus), skip_tiny_igpu=bool(nv_gpus)
            )
        return nv_gpus

    @staticmethod
    def _winreg_active_display_drivers(winreg) -> set[str] | None:
        """Scan HKLM Enum\\PCI for active (non-disabled) display adapter Driver references."""
        active: set[str] = set()
        class_prefix = "{4d36e968-e325-11ce-bfc1-08002be10318}\\"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\PCI") as pci_root:
                for dev_name in _enum_key_names(winreg, pci_root):
                    active.update(_read_pci_dev_drivers(winreg, pci_root, dev_name, class_prefix))
        except OSError:
            return None
        return active or None

    @staticmethod
    def _read_winreg_subkey(winreg, root, subname: str) -> tuple[str, float] | None:
        try:
            with winreg.OpenKey(root, subname) as sub:
                return _read_winreg_gpu_entry(winreg, sub)
        except OSError:
            return None

    @classmethod
    def _iter_winreg_gpu_root(cls, winreg, root, class_guid: str, active_drivers: set[str] | None) -> list[tuple[str, float]]:
        found: list[tuple[str, float]] = []
        for subname in _enum_key_names(winreg, root):
            if not subname.isdigit():
                continue
            if active_drivers is not None and f"{class_guid}\\{subname}".lower() not in active_drivers:
                continue
            ent = cls._read_winreg_subkey(winreg, root, subname)
            if ent is not None:
                found.append(ent)
        return found

    @classmethod
    def _discover_winreg_gpus(cls) -> list[tuple[str, float]]:
        if sys.platform != "win32":
            return []
        try:
            import winreg

            class_guid = "{4d36e968-e325-11ce-bfc1-08002be10318}"
            base_key = rf"SYSTEM\CurrentControlSet\Control\Class\{class_guid}"
            active_drivers = cls._winreg_active_display_drivers(winreg)
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_key) as root:
                return cls._iter_winreg_gpu_root(winreg, root, class_guid, active_drivers)
        except (ImportError, OSError, ValueError, TypeError) as exc:
            logger.debug("Windows registry GPU discovery failed: %s", exc)
            return []

    def _sample_windows_registry_gpus(
        self,
        start_index: int = 0,
        skip_nvidia: bool = False,
        skip_tiny_igpu: bool = False,
    ) -> list[GpuMetrics]:
        """Zero-subprocess Windows display adapter discovery via HKLM registry (AMD/Intel fallback)."""
        if self._win_reg_cache is None:
            self._win_reg_cache = self._discover_winreg_gpus()

        out: list[GpuMetrics] = []
        idx = start_index
        for name, vram_mib in self._win_reg_cache:
            if skip_nvidia and "nvidia" in name.lower():
                continue
            if skip_tiny_igpu and vram_mib < 1536.0:
                continue
            out.append(
                GpuMetrics(
                    index=idx,
                    name=name,
                    short_name=shorten_gpu_name(name)[:24],
                    vram_total_mib=vram_mib,
                    vram_free_mib=vram_mib,
                )
            )
            idx += 1
        return out

    def _sample_macos_ioreg_once(self) -> list[GpuMetrics] | None:
        """Zero-sudo macOS Apple Silicon / Metal GPU telemetry via IOAccelerator (runs in background thread)."""
        try:
            proc = subprocess.run(
                ["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
                creationflags=NO_WINDOW_FLAGS,
            )
            if proc.returncode == 0 and proc.stdout:
                return parse_macos_ioreg_gpu(proc.stdout)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None

    @staticmethod
    def _read_sys_str(path: Path) -> str:
        return _read_sys_str(path)

    @classmethod
    def _sample_amd_sysfs(
        cls,
        start_index: int = 0,
        skip_tiny_igpu: bool = False,
        card_dirs: list[str] | None = None,
    ) -> list[GpuMetrics]:
        """Zero-subprocess AMD Radeon (amdgpu) sysfs telemetry for Ubuntu/Fedora/Arch AMD rigs."""
        out: list[GpuMetrics] = []
        idx = start_index
        scan_dirs = card_dirs if card_dirs is not None else sorted(glob.glob("/sys/class/drm/card[0-9]*"))
        for card_dir in scan_dirs:
            gpu = _read_amd_card(card_dir, idx, skip_tiny_igpu)
            if gpu is not None:
                out.append(gpu)
                idx += 1
        return out

    def _sample_nvml_slow_fields(self, lib: ctypes.CDLL, idx: int, handle: ctypes.c_void_p, m: GpuMetrics, now: float) -> None:
        pl_hit = self._plim_cache.get(idx)
        if pl_hit is not None and pl_hit[1] > now:
            m.power_limit_w = pl_hit[0]
        else:
            lim = ctypes.c_uint(0)
            ok_lim = bool(self._fn_pwr_lim and self._fn_pwr_lim(handle, ctypes.byref(lim)) == 0)
            m.power_limit_w = (lim.value / 1000.0) if ok_lim else None
            self._plim_cache[idx] = (m.power_limit_w, now + 10.0)

        fan_hit = self._fan_cache.get(idx)
        if fan_hit is not None and fan_hit[1] > now:
            m.fan_pct = fan_hit[0]
        else:
            fan = ctypes.c_uint(0)
            m.fan_pct = int(fan.value) if lib.nvmlDeviceGetFanSpeed(handle, ctypes.byref(fan)) == 0 else None
            self._fan_cache[idx] = (m.fan_pct, now + 3.0)

    def _sample_nvml_clocks(self, lib: ctypes.CDLL, handle: ctypes.c_void_p, m: GpuMetrics) -> None:
        clk = ctypes.c_uint(0)
        if lib.nvmlDeviceGetClockInfo(handle, self.NVML_CLOCK_GRAPHICS, ctypes.byref(clk)) == 0:
            m.clock_graphics_mhz = int(clk.value)
        mclk = ctypes.c_uint(0)
        if lib.nvmlDeviceGetClockInfo(handle, self.NVML_CLOCK_MEM, ctypes.byref(mclk)) == 0:
            m.clock_mem_mhz = int(mclk.value)
        ps = ctypes.c_uint(0)
        if lib.nvmlDeviceGetPerformanceState(handle, ctypes.byref(ps)) == 0 and ps.value <= 15:
            m.pstate = f"P{ps.value}"

    def _sample_nvml_gpu(
        self,
        lib: ctypes.CDLL,
        idx: int,
        handle: ctypes.c_void_p,
        full_name: str,
        short_name: str,
        now: float,
    ) -> GpuMetrics:
        m = GpuMetrics(index=idx, name=full_name, short_name=short_name)

        temp = ctypes.c_uint(0)
        if lib.nvmlDeviceGetTemperature(handle, self.NVML_TEMPERATURE_GPU, ctypes.byref(temp)) == 0:
            m.temp_c = float(temp.value)

        util = _NvmlUtilization()
        if lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util)) == 0:
            m.util_gpu_pct = float(util.gpu)
            m.util_mem_pct = float(util.memory)

        mem = _NvmlMemory()
        if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0:
            m.vram_total_mib = mem.total / (1024 * 1024)
            m.vram_used_mib = mem.used / (1024 * 1024)
            m.vram_free_mib = mem.free / (1024 * 1024)

        pwr = ctypes.c_uint(0)
        if lib.nvmlDeviceGetPowerUsage(handle, ctypes.byref(pwr)) == 0:
            m.power_w = pwr.value / 1000.0

        self._sample_nvml_slow_fields(lib, idx, handle, m, now)
        self._sample_nvml_clocks(lib, handle, m)

        seen: dict[int, GpuProcess] = {}
        for proc in self._query_processes(handle, "compute") + self._query_processes(handle, "graphics"):
            prev = seen.get(proc.pid)
            if prev is None or proc.vram_mib > prev.vram_mib:
                seen[proc.pid] = proc
        m.processes = sorted(seen.values(), key=lambda p: p.vram_mib, reverse=True)
        return m

    def _sample_nvml(self) -> list[GpuMetrics]:
        assert self._nvml is not None
        lib = self._nvml
        now = time.monotonic()
        return [
            self._sample_nvml_gpu(lib, idx, handle, full_name, short_name, now)
            for idx, handle, full_name, short_name in self._handles
        ]

    def _sample_nvidia_smi(self) -> list[GpuMetrics] | None:
        try:
            proc = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=index,name,temperature.gpu,utilization.gpu,utilization.memory,"
                    "memory.used,memory.total,memory.free,power.draw,power.limit,fan.speed,"
                    "clocks.current.graphics,pstate",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
                creationflags=NO_WINDOW_FLAGS,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None

        out: list[GpuMetrics] = []
        for line in proc.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 13:
                continue
            fan_v = _smi_float(parts[10])
            clk_v = _smi_float(parts[11])
            out.append(
                GpuMetrics(
                    index=int(_smi_float(parts[0]) or 0),
                    name=parts[1],
                    short_name=shorten_gpu_name(parts[1]),
                    temp_c=_smi_float(parts[2]),
                    util_gpu_pct=_smi_float(parts[3]) or 0.0,
                    util_mem_pct=_smi_float(parts[4]) or 0.0,
                    vram_used_mib=_smi_float(parts[5]) or 0.0,
                    vram_total_mib=_smi_float(parts[6]) or 0.0,
                    vram_free_mib=_smi_float(parts[7]) or 0.0,
                    power_w=_smi_float(parts[8]),
                    power_limit_w=_smi_float(parts[9]),
                    fan_pct=int(fan_v) if fan_v is not None else None,
                    clock_graphics_mhz=int(clk_v) if clk_v is not None else None,
                    pstate=parts[12],
                )
            )
        return out
